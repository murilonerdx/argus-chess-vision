"""Motor falso para os testes de táticas e finais: linhas fixas por posição (EPD)."""

from __future__ import annotations

from collections.abc import Sequence

import chess

from argus.chess.analysis import AnalysisProfile
from argus.domain.types import EngineAnalysis, EngineLine

# (pv em UCI, cp, mate) do ponto de vista de QUEM JOGA na posição (o falso converte para Brancas)
Row = tuple[Sequence[str], int | None, int | None]


def epd_after(fen: str, moves: Sequence[str] = ()) -> str:
    b = chess.Board(fen)
    for u in moves:
        b.push_uci(u)
    return b.epd()


class FakeEngine:
    """``analyse`` devolve as linhas cadastradas para a posição; posição desconhecida = os dois
    primeiros lances legais valendo 0 (nada é único)."""

    def __init__(self, table: dict[str, list[Row]] | None = None) -> None:
        self.table = dict(table or {})
        self.calls: list[str] = []

    def analyse(self, board: chess.Board, position_id: str, profile: AnalysisProfile) -> EngineAnalysis:
        self.calls.append(board.epd())
        rows = self.table.get(board.epd())
        if rows is None:
            rows = [([m.uci()], 0, None) for m in list(board.legal_moves)[:2]]
        sign = 1 if board.turn == chess.WHITE else -1
        multipv = max(1, min(profile.multipv, board.legal_moves.count()))
        lines = []
        for i, (pv, cp, mate) in enumerate(rows[:multipv]):
            b = board.copy(stack=False)
            san = []
            for u in pv:
                mv = chess.Move.from_uci(u)
                assert mv in b.legal_moves, f"lance ilegal no motor falso: {u} em {b.fen()}"
                san.append(b.san(mv))
                b.push(mv)
            lines.append(
                EngineLine(
                    i + 1,
                    tuple(pv),
                    tuple(san),
                    cp * sign if cp is not None else None,
                    mate * sign if mate is not None else None,
                    12,
                )
            )
        best = lines[0].moves_uci[0] if lines else None
        return EngineAnalysis(position_id, board.fen(), tuple(lines), 12, 1, 1, 1.0, best, True)


class FakeHuman:
    """Modelo humano falso (``HumanModel``) com distribuição fixa."""

    def __init__(self, dist: dict[str, float], name: str = "Maia 1500") -> None:
        self.dist = dist
        self.name = name

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        return dict(self.dist)


class DeepFakeEngine(FakeEngine):
    """Como ``FakeEngine``, mas análises de ``deep_s`` segundos ou mais usam ``deep`` (quando a
    posição está lá): imita a análise curta que oscila e a conferência mais funda."""

    def __init__(self, table: dict[str, list[Row]], deep: dict[str, list[Row]], deep_s: float = 1.0) -> None:
        super().__init__(table)
        self.deep = deep
        self.deep_s = deep_s
        self.deep_calls = 0

    def analyse(self, board: chess.Board, position_id: str, profile: AnalysisProfile) -> EngineAnalysis:
        if profile.time_s >= self.deep_s and board.epd() in self.deep:
            self.deep_calls += 1
            shallow, self.table = self.table, {**self.table, board.epd(): self.deep[board.epd()]}
            try:
                return super().analyse(board, position_id, profile)
            finally:
                self.table = shallow
        return super().analyse(board, position_id, profile)
