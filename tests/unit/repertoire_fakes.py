"""Motor e modelo humano falsos para os testes do repertório (determinísticos e instantâneos)."""

from __future__ import annotations

import threading

import chess

from argus.chess.analysis import AnalysisProfile
from argus.domain.types import EngineAnalysis, EngineLine


def ucis(sans: str, fen: str = chess.STARTING_FEN) -> list[str]:
    """ "e4 e5 Nf3" -> ["e2e4", "e7e5", "g1f3"] a partir de ``fen``."""
    b = chess.Board(fen)
    out: list[str] = []
    for san in sans.split():
        mv = b.parse_san(san)
        out.append(mv.uci())
        b.push(mv)
    return out


def board_after(sans: str, fen: str = chess.STARTING_FEN) -> chess.Board:
    b = chess.Board(fen)
    for san in sans.split():
        b.push_san(san)
    return b


class FakeEngine:
    """Linhas roteirizadas por posição (EPD) como ``[(uci, centipeões para quem joga)]``; nas
    demais posições, os lances legais em ordem UCI valendo 40, 25, 10, ... para quem joga."""

    def __init__(self, script: dict[str, list[tuple[str, int]]] | None = None) -> None:
        self.script = script or {}
        self.calls = 0
        self.closed = False

    def set(self, board: chess.Board, lines: list[tuple[str, int]]) -> None:
        self.script[board.epd()] = lines

    def analyse(self, board: chess.Board, position_id: str, profile: AnalysisProfile) -> EngineAnalysis:
        self.calls += 1
        lines = self.script.get(board.epd())
        if lines is None:
            legal = sorted(m.uci() for m in board.legal_moves)
            lines = [(u, 40 - 15 * i) for i, u in enumerate(legal)]
        sign = 1 if board.turn == chess.WHITE else -1
        els = []
        for k, (uci, cp) in enumerate(lines[: profile.multipv]):
            san = board.san(chess.Move.from_uci(uci))
            els.append(EngineLine(k + 1, (uci,), (san,), sign * cp, None, 10))
        best = els[0].moves_uci[0] if els else None
        return EngineAnalysis(position_id, board.fen(), tuple(els), 10, 1, 1, 1.0, best, True)

    def close(self) -> None:
        self.closed = True


class FakeHuman:
    """Distribuição fixa por posição (EPD); ``{}`` (não sabe) nas demais."""

    def __init__(self, table: dict[str, dict[str, float]] | None = None, name: str = "falso") -> None:
        self.table = table or {}
        self.name = name
        self.calls = 0
        self.closed = False

    def set(self, board: chess.Board, dist: dict[str, float]) -> None:
        self.table[board.epd()] = dist

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        self.calls += 1
        return dict(self.table.get(board.epd(), {}))

    def close(self) -> None:
        self.closed = True


class GateHuman(FakeHuman):
    """``FakeHuman`` com portão: com ``gate`` fechado, cada consulta espera dentro do modelo até ser
    liberada (como a Maia ocupando a thread de fundo), sem ``sleep``; ``entered`` avisa que uma
    consulta começou."""

    def __init__(self, table: dict[str, dict[str, float]] | None = None, name: str = "portão") -> None:
        super().__init__(table, name)
        self.gate = threading.Event()
        self.gate.set()
        self.entered = threading.Event()

    def hold(self) -> None:
        self.gate.clear()
        self.entered.clear()

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        self.entered.set()
        assert self.gate.wait(10), "o teste não liberou o modelo"
        return super().reply_distribution(board)


class FirstLegalHuman:
    """Para qualquer posição: os 3 primeiros lances legais (ordem UCI) com 70% / 20% / 10%."""

    name = "três primeiros"

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        legal = sorted(m.uci() for m in board.legal_moves)
        return dict(zip(legal, (0.7, 0.2, 0.1), strict=False))
