"""Perfis de análise e conversão de resultados UCI em snapshots imutáveis."""

from __future__ import annotations

from dataclasses import dataclass

import chess
import chess.engine

from argus.domain.types import EngineAnalysis, EngineLine


@dataclass(frozen=True)
class AnalysisProfile:
    name: str
    time_s: float
    multipv: int = 3
    depth: int | None = None


# Valores sugeridos (spec §6) — não são garantia de força nem de latência.
PROFILES: dict[str, AnalysisProfile] = {
    "instantaneo": AnalysisProfile("instantaneo", 0.1, 3),
    "equilibrado": AnalysisProfile("equilibrado", 0.45, 3),
    "forte": AnalysisProfile("forte", 2.0, 3),
}


def info_to_line(board: chess.Board, info: chess.engine.InfoDict, multipv: int) -> EngineLine | None:
    pv = info.get("pv") or []
    if not pv:
        return None
    score = info.get("score")
    cp: int | None = None
    mate: int | None = None
    if score is not None:
        white = score.white()
        mate = white.mate()
        cp = None if mate is not None else white.score()
    wdl: tuple[int, int, int] | None = None
    pov_wdl = info.get("wdl")
    if pov_wdl is not None:
        w = pov_wdl.white()
        wdl = (int(w.wins), int(w.draws), int(w.losses))
    san: list[str] = []
    b = board.copy(stack=False)
    for mv in pv:
        if mv not in b.legal_moves:
            break
        san.append(b.san(mv))
        b.push(mv)
    return EngineLine(
        multipv=multipv,
        moves_uci=tuple(m.uci() for m in pv[: len(san)]),
        san=tuple(san),
        score_cp=cp,
        mate=mate,
        depth=int(info.get("depth", 0) or 0),
        wdl=wdl,
    )


def build_analysis(
    position_id: str,
    board: chess.Board,
    infos: dict[int, chess.engine.InfoDict],
    time_ms: float,
    complete: bool,
) -> EngineAnalysis:
    lines: list[EngineLine] = []
    for k in sorted(infos):
        line = info_to_line(board, infos[k], k)
        if line is not None:
            lines.append(line)
    first = infos.get(1, {})
    best = lines[0].moves_uci[0] if lines and lines[0].moves_uci else None
    # Validação dupla: só expõe como jogada se for legal no tabuleiro analisado.
    if best is not None and chess.Move.from_uci(best) not in board.legal_moves:
        best = None
    return EngineAnalysis(
        position_id=position_id,
        fen=board.fen(),
        lines=tuple(lines),
        depth=int(first.get("depth", 0) or 0),
        nodes=int(first.get("nodes", 0) or 0),
        nps=int(first.get("nps", 0) or 0),
        time_ms=time_ms,
        best_move_uci=best,
        complete=complete,
    )
