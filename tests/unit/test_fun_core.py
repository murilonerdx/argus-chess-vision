"""Força contínua, dificuldade, personalidades, rival, narração, resumo e progresso local."""

from __future__ import annotations

import random
from collections import Counter

import chess
import pytest

from argus.chess.coach import MoveQuality, MoveReview
from argus.chess.move_tags import Tag, move_tags
from argus.chess.narration import narrate
from argus.chess.personality import PERSONALITIES, personality
from argus.chess.strength import (
    LEVELS,
    Difficulty,
    pick_probabilities,
    position_difficulty,
    strength_from_value,
    time_pressure_factor,
    weigh_candidates,
)
from argus.chess.summary import move_accuracy, summarize, win_pct
from argus.domain.types import EngineAnalysis, EngineLine
from argus.storage.progress import ACHIEVEMENTS, YOU, ProgressStore, adapt_strength, expected_score


def _an(board: chess.Board, lines: list[tuple[str, int, tuple[int, int, int] | None]]) -> EngineAnalysis:
    els = []
    for i, (uci, cp, wdl) in enumerate(lines):
        els.append(EngineLine(i + 1, (uci,), (board.san(chess.Move.from_uci(uci)),), cp, None, 12, wdl))
    return EngineAnalysis("p", board.fen(), tuple(els), 12, 1, 1, 1.0, lines[0][0], True)


def test_strength_from_value_is_monotonic_and_ends_at_super():
    levels = [strength_from_value(v) for v in range(0, 100, 5)]
    temps = [lv.temperature_cp for lv in levels]
    losses = [lv.max_loss_cp for lv in levels]
    rates = [lv.error_rate for lv in levels]
    assert temps == sorted(temps, reverse=True) and losses == sorted(losses, reverse=True)
    assert rates == sorted(rates, reverse=True) and rates[0] == pytest.approx(0.85) and rates[-1] < 0.1
    assert strength_from_value(99).error_rate < 0.02
    assert strength_from_value(40).error_rate == pytest.approx(0.45)  # ~Maia 1100–1500 na medição
    assert strength_from_value(100).temperature_cp == 0 and strength_from_value(150).multipv == 1
    assert strength_from_value(-5).key == "forca-0" and strength_from_value(40).multipv == 20
    assert LEVELS["iniciante"].error_rate == 0  # presets clássicos sem o modelo de erro


def test_maia_equivalent_labels():
    from argus.chess.strength import maia_equivalent

    assert maia_equivalent(10) == "abaixo do Maia 1100" and maia_equivalent(30) == "≈ Maia 1100"
    assert maia_equivalent(50) == "≈ Maia 1500" and maia_equivalent(85) == "acima do Maia 1900"


def test_position_difficulty():
    b = chess.Board()
    b.push_san("e4")
    b.push_san("d5")
    b.push_san("exd5")
    # recaptura com grande diferença para o 2º lance -> óbvio
    assert position_difficulty(b, [("d8d5", -20), ("g8f6", -250)]) == Difficulty.OBVIOUS
    start = chess.Board()
    assert (
        position_difficulty(start, [("e2e4", 30), ("d2d4", 25), ("g1f3", 20), ("c2c4", 15)])
        == Difficulty.COMPLEX
    )
    assert position_difficulty(start, [("e2e4", 300), ("d2d4", 20)]) == Difficulty.TACTICAL
    assert position_difficulty(start, [("e2e4", 30), ("d2d4", -40)]) == Difficulty.NORMAL
    assert time_pressure_factor(None) == 1 and time_pressure_factor(10) > time_pressure_factor(30) > 1


def test_natural_mode_errs_less_on_obvious_moves():
    b = chess.Board()
    for s in ("e4", "d5", "exd5"):
        b.push_san(s)
    # perspectiva das Brancas: recapturar deixa igual; os outros lances deixam as Pretas um peão atrás
    an = _an(b, [("d8d5", 20, None), ("g8f6", 180, None), ("c7c6", 200, None)])
    lv = strength_from_value(30)
    plain = pick_probabilities(weigh_candidates(b, an, lv))
    natural = pick_probabilities(weigh_candidates(b, an, lv, natural=True))
    assert natural["d8d5"] > plain["d8d5"] and natural["d8d5"] > 0.97


