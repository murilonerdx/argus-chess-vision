from __future__ import annotations

import chess

from argus.chess.coach import MATE_CP, MoveQuality, coach_advice, format_eval, review_move
from argus.chess.pgn import board_to_pgn
from argus.domain.types import EngineAnalysis, EngineLine


def _an(
    board: chess.Board, lines: list[tuple[str, int | None, int | None]], pid: str = "p"
) -> EngineAnalysis:
    els = []
    for i, (uci, cp, mate) in enumerate(lines):
        b = board.copy()
        san = b.san(chess.Move.from_uci(uci))
        els.append(EngineLine(i + 1, (uci,), (san,), cp, mate, 12))
    return EngineAnalysis(
        pid, board.fen(), tuple(els), 12, 1000, 100000, 100.0, lines[0][0] if lines else None, True
    )


def test_best_move_is_best():
    b = chess.Board()
    before = _an(b, [("e2e4", 30, None), ("d2d4", 25, None)])
    r = review_move(b, chess.Move.from_uci("e2e4"), 1, before, None)
    assert r.quality == MoveQuality.BEST and r.loss_cp == 0


def test_blunder_from_white_perspective():
    b = chess.Board()
    before = _an(b, [("e2e4", 30, None)])
    after_board = b.copy()
    after_board.push_san("f3")
    after = _an(after_board, [("e7e5", -420, None)])  # perspectiva das Brancas
    r = review_move(b, chess.Move.from_uci("f2f3"), 1, before, after)
    assert r.quality == MoveQuality.BLUNDER and r.loss_cp == 450 and r.best_san == "e4"


def test_black_move_uses_black_perspective():
    b = chess.Board()
    b.push_san("e4")
    before = _an(b, [("e7e5", 30, None)])
    after_board = b.copy()
    after_board.push_san("g5")
    after = _an(after_board, [("d2d4", 180, None)])  # brancas melhoraram 150 -> erro das pretas
    r = review_move(b, chess.Move.from_uci("g7g5"), 2, before, after)
    assert r.color == chess.BLACK and r.loss_cp == 150 and r.quality == MoveQuality.INACCURACY


def test_fallback_to_multipv_line_when_after_missing():
    b = chess.Board()
    before = _an(b, [("e2e4", 30, None), ("a2a3", -60, None)])
    r = review_move(b, chess.Move.from_uci("a2a3"), 1, before, None)
    assert r.loss_cp == 90 and r.quality == MoveQuality.INACCURACY


def test_checkmate_move_is_never_penalized():
    b = chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
    before = _an(b, [("a1a8", None, 1)])
    r = review_move(b, chess.Move.from_uci("a1a8"), 1, before, None)
    assert r.quality == MoveQuality.BEST
    assert r.eval_after_white == MATE_CP


def test_coach_advice_my_turn_and_opponent_turn():
    b = chess.Board()
    a = _an(b, [("g1f3", 25, None)])
    adv = coach_advice(b, a, chess.WHITE)
    assert adv.my_turn and adv.headline == "SUA VEZ — jogue Nf3" and adv.arrow_uci == "g1f3"
    assert "g1 → f3" in adv.detail
    opp = coach_advice(b, a, chess.BLACK)
    assert not opp.my_turn and "adversário" in opp.headline.lower() and "Nf3" in opp.detail
    assert opp.arrow_uci is None
    assert format_eval(25, chess.BLACK) == "-0.25"
    both = coach_advice(b, a, None)
    assert both.headline.startswith("Brancas jogam")


def test_coach_game_over_result():
    b = chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
    b.push_san("Ra8#")
    assert coach_advice(b, None, chess.WHITE).headline == "Você venceu!"
    assert coach_advice(b, None, chess.BLACK).headline == "Você perdeu."


def test_pgn_contains_review_annotations():
    b = chess.Board()
    before = _an(b, [("e2e4", 30, None)])
    after_board = b.copy()
    after_board.push_san("f3")
    r = review_move(b, chess.Move.from_uci("f2f3"), 1, before, _an(after_board, [("e7e5", -420, None)]))
    b.push_san("f3")
    pgn = board_to_pgn(b, reviews={1: r})
    assert "f3 $4" in pgn and "melhor era e4" in pgn
