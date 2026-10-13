"""Executor do laboratório local: realiza lances por cliques SINTÉTICOS no tabuleiro do próprio app.

Nunca move o cursor do sistema nem envia eventos a outras janelas. O alvo precisa ser
uma instância de ``AuthorizedSandboxTarget`` (classes do próprio ARGUS); qualquer outro
objeto é recusado, o que impede autoplay em janelas arbitrárias, sites ou partidas
humanas online.
"""

from __future__ import annotations

import abc
import threading
import time
from collections.abc import Callable

from argus.execution.base import ExecutionRequest, ExecutionResult, ExecutionStatus
from argus.execution.safety import SafetyGuard
from argus.sandbox.game import ClickOutcome, SandboxBoardModel


class AuthorizedSandboxTarget(abc.ABC):
    """Base dos alvos permitidos. Subclasses vivem apenas em ``argus.sandbox``/``argus.ui``."""

    model: SandboxBoardModel

    @abc.abstractmethod
    def click_squares(
        self, squares: list[int], abort: Callable[[], bool] | None = None, timeout: float = 2.0
    ) -> list[ClickOutcome]:
        """Clica nas casas (índices python-chess) em ordem. Thread-safe.

        ``abort`` é consultado imediatamente antes de CADA clique (na thread que clica):
        um STOP entre a decisão e o clique impede a ação.
        """


class HeadlessSandboxTarget(AuthorizedSandboxTarget):
    """Alvo sem GUI: aplica os cliques diretamente no modelo (testes/benchmarks headless)."""

    def __init__(self, model: SandboxBoardModel) -> None:
        self.model = model
        self._lock = threading.Lock()

    def click_squares(
        self, squares: list[int], abort: Callable[[], bool] | None = None, timeout: float = 2.0
    ) -> list[ClickOutcome]:
        out: list[ClickOutcome] = []
        with self._lock:
            for sq in squares:
                if abort is not None and abort():
                    break
                out.append(self.model.click(sq, by_agent=True))
        return out


_TRUSTED_TARGET_MODULES = ("argus.execution.local_sandbox", "argus.ui.", "argus.sandbox.")


def is_authorized_target(target: object) -> bool:
    if not isinstance(target, AuthorizedSandboxTarget):
        return False
    module = type(target).__module__
    return any(module == m or module.startswith(m) for m in _TRUSTED_TARGET_MODULES)


class LocalSandboxExecutor:
    name = "local-sandbox"
    acts_on_screen = False  # age no widget do app, não no desktop

    def __init__(self, target: object, guard: SafetyGuard | None = None) -> None:
        self.target = target
        self.guard = guard or SafetyGuard()
        self._cancelled = threading.Event()
        self.metadata_verified = True
        self.log: list[ExecutionResult] = []

    def cancel(self) -> None:
        self._cancelled.set()
        self.guard.disarm()

    def reset_cancel(self) -> None:
        self._cancelled.clear()

    def execute(self, request: ExecutionRequest, current_position_id: str | None) -> ExecutionResult:
        t0 = time.perf_counter()
        if self.guard.was_executed(request.move_id):
            res = ExecutionResult(
                ExecutionStatus.ALREADY_EXECUTED, request.move_id, ("move_id já executado",)
            )
            self.log.append(res)
            return res
        authorized = is_authorized_target(self.target)
        reasons = self.guard.check(request, current_position_id, authorized, self.metadata_verified)
        if self._cancelled.is_set():
            reasons.append("cancelado")
        if reasons:
            res = ExecutionResult(ExecutionStatus.BLOCKED, request.move_id, tuple(reasons))
            self.log.append(res)
            return res
        assert isinstance(self.target, AuthorizedSandboxTarget)
        self.guard.mark_executed(request.move_id)  # antes do clique: nunca repetir mesmo se a UI atrasar
        clicks = self.target.model.clicks_for_move(request.move)
        outcomes = self.target.click_squares(
            clicks, abort=lambda: self._cancelled.is_set() or not self.guard.armed
        )
        latency = (time.perf_counter() - t0) * 1000
        if outcomes and outcomes[-1] == ClickOutcome.MOVED:
            res = ExecutionResult(ExecutionStatus.EXECUTED, request.move_id, (), latency)
        else:
            res = ExecutionResult(
                ExecutionStatus.FAILED,
                request.move_id,
                (f"cliques resultaram em {[o.value for o in outcomes]}",),
                latency,
            )
        self.log.append(res)
        return res