ITALIAN = "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 2 3"


def test_personalities_change_preferences_not_the_ceiling():
    b = chess.Board(ITALIAN)
    an = _an(
        b,
        [
            ("d2d3", 30, (100, 850, 50)),  # tranquilo e seguro
            ("c4f7", -40, (250, 300, 450)),  # Bxf7+ sacrifício, arriscado
            ("e1g1", 25, (90, 860, 50)),  # roque
        ],
    )
    lv = strength_from_value(50)
    probs = {
        k: pick_probabilities(weigh_candidates(b, an, lv, pers=personality(k)))
        for k in ("equilibrado", "atacante", "muralha", "posicional")
    }
    assert probs["atacante"]["c4f7"] > probs["equilibrado"]["c4f7"] > probs["muralha"]["c4f7"]
    assert probs["posicional"]["e1g1"] > probs["equilibrado"]["e1g1"]
    strong = strength_from_value(95)  # forte: o estilo pesa pouco e o sacrifício (-0,7) sai bem menos
    p_strong = pick_probabilities(weigh_candidates(b, an, strong, pers=personality("atacante")))["c4f7"]
    assert p_strong < 0.1 and p_strong < probs["atacante"]["c4f7"] / 3
    assert set(PERSONALITIES) >= {"atacante", "muralha", "gambiteiro", "caotico", "posicional", "rival"}


def test_gambiteiro_prefers_gambits_from_the_book():
    from argus.chess.openings import default_book

    book = default_book()
    assert book is not None
    b = chess.Board()
    b.push_san("e4")
    b.push_san("e5")
    an = _an(b, [("g1f3", 40, None), ("f2f4", 0, None), ("b1c3", 20, None)])  # f4 = Gambito do Rei
    lv = strength_from_value(40)
    eq = pick_probabilities(weigh_candidates(b, an, lv, pers=personality("equilibrado"), openings=book))
    gb = pick_probabilities(weigh_candidates(b, an, lv, pers=personality("gambiteiro"), openings=book))
    assert gb["f2f4"] > 1.4 * eq["f2f4"]
    assert max(gb, key=gb.__getitem__) == "f2f4" and max(eq, key=eq.__getitem__) == "g1f3"


class _Rival:
    def __init__(self, data: dict[str, list[tuple[str, int, float]]]) -> None:
        self.data = data

    def human_replies(self, board: chess.Board) -> list[tuple[str, int, float]]:
        return self.data.get(board.epd(), [])


def test_rival_steers_to_positions_where_you_err():
    b = chess.Board()
    after_d4 = b.copy()
    after_d4.push_san("d4")
    rival = _Rival({after_d4.epd(): [("f7f5", 4, 200.0)]})  # você costuma errar depois de 1.d4
    an = _an(b, [("e2e4", 30, None), ("d2d4", 25, None)])
    lv = strength_from_value(50)
    plain = pick_probabilities(weigh_candidates(b, an, lv, pers=personality("equilibrado"), rival=rival))
    riv = pick_probabilities(weigh_candidates(b, an, lv, pers=personality("rival"), rival=rival))
    assert riv["d2d4"] > plain["d2d4"]


