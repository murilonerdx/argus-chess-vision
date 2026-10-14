"""Motor falso para os testes da análise de partidas: linhas roteirizadas por posição (EPD)."""

from __future__ import annotations

from collections.abc import Callable

import chess
import chess.pgn

from argus.chess.analysis import AnalysisProfile
from argus.domain.types import EngineAnalysis, EngineLine

# (lances UCI da linha, centipeões das Brancas ou None, mate das Brancas ou None)
Line = tuple[tuple[str, ...], int | None, int | None]


def make_line(
    board: chess.Board, k: int, moves: tuple[str, ...], cp: int | None, mate: int | None
) -> EngineLine:
    b = board.copy(stack=False)
    san = []
    for u in moves:
        mv = chess.Move.from_uci(u)
        san.append(b.san(mv))
        b.push(mv)
    return EngineLine(k, moves, tuple(san), cp, mate, 12)


class ScriptedEngine:
    """Devolve as linhas roteirizadas para a posição; nas demais, avaliação = saldo de material
    (perspectiva das Brancas) e o primeiro lance legal em ordem UCI como "melhor"."""

    def __init__(self, script: dict[str, list[Line]] | None = None) -> None:
        self.script = script or {}
        self.calls = 0
        self.positions: list[str] = []
        self.on_call: Callable[[int], None] | None = None  # gancho (ex.: cancelar no meio)

    def set(self, board: chess.Board, lines: list[Line]) -> None:
        self.script[board.epd()] = lines

    def analyse(self, board: chess.Board, position_id: str, profile: AnalysisProfile) -> EngineAnalysis:
        self.calls += 1
        self.positions.append(board.epd())
        if self.on_call is not None:
            self.on_call(self.calls)
        lines = self.script.get(board.epd())
        if lines is None:
            legal = sorted(m.uci() for m in board.legal_moves)
            from argus.analysis.tactics import material

            lines = [((legal[0],), material(board, chess.WHITE), None)]
        els = tuple(make_line(board, k + 1, mv, cp, mate) for k, (mv, cp, mate) in enumerate(lines))
        best = els[0].moves_uci[0] if els else None
        return EngineAnalysis(position_id, board.fen(), els, 12, 1000, 1000, 1.0, best, True)


def game_from(
    fen: str | None,
    sans: list[str],
    white: str = "Aluno",
    black: str = "Bot",
    result: str = "*",
    date: str | None = None,
) -> chess.pgn.Game:
    board = chess.Board(fen) if fen else chess.Board()
    for s in sans:
        board.push_san(s)
    game = chess.pgn.Game.from_board(board)
    game.headers["White"] = white
    game.headers["Black"] = black
    game.headers["Result"] = result
    if date:
        game.headers["Date"] = date
    return game


def empty_book(tmp_path):
    from argus.chess.openings import OpeningBook

    folder = tmp_path / "sem-livro"
    folder.mkdir(exist_ok=True)
    return OpeningBook(folder)
