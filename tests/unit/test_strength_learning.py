"""Níveis de força do laboratório e aprendizado local (sem motor: análises sintéticas)."""

from __future__ import annotations

import random
from collections import Counter

import chess

from argus.chess.coach import MoveQuality, MoveReview
from argus.chess.strength import LEVELS, MovePolicy, choose_move, learned_bonus, level
from argus.domain.types import EngineAnalysis, EngineLine
from argus.storage.learning import LearningStore, agent_acpl


def _an(board: chess.Board, lines: list[tuple[str, int | None, int | None]]) -> EngineAnalysis:
    """``lines``: (uci, cp perspectiva Brancas, mate perspectiva Brancas)."""
    els = []
    for i, (uci, cp, mate) in enumerate(lines):
        els.append(EngineLine(i + 1, (uci,), (board.san(chess.Move.from_uci(uci)),), cp, mate, 12))
    return EngineAnalysis("p", board.fen(), tuple(els), 12, 1, 1, 1.0, lines[0][0], True)


START_LINES = [
    ("e2e4", 40, None),
    ("d2d4", 35, None),
    ("g1f3", 30, None),
    ("c2c4", 25, None),
    ("b1c3", -10, None),
    ("f2f3", -120, None),
    ("g2g4", -250, None),
    ("b1a3", -60, None),
]


class _Book:
    def __init__(self, stats: dict[str, tuple[int, int, int]]) -> None:
        self.stats = stats

    def move_stats(self, board: chess.Board) -> dict[str, tuple[int, int, int]]:
        return self.stats


def test_super_always_plays_best_line():
    b = chess.Board()
    an = _an(b, START_LINES)
    rng = random.Random(1)
    for _ in range(50):
        ch = choose_move(b, an, LEVELS["super"], rng)
        assert ch is not None and ch.move.uci() == "e2e4" and ch.loss_cp == 0


def test_levels_respect_max_loss_and_get_weaker():
    b = chess.Board()
    an = _an(b, START_LINES)
    mean_loss = {}
    for key in ("forte", "convencional", "iniciante"):
        lv = LEVELS[key]
        rng = random.Random(7)
        losses = []
        for _ in range(2000):
            ch = choose_move(b, an, lv, rng)
            assert ch is not None
            assert ch.loss_cp <= lv.max_loss_cp
            losses.append(ch.loss_cp)
        mean_loss[key] = sum(losses) / len(losses)
    assert 0 < mean_loss["forte"] < mean_loss["convencional"] < mean_loss["iniciante"]
    # "forte" nunca escolhe lances que percam mais de 0,8 peão
    assert all(c.loss_cp <= 80 for c in choose_move(b, an, LEVELS["forte"], random.Random(0)).candidates)  # type: ignore[union-attr]


def test_black_perspective_and_mate_lines():
    b = chess.Board()
    b.push_san("e4")
    # Perspectiva das Brancas: -30 é bom para as Pretas; o mate negativo (Pretas dão mate) é o melhor.
    an = _an(b, [("e7e5", -30, None), ("c7c5", -20, None), ("g7g5", 150, None)])
    ch = choose_move(b, an, LEVELS["super"], random.Random(0))
    assert ch is not None and ch.move.uci() == "e7e5"
    conv = choose_move(b, an, LEVELS["convencional"], random.Random(0))
    assert conv is not None
    losses = {c.move_uci: c.loss_cp for c in conv.candidates}
    assert losses == {"e7e5": 0, "c7c5": 10, "g7g5": 180}


def test_illegal_or_duplicate_lines_are_ignored():
    b = chess.Board()
    bogus = EngineLine(2, ("e7e5",), ("e5",), 50, None, 10)  # lance das Pretas com as Brancas na vez
    an = _an(b, [("d2d4", 20, None)])
    an = EngineAnalysis("p", b.fen(), (an.lines[0], bogus, an.lines[0]), 1, 1, 1, 1.0, "d2d4", True)
    ch = choose_move(b, an, LEVELS["iniciante"], random.Random(0))
    assert ch is not None and ch.move.uci() == "d2d4" and len(ch.candidates) == 1
    empty = EngineAnalysis("p", b.fen(), (), 0, 0, 0, 0.0, None, True)
    assert choose_move(b, empty, LEVELS["iniciante"], random.Random(0)) is None


def test_learned_bonus_shape():
    assert learned_bonus(None, 40) == 0
    assert learned_bonus((3, 0, 0), 0) == 0
    assert learned_bonus((10, 0, 0), 40) > learned_bonus((1, 0, 0), 40) > 0
    assert learned_bonus((0, 0, 4), 40) < 0
    assert learned_bonus((2, 2, 2), 40) == 0