def test_fork_and_pin_tags_and_narration():
    fork = chess.Board("r3k3/5q2/8/8/4N3/8/8/4K3 w - - 0 1")
    mv = fork.parse_san("Nd6+")
    assert Tag.FORK in move_tags(fork, mv)
    assert "Garfo de cavalo!" in narrate(fork, mv)
    pin = chess.Board("4k3/3n4/8/8/8/8/8/4KB2 w - - 0 1")
    assert Tag.PIN in move_tags(pin, pin.parse_san("Bb5"))
    assert "Cravada" in narrate(pin, pin.parse_san("Bb5"))
    mate = chess.Board("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4")
    assert narrate(mate, mate.parse_san("Qxf7#")).endswith("Xeque-mate!")
    castle = chess.Board("r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4")
    assert "Roque pequeno." in narrate(castle, castle.parse_san("O-O"), opening="Italian Game")
    rng = random.Random(0)
    lines = {
        narrate(chess.Board(), chess.Move.from_uci("g1f3"), pers=personality("atacante"), rng=rng)
        for _ in range(30)
    }
    assert any("Atacante:" in t for t in lines)


def _rv(
    ply: int, color: chess.Color, quality: MoveQuality, loss: int, after_white: int, san: str = "x"
) -> MoveReview:
    return MoveReview(ply, "e2e4", san, color, quality, loss, None, None, after_white)


def test_summary_accuracy_and_key_moments():
    assert win_pct(0) == 50 and win_pct(1000) > 97 and win_pct(-100_000) < 3
    assert move_accuracy(60, 60) == pytest.approx(100.0, abs=0.01)
    assert move_accuracy(60, 30) < 30
    reviews = {
        1: _rv(1, chess.WHITE, MoveQuality.BEST, 0, 30, "e4"),
        2: _rv(2, chess.BLACK, MoveQuality.BLUNDER, 600, 630, "f6"),  # Pretas despencam
        3: _rv(3, chess.WHITE, MoveQuality.BEST, 0, 640, "Qh5+"),  # Brancas aproveitam
        4: _rv(4, chess.BLACK, MoveQuality.GOOD, 20, 660, "g6"),
    }
    s = summarize(reviews, "1-0")
    assert s.accuracy[chess.WHITE] == pytest.approx(100.0, abs=0.5)
    assert s.accuracy[chess.BLACK] is not None and s.accuracy[chess.BLACK] < 70
    assert s.decisive is not None and s.decisive.san == "f6" and s.decisive.color == chess.BLACK
    assert s.punished[chess.WHITE] is not None and s.punished[chess.WHITE].san == "Qh5+"
    assert s.counts[chess.BLACK][MoveQuality.BLUNDER] == 1
    assert s.lines[0] == "Resultado: 1-0" and any("Momento decisivo: 1…f6" in ln for ln in s.lines)


def test_elo_adaptive_and_achievements(tmp_path):
    assert expected_score(1500, 1500) == 0.5 and expected_score(1700, 1500) > 0.7
    assert adapt_strength(50, 1.0) < 50 < adapt_strength(50, 0.0) and adapt_strength(50, 0.5) == 50
    assert adapt_strength(99, 0.0) == 100 and adapt_strength(1, 1.0) == 0
    store = ProgressStore(tmp_path / "p.sqlite3")
    ra, rb = store.record_result(YOU, "Atacante 60", 1.0, 1200, 1440)
    assert ra > 1200 and rb < 1440
    assert store.rating(YOU) == (pytest.approx(ra), 1)
    assert [n for n, _, _ in store.leaderboard()] == ["Atacante 60", YOU]
    assert len(store.history(YOU)) == 1
    assert store.unlock("first_win") and not store.unlock("first_win")
    with pytest.raises(KeyError):
        store.unlock("nao-existe")
    assert set(store.achievements()) == {"first_win"} and len(ACHIEVEMENTS) >= 10
    assert store.bump("x") == 1 and store.bump("x") == 2 and store.bump("x", reset=True) == 0


def _fools() -> chess.Board:
    b = chess.Board()
    for s in ("f3", "e5", "g4", "Qh4#"):
        b.push_san(s)
    return b


