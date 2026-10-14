"""Acompanhamento de plano, veredito "o plano ainda vale?" e livro de aberturas."""

from __future__ import annotations

import chess
import pytest

from argus.chess.openings import OpeningBook, default_book
from argus.chess.plan import Plan, PlanStatus, PlanTracker, Verdict, verdict


def _game(*sans: str, fen: str | None = None) -> chess.Board:
    b = chess.Board(fen) if fen else chess.Board()
    for s in sans:
        b.push_san(s)
    return b


PLAN = Plan(chess.STARTING_FEN, ("e2e4", "e7e5", "g1f3", "b8c6"), chess.WHITE, promised_cp=40)


def test_plan_waiting_following_completed():
    t = PlanTracker(Plan(_game("e4", "e5").fen(), ("g1f3", "b8c6"), chess.WHITE))
    assert t.update(_game("d4")).status == PlanStatus.WAITING
    p = t.update(_game("e4", "e5"))
    assert p.status == PlanStatus.FOLLOWING and p.start_ply == 2 and p.matched == 0
    assert p.expected_san == "Nf3" and p.remaining == ("Nf3", "Nc6")
    p = t.update(_game("e4", "e5", "Nf3"))
    assert p.status == PlanStatus.FOLLOWING and p.matched == 1 and "(1/2)" in p.text()
    p = t.update(_game("e4", "e5", "Nf3", "Nc6", "Bb5"))
    assert p.status == PlanStatus.COMPLETED and p.matched == 2


def test_plan_deviation_by_opponent_or_me():
    t = PlanTracker(PLAN)
    p = t.update(_game("e4", "c5"))
    assert p.status == PlanStatus.OPPONENT_DEVIATED
    assert p.deviation_ply == 2 and p.deviation_san == "c5" and p.expected_san == "e5"
    assert "jogou c5 em vez de e5" in p.text()
    p = t.update(_game("e4", "e5", "Bc4"))
    assert p.status == PlanStatus.I_DEVIATED and p.deviation_ply == 3 and p.expected_san == "Nf3"
    neutral = PlanTracker(Plan(chess.STARTING_FEN, ("e2e4",), None))
    assert neutral.update(_game("d4")).status == PlanStatus.LINE_CHANGED


def test_plan_matches_by_position_transposition():
    # Plano a partir da posição depois de 1.Nf3 d5 2.d4; a partida chega lá por 1.d4 d5 2.Nf3
    start = _game("Nf3", "d5", "d4")
    t = PlanTracker(Plan(start.fen(), ("g8f6", "c2c4"), chess.BLACK))
    p = t.update(_game("d4", "d5", "Nf3", "Nf6"))
    assert p.status == PlanStatus.FOLLOWING and p.start_ply == 3 and p.matched == 1
    p = t.update(_game("d4", "d5", "Nf3", "Nf6", "Bf4"))
    assert p.status == PlanStatus.OPPONENT_DEVIATED and p.deviation_san == "Bf4"


def test_verdict_thresholds():
    assert verdict(None, 40) == (Verdict.UNKNOWN, None)
    assert verdict(30, 40) == (Verdict.HOLDS, -10)
    assert verdict(-60, 40)[0] == Verdict.WEAKER
    assert verdict(-200, 40)[0] == Verdict.REFUTED
    assert verdict(250, 40)[0] == Verdict.BETTER
    v, diff = verdict(-100_000, 40)  # levando mate: refutado, diferença limitada
    assert v == Verdict.REFUTED and diff is not None and diff > -100_000


def test_plan_san_list_stops_at_illegal():
    assert Plan(chess.STARTING_FEN, ("e2e4", "e2e4"), None).san_list() == ["e4"]


@pytest.fixture(scope="module")
def book() -> OpeningBook:
    b = default_book()
    assert b is not None
    return b


def test_book_loads_all_lines(book):
    assert len(book) == 3865
    assert book.name_of(_game("e4", "c5")).name == "Sicilian Defense"


def test_identify_named_line_and_transposition(book):
    najdorf = _game("e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3", "a6")
    op = book.identify(najdorf)
    assert op is not None and op.eco == "B90" and "Najdorf" in op.name
    # Mesma posição da Defesa Francesa por outra ordem de lances
    a = book.identify(_game("e4", "e6", "d4", "d5"))
    b = book.identify(_game("d4", "e6", "e4", "d5"))
    assert a is not None and a == b and "French" in a.name


def test_known_moves_and_out_of_book(book):
    moves = book.known_moves(chess.Board())
    assert moves[0].san == "e4" and moves[0].lines > moves[1].lines > 0
    assert all(chess.Move.from_uci(k.move_uci) in chess.Board().legal_moves for k in moves)
    weird = _game("a3", "h6", "h3", "a6", "Ra2", "Rh7")
    assert not book.in_book(weird) and book.known_moves(weird) == []


def test_candidates_mark_book_moves(book):
    from argus.chess.candidates import build_candidates
    from argus.chess.move_tags import Tag
    from argus.domain.types import EngineAnalysis, EngineLine

    b = _game("e4")
    lines = (
        EngineLine(1, ("c7c5", "g1f3"), ("c5", "Nf3"), 30, None, 12),
        EngineLine(2, ("a7a5",), ("a5",), 90, None, 12),
    )
    cands = build_candidates(
        b, EngineAnalysis("p", b.fen(), lines, 12, 1, 1, 1.0, "c7c5", True), openings=book
    )
    c5, a5 = cands
    assert Tag.BOOK in c5.tags and c5.opening == "Sicilian Defense (B20)" and "Sicilian" in c5.tags_text()
    assert c5.pv_uci == ("c7c5", "g1f3")
    assert Tag.BOOK in a5.tags  # 1.e4 a5 também é uma linha nomeada (Corn Stalk Defense)
