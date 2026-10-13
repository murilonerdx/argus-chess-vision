"""Máquina de estados explícita da sessão (spec §3.1). Transições inválidas são erros de programação."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from argus.domain.types import AppState

S = AppState
_ACTIVE = {S.CALIBRATING, S.WATCHING, S.RECOGNIZING, S.SYNCING, S.THINKING, S.PROPOSING, S.VERIFYING}

ALLOWED: dict[AppState, set[AppState]] = {
    S.IDLE: {S.CALIBRATING, S.WATCHING, S.ERROR, S.STOPPED},
    S.CALIBRATING: _ACTIVE | {S.ERROR, S.PAUSED, S.STOPPED},
    S.WATCHING: _ACTIVE | {S.ERROR, S.PAUSED, S.STOPPED},
    S.RECOGNIZING: _ACTIVE | {S.ERROR, S.PAUSED, S.STOPPED},
    S.SYNCING: _ACTIVE | {S.ERROR, S.PAUSED, S.STOPPED},
    S.THINKING: _ACTIVE | {S.ERROR, S.PAUSED, S.STOPPED},
    S.PROPOSING: _ACTIVE | {S.EXECUTING_LOCAL, S.ERROR, S.PAUSED, S.STOPPED},
    S.EXECUTING_LOCAL: {S.VERIFYING, S.WATCHING, S.ERROR, S.PAUSED, S.STOPPED},
    S.VERIFYING: _ACTIVE | {S.ERROR, S.PAUSED, S.STOPPED},
    S.PAUSED: {S.WATCHING, S.CALIBRATING, S.STOPPED, S.ERROR},
    S.ERROR: _ACTIVE | {S.PAUSED, S.STOPPED, S.IDLE},
    S.STOPPED: {S.IDLE, S.CALIBRATING, S.WATCHING},
}


class InvalidTransitionError(RuntimeError):
    pass


class StateMachine:
    def __init__(self, on_change: Callable[[AppState, AppState, str], None] | None = None) -> None:
        self._state = AppState.IDLE
        self._lock = threading.RLock()
        self._on_change = on_change
        self.history: list[tuple[float, AppState, str]] = [(time.time(), AppState.IDLE, "")]

    @property
    def state(self) -> AppState:
        return self._state

    def can(self, target: AppState) -> bool:
        return target == self._state or target in ALLOWED[self._state]

    def to(self, target: AppState, reason: str = "") -> bool:
        """Transiciona; idempotente para o mesmo estado. Levanta erro em transição inválida."""
        with self._lock:
            old = self._state
            if target == old:
                return False
            if target not in ALLOWED[old]:
                raise InvalidTransitionError(f"{old} -> {target} não permitido")
            self._state = target
            self.history.append((time.time(), target, reason))
            if len(self.history) > 500:
                del self.history[:100]
        if self._on_change:
            self._on_change(old, target, reason)
        return True

    def try_to(self, target: AppState, reason: str = "") -> bool:
        """Como ``to`` mas ignora transições inválidas (ex.: resultado tardio após STOP)."""
        try:
            return self.to(target, reason)
        except InvalidTransitionError:
            return False