def test_human_game_streak_and_comeback(tmp_path):
    store = ProgressStore(tmp_path / "p.sqlite3")
    mate = _fools()  # Pretas vencem
    got: list[str] = []
    for _ in range(3):
        got += store.record_human_game(mate, chess.BLACK, "Iniciante 10", 740, {}, min_eval_seen=-400)
    assert "Primeira vitória" in got and "Em chamas" in got and "Virada" in got
    assert store.counter("win_streak") == 3
    store.record_human_game(mate, chess.WHITE, "Forte 80", 1720, {})  # derrota zera a sequência
    assert store.counter("win_streak") == 0


def test_puzzles_from_your_mistakes(tmp_path):
    store = ProgressStore(tmp_path / "p.sqlite3")
    b = _fools()
    start = chess.Board()
    after_f3 = start.copy()
    after_f3.push_san("f3")
    after_e5 = after_f3.copy()
    after_e5.push_san("e5")
    analyses = {
        2: EngineAnalysis(
            "a",
            after_e5.fen(),
            (
                EngineLine(1, ("e2e4",), ("e4",), -10, None, 12),
                EngineLine(2, ("e2e3",), ("e3",), -40, None, 12),
                EngineLine(3, ("d2d4",), ("d4",), -120, None, 12),
            ),
            12,
            1,
            1,
            1.0,
            "e2e4",
            True,
        )
    }
    reviews = {3: _rv(3, chess.WHITE, MoveQuality.BLUNDER, 900, -100_000, "g4")}
    assert store.add_puzzles_from_game(b, reviews, analyses, chess.WHITE, "teste") == 1
    assert store.add_puzzles_from_game(b, reviews, analyses, chess.WHITE, "teste") == 0  # sem duplicar
    (pz,) = store.puzzles()
    assert pz.fen == after_e5.fen() and pz.accepted == ("e2e4", "e2e3") and pz.played_san == "g4"
    assert not store.attempt_puzzle(pz.id, "d2d4")
    assert store.attempt_puzzle(pz.id, "e2e3")
    (pz,) = store.puzzles()
    assert pz.solved and pz.attempts == 2 and store.puzzles(only_unsolved=True) == []


def test_human_moves_feed_the_rival(tmp_path):
    store = ProgressStore(tmp_path / "p.sqlite3")
    b = _fools()
    reviews = {3: _rv(3, chess.WHITE, MoveQuality.BLUNDER, 900, -100_000, "g4")}
    assert store.record_human_moves(b, chess.WHITE, reviews) == 2
    store.record_human_moves(b, chess.WHITE, reviews)
    after = chess.Board()
    for s in ("f3", "e5"):
        after.push_san(s)
    (reply,) = store.human_replies(after)
    assert reply[0] == "g2g4" and reply[1] == 2 and reply[2] == 900.0


def test_policy_counter_uses_personality(tmp_path):
    from argus.chess.strength import MovePolicy

    b = chess.Board(ITALIAN)
    an = _an(b, [("d2d3", 30, (100, 850, 50)), ("c4f7", -40, (250, 300, 450)), ("e1g1", 25, (90, 860, 50))])
    pol = MovePolicy(strength_from_value(50), seed=3, personality=personality("atacante"), natural=True)
    freq = Counter(pol.choose(b, an).move.uci() for _ in range(300))  # type: ignore[union-attr]
    assert freq["c4f7"] > 30 and pol.last_difficulty is not None
    assert pol.label == "Força 50 · Atacante"


def test_error_model_mixes_good_play_with_occasional_blunders():
    b = chess.Board()
    an = _an(b, [("e2e4", 40, None), ("d2d4", 35, None), ("g1f3", 30, None), ("g2g4", -260, None)])
    weak = pick_probabilities(weigh_candidates(b, an, strength_from_value(0)))
    mid = pick_probabilities(weigh_candidates(b, an, strength_from_value(60)))
    assert abs(sum(weak.values()) - 1) < 1e-9
    # o erro grave existe, mas é raro, e mais raro quanto maior a força
    assert 0.02 < weak["g2g4"] < 0.25 and mid["g2g4"] < weak["g2g4"] / 3
    assert weak["e2e4"] + weak["d2d4"] + weak["g1f3"] > 0.75
