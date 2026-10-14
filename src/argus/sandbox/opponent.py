"""Adversário Stockfish do laboratório local (joga diretamente no modelo, nunca via tela)."""

from __future__ import annotations

import logging
import threading

import chess

from argus.chess.analysis import AnalysisProfile
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.chess.strength import MovePolicy, StrengthLevel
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
    ) -> None:
        self.game = game
        self.client = client or StockfishClient(
            options=EngineOptions(threads=1, hash_mb=16, skill_level=None if strength else skill)
        )
        self.policy = MovePolicy(strength, seed=seed) if strength is not None else None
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

    def _choose(self, board: chess.Board) -> chess.Move:
        policy = self.policy
        if policy is None or policy.strength.multipv <= 1:
            return self.client.play(board, self.time_s)
        profile = AnalysisProfile("adversario", self.time_s, policy.strength.multipv)
        analysis = self.client.analyse(board, "opponent", profile)
        choice = policy.choose(board, analysis)
        if choice is None:
            return self.client.play(board, self.time_s)
        return choice.move

    @property
    def color(self) -> chess.Color:
        return not self.game.agent_color