def test_learning_prefers_winning_moves_within_the_level():
    b = chess.Board()
    an = _an(b, START_LINES)
    lv = LEVELS["convencional"]
    book = _Book({"c2c4": (12, 0, 0), "e2e4": (0, 0, 12), "g2g4": (50, 0, 0)})

    def freq(bk: _Book | None) -> Counter[str]:
        rng = random.Random(3)
        return Counter(choose_move(b, an, lv, rng, bk).move.uci() for _ in range(3000))  # type: ignore[union-attr]

    plain, learned = freq(None), freq(book)
    assert learned["c2c4"] > plain["c2c4"] * 1.3
    assert learned["e2e4"] < plain["e2e4"]
    # O histórico nunca libera um lance acima do teto de perda do nível ("forte": 80 cp)
    forte = Counter(
        choose_move(b, an, LEVELS["forte"], random.Random(5), book).move.uci()  # type: ignore[union-attr]
        for _ in range(500)
    )
    assert forte["g2g4"] == 0 and forte["f2f3"] == 0
    # Super inteligente ignora o histórico
    sup = choose_move(b, an, LEVELS["super"], random.Random(0), book)
    assert sup is not None and sup.move.uci() == "e2e4" and not sup.learned


def test_policy_seed_is_reproducible():
    b = chess.Board()
    an = _an(b, START_LINES)
    p1, p2 = MovePolicy(level("iniciante"), seed=42), MovePolicy(level("iniciante"), seed=42)
    s1 = [p1.choose(b, an).move.uci() for _ in range(30)]  # type: ignore[union-attr]
    s2 = [p2.choose(b, an).move.uci() for _ in range(30)]  # type: ignore[union-attr]
    assert s1 == s2 and len(set(s1)) > 1
    assert level("nao-existe").key == "super"


def _fools_mate() -> chess.Board:
    b = chess.Board()
    for san in ("f3", "e5", "g4", "Qh4#"):
        b.push_san(san)
    return b


def test_learning_store_records_both_sides_and_levels(tmp_path):
    store = LearningStore(tmp_path / "l.sqlite3")
    b = _fools_mate()
    store.record_game(b, chess.WHITE, "iniciante", "forte", agent_acpl=350.0)
    store.record_game(b, chess.BLACK, "forte", "iniciante", agent_acpl=0.0)
    start = chess.Board()
    assert store.move_stats(start) == {"f2f3": (0, 0, 2)}  # as Brancas perderam as duas
    after_f3 = start.copy()
    after_f3.push_san("f3")
    assert store.move_stats(after_f3) == {"e7e5": (2, 0, 0)}
    recs = {(r.agent_level, r.opponent_level): r for r in store.level_records()}
    assert recs[("iniciante", "forte")].losses == 1 and recs[("iniciante", "forte")].avg_acpl == 350.0
    assert recs[("forte", "iniciante")].wins == 1 and recs[("forte", "iniciante")].score_pct == 100.0
    assert store.counts() == (2, 4)
    # partida sem resultado não entra; learn=False só atualiza o placar
    store.record_game(chess.Board(), chess.WHITE, "forte", "forte")
    store.record_game(b, chess.WHITE, "convencional", "forte", learn=False)
    assert store.counts() == (3, 4)
    store.clear()
    assert store.counts() == (0, 0) and store.level_records() == []


def test_learning_store_transposition_key_ignores_clocks(tmp_path):
    store = LearningStore(tmp_path / "l.sqlite3", max_plies=2)
    b = _fools_mate()
    store.record_game(b, chess.BLACK, "forte", "forte")
    # mesma posição com relógios diferentes
    pos = chess.Board("rnbqkbnr/pppppppp/8/8/8/5P2/PPPPP1PP/RNBQKBNR b KQkq - 7 30")
    assert store.move_stats(pos) == {"e7e5": (1, 0, 0)}
    assert store.counts()[1] == 2  # max_plies=2


def test_agent_acpl_caps_and_filters_color():
    def rv(color: chess.Color, loss: int | None) -> MoveReview:
        return MoveReview(1, "e2e4", "e4", color, MoveQuality.GOOD, loss, None, None, None)

    reviews = {
        1: rv(chess.WHITE, 20),
        2: rv(chess.BLACK, 500),
        3: rv(chess.WHITE, 99999),
        4: rv(chess.WHITE, None),
    }
    assert agent_acpl(reviews, chess.WHITE) == (20 + 1000) / 2
    assert agent_acpl(reviews, chess.BLACK) == 500
    assert agent_acpl({}, chess.WHITE) is None
