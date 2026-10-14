"""Adversário Stockfish do laboratório local (joga diretamente no modelo, nunca via tela)."""

from __future__ import annotations

import logging
import threading
from typing import Any

import chess

from argus.chess.analysis import AnalysisProfile
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.chess.strength import MovePolicy, StrengthLevel
from argus.chess.traps import TrapPolicy
from argus.sandbox.game import SandboxGame

log = logging.getLogger(__name__)


class StockfishOpponent:
    """Adversário do laboratório.

    Com ``strength`` usa a mesma política de níveis do agente (MultiPV + sorteio), o que deixa
    agente e adversário comparáveis; sem ``strength`` usa o ``Skill Level`` nativo do Stockfish.
    """

    def __init__(
        self,
        game: SandboxGame,
        client: StockfishClient | None = None,
        time_s: float = 0.05,
        skill: int | None = 5,
        delay_s: float = 0.15,
        strength: StrengthLevel | None = None,
        seed: int | None = None,
        policy: Any = None,
    ) -> None:
        self.game = game
        self.client = client or StockfishClient(
            options=EngineOptions(threads=1, hash_mb=16, skill_level=None if strength else skill)
        )
        self.policy: Any = (
            policy if policy is not None else (MovePolicy(strength, seed=seed) if strength else None)
        )
        if isinstance(self.policy, TrapPolicy) and self.policy.engine is None:
            # Armadilheiro: as chances práticas usam o MESMO motor, na thread do adversário (uma
            # análise por vez); o orçamento é curto e respeita o relógio da partida (``trap_budget``).
            self.policy.engine = self.client
        self.last_choice: Any = None
        self.time_s = time_s
        self.delay_s = delay_s  # pausa "humana" para a tela estabilizar entre lances
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._enabled = threading.Event()
        self._thread = threading.Thread(target=self._run, name="argus-sandbox-opponent", daemon=True)
        self.errors = 0
        game.add_listener(self._wake.set)

    def start(self) -> None:
        self.client.start()
        self._enabled.set()
        self._thread.start()
        self._wake.set()

    def set_enabled(self, enabled: bool) -> None:
        if enabled:
            self._enabled.set()
            self._wake.set()
        else:
            self._enabled.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(2)
        self.client.close()
        from argus.sandbox.bots import close_policy

        close_policy(self.policy)

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(0.5)
            self._wake.clear()
            if self._stop.is_set() or not self._enabled.is_set():
                continue
            board, _, version = self.game.snapshot()
            if board.is_game_over(claim_draw=True) or board.turn == self.game.agent_color:
                continue
            if self._stop.wait(self.delay_s):
                return
            try:
                move = self._choose(board)
            except Exception:
                self.errors += 1
                log.exception("Adversário falhou")
                continue
            _, _, now_version = self.game.snapshot()
            if now_version != version:
                continue  # o tabuleiro mudou enquanto pensava (nova partida etc.)
            if not self.game.push(move, by_agent=False):
                self.errors += 1
                log.error("Adversário produziu lance rejeitado: %s", move)

    def _budget(self, board: chess.Board) -> float:
        """Tempo de cálculo REAL do motor: fixo, ou proporcional ao relógio (busca mais funda)."""
        left = self.game.remaining(board.turn)
        if left is None:
            return self.time_s
        inc = self.game.clock.increment_s if self.game.clock is not None else 0.0
        return max(0.02, min(2.0, left / 40.0 + inc * 0.5))

    def _choose(self, board: chess.Board) -> chess.Move:
        policy = self.policy
        t = self._budget(board)
        if policy is None:
            return self.client.play(board, t)
        if policy.strength.key.startswith("maia-"):
            choice = policy.choose(board, None)  # rede humana: não precisa do Stockfish
        elif policy.strength.multipv <= 1 and getattr(policy, "personality", None) is None:
            return self.client.play(board, t)
        else:
            profile = AnalysisProfile("adversario", t, max(1, policy.strength.multipv))
            choice = policy.choose(board, self.client.analyse(board, "opponent", profile))
        self.last_choice = choice
        if choice is None:
            return self.client.play(board, t)
        return choice.move

    @property
    def color(self) -> chess.Color:
        return not self.game.agent_color
