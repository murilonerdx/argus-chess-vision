"""Repetição espaçada SM-2 dos cartões do repertório, com datas injetadas."""

from __future__ import annotations

import datetime as dt

import pytest

from argus.chess.srs import DAY, LEECH_LAPSES, MIN_EASE, Card, day_end, day_start, due, new_card, sm2


def _t(day: int, hour: int = 9, minute: int = 0) -> float:
    """Instante local em janeiro de 2026 (longe de mudanças de horário de verão)."""
    return dt.datetime(2026, 1, day, hour, minute).timestamp()


def test_sm2_textbook_sequence():
    c = new_card("pos", "e2e4", _t(1))
    assert c.is_new and c.is_due(_t(1)) and c.ease == 2.5 and c.reps == 0
    c = sm2(c, 5, _t(1))
    assert (c.reps, c.interval, c.ease, c.lapses) == (1, 1.0, 2.6, 0)
    assert c.due == pytest.approx(_t(2)) and c.first_review == _t(1) and not c.is_new
    c = c.grade(5, _t(2))  # mesmo que sm2(...)
    assert (c.reps, c.interval, c.ease) == (2, 6.0, 2.7)
    c = sm2(c, 4, _t(8))
    assert (c.reps, c.interval, c.ease) == (3, 17.0, 2.7)  # ⌈6 × 2,7⌉ = ⌈16,2⌉; nota 4 não muda EF
    c = sm2(c, 3, _t(25))
    assert (c.reps, c.interval) == (4, 46.0) and c.ease == pytest.approx(2.56)  # ⌈17 × 2,7⌉
    assert c.due == pytest.approx(_t(25) + 46 * DAY)
    # erro: recomeça (1 dia), conta um lapso e a facilidade cai 0,54
    c = sm2(c, 1, _t(25) + 46 * DAY)
    assert (c.reps, c.interval, c.lapses) == (0, 1.0, 1) and c.ease == pytest.approx(2.02)
    assert c.first_review == _t(1) and c.last_review == pytest.approx(_t(25) + 46 * DAY)
    c = sm2(c, 5, c.due)
    assert (c.reps, c.interval) == (1, 1.0) and c.ease == pytest.approx(2.12)


def test_sm2_ease_floor_quality_clamp_and_new_failure_is_not_a_lapse():
    c = new_card("pos", "d2d4", _t(1))
    c = sm2(c, 1, _t(1))  # 1º contato errado: ainda não é lapso
    assert c.lapses == 0 and c.reps == 0 and c.interval == 1.0
    for i in range(6):
        c = sm2(c, -3, _t(2 + i))  # nota fora da faixa vira 0
    assert c.ease == MIN_EASE
    c = sm2(c, 9, _t(10))  # vira 5
    assert c.reps == 1 and c.ease == pytest.approx(MIN_EASE + 0.1)


def test_leech_after_four_lapses():
    c = sm2(new_card("pos", "g1f3", _t(1)), 5, _t(1))
    for i in range(LEECH_LAPSES - 1):
        c = sm2(c, 1, _t(2 + i))
        assert not c.leech
    c = sm2(c, 2, _t(9))
    assert c.lapses == LEECH_LAPSES and c.leech


def test_due_is_by_local_calendar_day():
    c = Card("pos", "e2e4", interval=3.0, due=_t(10, 18), reps=2, first_review=_t(1))
    assert c.is_due(_t(10, 8))  # vence hoje às 18 h: já aparece de manhã
    assert not c.is_due(_t(9, 23, 59))
    assert c.days_until_due(_t(9, 23, 59)) == 1 and c.days_until_due(_t(7, 12)) == 3
    assert c.days_until_due(_t(12)) == 0  # atrasado
    assert day_start(_t(10, 18)) == _t(10, 0) and day_end(_t(10, 18)) == _t(11, 0)
    assert not c.mature and Card("x", "e2e4", interval=21.0).mature


def test_due_orders_most_overdue_first():
    a = Card("a", "e2e4", due=_t(5), first_review=_t(1))
    b = Card("b", "e2e4", due=_t(3), first_review=_t(1))
    c = Card("c", "e2e4", due=_t(12), first_review=_t(1))
    n = new_card("n", "e2e4", _t(4))
    assert [x.key for x in due([a, b, c, n], _t(6))] == ["b", "n", "a"]
    assert [x.key for x in due([a, b, c, n], _t(12, 23))] == ["b", "n", "a", "c"]
