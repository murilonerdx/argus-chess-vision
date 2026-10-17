"""Rating de táticas (Glicko-2), revisões espaçadas e seleção adaptativa com tempo injetado."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from argus.chess.puzzle_rating import (
    DAY_S,
    MIN_RD,
    TACTICS_NAME,
    Glicko,
    ReviewState,
    attempt_score,
    choose_puzzle,
    expected_score,
    glicko2_update,
    inflate_rd,
    pending_reviews,
    rate_attempt,
    record_attempt,
    schedule_review,
    user_rating,
)
from argus.storage.progress import ProgressStore

T0 = 1_800_000_000.0


def test_glicko2_matches_glickman_worked_example():
    # Glickman (2013), "Example of the Glicko-2 system": 1464,06 / 151,52 / 0,05999
    new = glicko2_update(
        Glicko(1500, 200, 0.06),
        [(Glicko(1400, 30), 1.0), (Glicko(1550, 100), 0.0), (Glicko(1700, 300), 0.0)],
    )
    assert new.rating == pytest.approx(1464.06, abs=0.01)
    assert new.rd == pytest.approx(151.52, abs=0.01)
    assert new.vol == pytest.approx(0.05999, abs=1e-5)
    idle = glicko2_update(Glicko(1500, 200, 0.06), [])
    assert idle.rating == 1500 and idle.rd > 200


def test_rate_attempt_moves_both_sides_and_keeps_rd_floor():
    you, pz = Glicko(1500, 350), Glicko(1500, 350)
    win = rate_attempt(you, pz, 1.0)
    assert win.user_after.rating > 1500 > win.puzzle_after.rating and win.delta > 0
    lose = rate_attempt(you, pz, 0.0)
    assert lose.delta == pytest.approx(-win.delta, abs=1e-6)
    # resolver um exercício muito mais fácil quase não rende; errar custa caro
    easy = Glicko(900, 60)
    assert 0 < rate_attempt(Glicko(1500, 80), easy, 1.0).delta < 2
    assert rate_attempt(Glicko(1500, 80), easy, 0.0).delta < -10
    assert expected_score(Glicko(1500, 80), easy) > 0.95
    settled = Glicko(1500, MIN_RD)
    for _ in range(50):
        settled = rate_attempt(settled, Glicko(1500, 60), 0.5).user_after
    assert MIN_RD <= settled.rd < 80  # o RD tem piso e se estabiliza com muitas tentativas
    assert (
        attempt_score(True, False) == 1
        and attempt_score(True, True) == 0.5
        and attempt_score(False, True) == 0
    )
    assert (
        inflate_rd(Glicko(1500, 100, 0.06), 30).rd > 100 and inflate_rd(Glicko(1500, 340), 10_000).rd == 350
    )


def test_review_schedule_1_3_7_days():
    r = schedule_review(None, False, T0)
    assert r == ReviewState(0, T0 + DAY_S)
    r = schedule_review(r, True, T0 + DAY_S)
    assert r == ReviewState(1, T0 + 4 * DAY_S)
    r = schedule_review(r, True, T0 + 4 * DAY_S)
    assert r == ReviewState(2, T0 + 11 * DAY_S)
    assert schedule_review(r, True, T0 + 11 * DAY_S) is None  # saiu da fila
    assert schedule_review(r, False, T0 + 11 * DAY_S) == ReviewState(0, T0 + 12 * DAY_S)
    assert schedule_review(None, True, T0) is None  # acertou de primeira: nunca entra


@dataclass(frozen=True)
class P:
    id: int
    rating: float
    solved: bool = False


def test_choose_puzzle_reviews_first_then_closest_in_window():
    pzs = [P(1, 1200), P(2, 1480), P(3, 1640), P(4, 1900), P(5, 1500, solved=True), P(6, 1500), P(7, 1510)]
    reviews = {6: ReviewState(0, T0 + DAY_S), 7: ReviewState(0, T0 - 10), 4: ReviewState(1, T0 - 100)}
    # vencidas primeiro, a mais antiga
    assert choose_puzzle(pzs, 1500, reviews, T0).id == 4
    assert choose_puzzle(pzs, 1500, reviews, T0, exclude={4}).id == 7
    # sem revisões vencidas: o mais próximo dentro de ±150 (6 está na fila e ainda não venceu)
    assert choose_puzzle(pzs, 1500, {6: reviews[6]}, T0).id == 7
    assert choose_puzzle(pzs, 1470, {6: reviews[6]}, T0).id == 2
    assert choose_puzzle(pzs, 1600, {6: reviews[6]}, T0).id == 3
    # nada na janela: o mais próximo de todos
    assert choose_puzzle([P(1, 1200), P(4, 1900)], 1600, {}, T0).id == 4
    assert choose_puzzle([P(5, 1500, solved=True)], 1500, {}, T0) is None


def _store(tmp_path) -> tuple[ProgressStore, list[int]]:
    store = ProgressStore(tmp_path / "t.sqlite3")
    for i, r in enumerate((1400, 1500, 1700)):
        store.add_puzzle(
            f"fen{i}", "e2e4", ["e2e4"], "", 200, "fábrica", "garfo", r, ["e2e4", "e7e5", "g1f3"]
        )
    return store, [p.id for p in sorted(store.puzzles(), key=lambda p: p.rating)]


def test_record_attempt_rates_only_first_try_and_schedules_reviews(tmp_path):
    store, (a, b, c) = _store(tmp_path)
    assert user_rating(store, T0) == Glicko()
    first = record_attempt(store, b, solved=True, now=T0)
    assert first.rated and first.delta > 0 and first.review is None
    you = user_rating(store, T0)
    assert you.rating == pytest.approx(first.rating.user_after.rating) and you.rd < 350
    assert store.puzzle_state(b)[0] < 1500 and store.puzzle_state(b)[2:] == (1, True)
    # erro: rating cai e volta amanhã
    miss = record_attempt(store, c, solved=False, now=T0 + 60)
    assert miss.rated and miss.delta < 0 and miss.review == ReviewState(0, T0 + 60 + DAY_S)
    # tentar de novo antes de vencer: não mexe em rating nem na fila, mas conta como resolvido
    again = record_attempt(store, c, solved=True, now=T0 + 120)
    assert not again.rated and again.delta == 0 and again.review == miss.review
    assert store.puzzle_state(c)[2:] == (2, True)
    # rating na tabela de ratings (com nº de exercícios avaliados) e no histórico
    board = {n: (r, g) for n, r, g in store.leaderboard()}
    assert board[TACTICS_NAME][1] == 2 and len(store.history(TACTICS_NAME)) == 2
    # com dica: meio ponto e a revisão volta amanhã
    hint = record_attempt(store, a, solved=True, hint=True, now=T0 + 180)
    assert hint.score == 0.5 and hint.review == ReviewState(0, T0 + 180 + DAY_S)
    # dia seguinte: as revisões vencidas vêm primeiro
    now = T0 + DAY_S + 200
    pzs = store.puzzles()
    rv = pending_reviews(store)
    assert set(rv) == {a, c}
    pick = choose_puzzle(pzs, user_rating(store, now).rating, rv, now)
    assert pick is not None and pick.id == c  # a mais antiga
    r1 = record_attempt(store, c, solved=True, now=now)
    assert not r1.rated and r1.review == ReviewState(1, now + 3 * DAY_S)
    r2 = record_attempt(store, c, solved=True, now=now + 3 * DAY_S)
    assert r2.review == ReviewState(2, now + 10 * DAY_S)
    r3 = record_attempt(store, c, solved=True, now=now + 10 * DAY_S)
    assert r3.review is None and c not in pending_reviews(store)
    # 30 dias sem treinar: a incerteza (RD) do seu rating cresce
    rd_now = user_rating(store, now + 10 * DAY_S).rd
    assert user_rating(store, now + 40 * DAY_S).rd > rd_now
    log = store.puzzle_attempt_log()
    assert len(log) == 7 and [x[4] for x in log].count(True) == 3
    with pytest.raises(KeyError):
        record_attempt(store, 999, True, now=T0)


def test_harvested_sessions_are_remembered(tmp_path):
    store = ProgressStore(tmp_path / "h.sqlite3")
    assert store.harvested_sessions() == set()
    store.mark_session_harvested("s1", 3, now=T0)
    store.mark_session_harvested("s2", 0)
    assert store.harvested_sessions() == {"s1", "s2"}
    # outro objeto no mesmo arquivo enxerga as tabelas novas (criadas sob demanda)
    assert ProgressStore(tmp_path / "h.sqlite3").harvested_sessions() == {"s1", "s2"}
