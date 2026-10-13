"""Exportação PGN válida com tags de sessão e avaliações (quando disponíveis)."""

from __future__ import annotations

import datetime as _dt
from collections.abc import Mapping

import chess
import chess.engine
import chess.pgn

from argus.chess.coach import NAG, MoveQuality, MoveReview
from argus.domain.types import EngineAnalysis


def board_to_pgn(
    board: chess.Board,
    session_id: str = "",
    source: str = "ARGUS observação",
    analyses: Mapping[int, EngineAnalysis] | None = None,
    metadata_verified: bool = True,
    white: str = "?",
    black: str = "?",
    reviews: Mapping[int, MoveReview] | None = None,
) -> str:
    """``analyses``: ply -> análise da posição ANTES do lance daquele ply."""
    root = board.root()
    game = chess.pgn.Game()
    game.headers["Event"] = source
    game.headers["Site"] = "ARGUS Chess Vision (local)"
    game.headers["Date"] = _dt.date.today().strftime("%Y.%m.%d")
    game.headers["White"] = white
    game.headers["Black"] = black
    game.headers["Result"] = board.result(claim_draw=True)
    if root.fen() != chess.STARTING_FEN:
        game.setup(root)
    if session_id:
        game.headers["ArgusSession"] = session_id
    if not metadata_verified:
        game.headers["ArgusMetadata"] = "unverified"
    node: chess.pgn.GameNode = game
    for ply, move in enumerate(board.move_stack):
        node = node.add_variation(move)
        review = reviews.get(ply + 1) if reviews else None
        if review is not None and review.quality != MoveQuality.UNKNOWN:
            if review.quality in NAG:
                node.nags.add(NAG[review.quality])
            node.comment = review.quality.value + (
                f"; melhor era {review.best_san}"
                if review.best_san and review.best_uci != review.move_uci
                else ""
            )
        if analyses and ply + 1 in analyses:
            a = analyses[ply + 1]
            line = a.lines[0] if a.lines else None
            if line is not None:
                if line.mate is not None:
                    node.set_eval(chess.engine.PovScore(chess.engine.Mate(line.mate), chess.WHITE), a.depth)
                elif line.score_cp is not None:
                    node.set_eval(chess.engine.PovScore(chess.engine.Cp(line.score_cp), chess.WHITE), a.depth)
    exporter = chess.pgn.StringExporter(headers=True, variations=True, comments=True)
    return game.accept(exporter)
