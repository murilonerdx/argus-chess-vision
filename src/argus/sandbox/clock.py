"""Relógio de xadrez do laboratório (tempo + incremento) e posições iniciais especiais."""

from __future__ import annotations

import random
import threading
import time

import chess

TIME_CONTROLS: dict[str, tuple[float, float] | None] = {
    "Sem relógio": None,
    "1 + 0 (bullet)": (60.0, 0.0),
    "3 + 2 (blitz)": (180.0, 2.0),
    "5 + 0 (blitz)": (300.0, 0.0),
    "10 + 5 (rápida)": (600.0, 5.0),
}


class ChessClock:
    """Relógio thread-safe. ``start`` liga o lado da vez; ``switch`` (após um lance) soma o incremento."""

    def __init__(self, initial_s: float, increment_s: float = 0.0) -> None:
        self.initial_s = initial_s
        self.increment_s = increment_s
        self._lock = threading.Lock()
        self._left = {chess.WHITE: initial_s, chess.BLACK: initial_s}
        self._running: chess.Color | None = None
        self._since = 0.0

    def start(self, color: chess.Color) -> None:
        with self._lock:
            self._running = color
            self._since = time.monotonic()

    def stop(self) -> None:
        with self._lock:
            self._settle()
            self._running = None

    def _settle(self) -> None:
        if self._running is not None:
            now = time.monotonic()
            self._left[self._running] -= now - self._since
            self._since = now

    def switch(self, mover: chess.Color) -> None:
        """``mover`` acabou de jogar: desconta o tempo dele, soma incremento e liga o adversário."""
        with self._lock:
            self._settle()
            self._left[mover] += self.increment_s
            self._running = not mover
            self._since = time.monotonic()

    def remaining(self, color: chess.Color) -> float:
        with self._lock:
            left = self._left[color]
            if self._running == color:
                left -= time.monotonic() - self._since
            return max(0.0, left)

    def flagged(self) -> chess.Color | None:
        for c in (chess.WHITE, chess.BLACK):
            if self.remaining(c) <= 0.0:
                return c
        return None


def fmt_clock(seconds: float) -> str:
    s = max(0.0, seconds)
    if s < 20:
        return f"{s:04.1f}"
    m, sec = divmod(int(s), 60)
    return f"{m}:{sec:02d}"


# ------------------------------------------------------------ posições iniciais
STARTS = (
    "Normal",
    "Vantagem: sem dama",
    "Vantagem: sem torre",
    "Vantagem: sem cavalo",
    "Chess960 (sem roque)",
)


def start_board(
    kind: str, handicapped: chess.Color = chess.BLACK, rng: random.Random | None = None
) -> chess.Board:
    """Posição inicial do laboratório. Vantagem: tira a peça de ``handicapped`` (quem dá a vantagem)."""
    if kind.startswith("Chess960"):
        idx = (rng or random.Random()).randrange(960)
        board = chess.Board.from_chess960_pos(idx)
        board.chess960 = False
        board.castling_rights = chess.BB_EMPTY  # simplificação documentada: sem roque no 960
        return board
    board = chess.Board()
    rank = 0 if handicapped == chess.WHITE else 7
    target = {
        "Vantagem: sem dama": chess.square(3, rank),
        "Vantagem: sem torre": chess.square(0, rank),
        "Vantagem: sem cavalo": chess.square(1, rank),
    }.get(kind)
    if target is not None:
        board.remove_piece_at(target)
        board.castling_rights = board.clean_castling_rights()
    return board
