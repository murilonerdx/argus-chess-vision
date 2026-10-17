"""Aprendizado por observação: equivalência com o modelo dos bots, recuperação de um estilo
conhecido, estudo com motor falso, armazenamento e o bot espelho."""

from __future__ import annotations

import random

import chess
import numpy as np
import pytest

from argus.chess.move_tags import Tag
from argus.chess.observation import (
    LEARNED_TAGS,
    OUTSIDE_RANK,
    Decision,
    MirrorPolicy,
    ObservedBook,
    ObservedModel,
    ObservedProfile,
    Option,
    featurize,
    fit_profile,
    holdout_report,
    mirror_key,
    mirror_player,
    probabilities,
    study_game,
)
from argus.chess.personality import Personality
from argus.chess.strength import pick_probabilities, strength_from_value, weigh_candidates
from argus.domain.types import EngineAnalysis, EngineLine
from argus.storage.observation_store import ObservationStore, refit, study_pending
from argus.storage.progress import ProgressStore


def _score(board: chess.Board, uci: str) -> int:
    """Valor determinístico (para quem joga) de um lance — o "motor falso"."""
    return (sum(ord(c) * (i + 3) for i, c in enumerate(board.epd() + uci)) % 400) - 200


class FakeEngine:
    def __init__(self, lines: int = 6) -> None:
        self.lines = lines
        self.calls = 0

    def analyse(self, board: chess.Board, position_id: str, profile: object) -> EngineAnalysis:
        self.calls += 1
        mover = board.turn
        legal = sorted((m.uci() for m in board.legal_moves), key=lambda u: -_score(board, u))
        n = min(self.lines, getattr(profile, "multipv", self.lines))
        out = []
        for i, u in enumerate(legal[:n]):
            v = _score(board, u)
            white = v if mover == chess.WHITE else -v
            out.append(EngineLine(i + 1, (u,), ("?",), white, None, 12))
        return EngineAnalysis(
            position_id, board.fen(), tuple(out), 12, 1000, 1000, 1.0, legal[0] if legal else None, True
        )


POSITIONS = [
    chess.STARTING_FEN,
    "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4",
    "r2q1rk1/ppp2ppp/2np1n2/2b1p1B1/2B1P1b1/2NP1N2/PPP2PPP/R2Q1RK1 w - - 4 8",
    "8/5pk1/6p1/3R4/1r6/6P1/5PK1/8 b - - 0 40",
]


@pytest.mark.parametrize("fen", POSITIONS)
@pytest.mark.parametrize("value", [8, 35, 60, 90, 100])
def test_probabilities_match_weigh_candidates(fen: str, value: int) -> None:
    board = chess.Board(fen)
    engine = FakeEngine(lines=6)
    analysis = engine.analyse(board, "x", type("P", (), {"multipv": 6})())
    played = chess.Move.from_uci(analysis.lines[-1].moves_uci[0])
    decision = study_game_one(board, played, engine)
    bonus = np.zeros(len(LEARNED_TAGS))
    bonus[LEARNED_TAGS.index(Tag.CHECK)] = 70
    bonus[LEARNED_TAGS.index(Tag.CAPTURE)] = 45
    bonus[LEARNED_TAGS.index(Tag.QUIET)] = -35
    bonus[LEARNED_TAGS.index(Tag.DEVELOPMENT)] = 120
    pers = Personality(
        "t",
        "T",
        "",
        "#000",
        tag_bonus={t: float(b) for t, b in zip(LEARNED_TAGS, bonus, strict=True)},
        book_bonus=0.0,
    )
    expected = pick_probabilities(
        weigh_candidates(board, analysis, strength_from_value(value), pers=pers, natural=True)
    )
    p, _ = probabilities(featurize([decision]), value, bonus)
    got = {o.uci: float(p[0, j]) for j, o in enumerate(decision.options)}
    for uci, prob in got.items():
        assert prob == pytest.approx(expected.get(uci, 0.0), abs=1e-9), uci
    assert sum(got.values()) == pytest.approx(1.0)


def study_game_one(board: chess.Board, move: chess.Move, engine: FakeEngine) -> Decision:
    from argus.chess.observation import study_position

    d = study_position(board, move, engine, ply=1)
    assert d is not None
    return d


def _synthetic(n: int, value: int, bonus: dict[Tag, float], seed: int) -> list[Decision]:
    rng = random.Random(seed)
    vec = np.array([bonus.get(t, 0.0) for t in LEARNED_TAGS])
    rows = []
    for i in range(n):
        k = 12
        values = [0, *sorted((-int(rng.expovariate(1 / 70.0)) for _ in range(k - 1)), reverse=True)]
        opts = []
        for j, v in enumerate(values):
            tags = tuple(t.value for t in LEARNED_TAGS if rng.random() < 0.22)
            opts.append(Option(f"m{j}", v, j, tags))
        rows.append(Decision("fen", "m0", tuple(opts), i, "meio-jogo", "normal"))
    p, _ = probabilities(featurize(rows), value, vec)
    out = []
    for i, d in enumerate(rows):
        j = rng.choices(range(len(d.options)), weights=list(p[i]))[0]
        out.append(Decision(d.fen, d.options[j].uci, d.options, d.ply, d.phase, d.difficulty))
    return out


def test_fit_recovers_a_known_style_and_strength() -> None:
    truth = {Tag.CHECK: 80.0, Tag.QUIET: -50.0, Tag.TRADE: 40.0}
    decisions = _synthetic(1500, 40, truth, seed=3)
    prof = fit_profile(decisions, "sintético", games=30)
    assert prof is not None
    assert abs(prof.strength - 40) <= 12
    assert prof.tag_bonus[Tag.CHECK.value] > 40
    assert prof.tag_bonus[Tag.QUIET.value] < -20
    assert prof.tag_bonus[Tag.TRADE.value] > 15
    for t in LEARNED_TAGS:
        if t not in truth:
            assert abs(prof.tag_bonus[t.value]) < 30, t
    assert prof.style_gain > 0
    assert "Prefere dar xeques" in " ".join(prof.signature())


def test_fit_tells_strong_and_weak_players_apart() -> None:
    strong = fit_profile(_synthetic(600, 85, {}, seed=5), "forte", 10)
    weak = fit_profile(_synthetic(600, 15, {}, seed=6), "fraco", 10)
    assert strong is not None and weak is not None
    assert strong.strength - weak.strength >= 40
    assert strong.acpl < weak.acpl


def test_holdout_mirror_beats_strength_only_when_there_is_a_style() -> None:
    truth = {Tag.CHECK: 90.0, Tag.CAPTURE: 60.0, Tag.QUIET: -60.0}
    decisions = _synthetic(1600, 45, truth, seed=11)
    rep = holdout_report(decisions[:1200], decisions[1200:])
    assert rep["ll_mirror"] > rep["ll_strength_only"]
    assert rep["top1_mirror"] >= rep["top1_strength_only"]


def test_too_few_decisions_gives_no_profile() -> None:
    assert fit_profile(_synthetic(5, 50, {}, seed=1), "x", 1) is None


def test_study_game_adds_the_played_move_outside_the_lines() -> None:
    board = chess.Board()
    for san in ["e4", "e5", "Nf3", "Nc6", "Bc4", "Nf6", "Ng5", "d5", "exd5", "Na5"]:
        board.push_san(san)
    engine = FakeEngine(lines=3)
    decisions = study_game(board, chess.WHITE, engine, time_s=0.01, multipv=3)
    assert len(decisions) == 5
    assert all(d.played_option is not None for d in decisions)
    outside = [d for d in decisions if d.played_option is not None and d.played_option.rank == OUTSIDE_RANK]
    inside = [d for d in decisions if d.played_option is not None and d.played_option.rank != OUTSIDE_RANK]
    assert outside
    for d in outside:
        assert len(d.options) == 4  # 3 linhas + o lance jogado
    for d in inside:
        assert len(d.options) == 3
    assert decisions[0].phase == "abertura"
    rt = Decision.from_json(decisions[2].to_json())
    assert rt == decisions[2]


def test_store_records_both_players_and_migrates_rival_moves(tmp_path) -> None:
    db = tmp_path / "argus.sqlite3"
    progress = ProgressStore(db)
    old = chess.Board()
    old.push_san("d4")
    progress.record_human_moves(old, chess.WHITE, {})
    store = ObservationStore(db)
    assert store.moves("Você", chess.Board()) == [("d2d4", 1, 0.0)]

    board = chess.Board()
    for san in ["e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6"]:
        board.push_san(san)
    gid_you = store.add_game(board, chess.WHITE, "Você", "Monitor", opponent="Fulano")
    gid_opp = store.add_game(board, chess.BLACK, "Fulano", "Monitor", opponent="Você")
    assert gid_you and gid_opp
    assert store.add_game(board, chess.BLACK, "Fulano", "Monitor") is None  # mesma partida
    after_e4 = chess.Board()
    after_e4.push_san("e4")
    assert store.moves("Fulano", after_e4) == [("c7c5", 1, 0.0)]
    assert store.moves(None, chess.Board())[0][1] >= 1
    names = {p.player: p for p in store.players()}
    assert names["Fulano"].games == 1 and names["Fulano"].pending == 1
    pend = store.pending("Fulano")
    assert len(pend) == 1 and pend[0].color == chess.BLACK and len(pend[0].board.move_stack) == 8
    rep = store.repertoire("Fulano")
    assert rep and rep[0][0].startswith("e4 c5")

    profiles = study_pending(store, FakeEngine(lines=8), player="Fulano")
    assert profiles == []  # 4 decisões: pouco para ajustar
    assert store.pending("Fulano") == [] and len(store.decisions("Fulano")) == 4
    assert refit(store, "Fulano") is None
    store.delete_player("Fulano")
    assert "Fulano" not in {p.player for p in store.players()}


def test_import_pgn_picks_the_named_player(tmp_path) -> None:
    store = ObservationStore(tmp_path / "a.sqlite3")
    pgn = (
        '[White "Beltrano"]\n[Black "Ciclano"]\n\n1. d4 d5 2. c4 e6 3. Nc3 Nf6 4. Bg5 Be7 *\n\n'
        '[White "Ciclano"]\n[Black "Beltrano"]\n\n1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 4. Ba4 Nf6 *\n\n'
        '[White "Outro"]\n[Black "Mais um"]\n\n1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 4. Ba4 Nf6 *\n'
    )
    added, skipped = store.import_pgn(pgn, "beltrano")
    assert (added, skipped) == (2, 1)
    assert {g.color for g in store.pending("beltrano")} == {chess.WHITE, chess.BLACK}


def test_mirror_repeats_observed_moves_and_book_interface(tmp_path) -> None:
    store = ObservationStore(tmp_path / "a.sqlite3")
    for last in ["Nf6", "Bc5", "d6", "h6", "a6", "Be7"]:
        b = chess.Board()
        for san in ["e4", "e5", "Nf3", "Nc6", "Bc4", last]:
            b.push_san(san)
        assert store.add_game(b, chess.WHITE, "Fulano", "teste") is not None
    book = ObservedBook(store.replies_of("Fulano"), "Fulano")
    known = book.known_moves(chess.Board())
    assert known[0].move_uci == "e2e4" and known[0].named is None and known[0].lines >= 2
    prof = ObservedProfile("Fulano", 6, 30, 40, tag_bonus={Tag.CHECK.value: 30.0})
    pol = MirrorPolicy(prof, book, seed=1)
    engine = FakeEngine(lines=8)
    picks = []
    for _ in range(30):
        board = chess.Board()
        choice = pol.choose(board, engine.analyse(board, "x", type("P", (), {"multipv": 8})()))
        assert choice is not None
        picks.append(choice.move.uci())
    assert picks.count("e2e4") >= 24  # visto 6× → repete com confiança 6/7
    assert pol.imitated >= 24
    assert pol.personality is not None and pol.personality.tag_bonus[Tag.CHECK] == 30.0
    assert "Espelho: Fulano" in pol.label
    model = ObservedModel(store.replies_of("Fulano"), "Fulano")
    dist = model.reply_distribution(chess.Board())
    assert max(dist, key=lambda u: dist[u]) == "e2e4"
    assert mirror_player(mirror_key("Fulano")) == "Fulano" and mirror_player("atacante") is None
    assert ObservedProfile.from_json(prof.to_json()) == prof


def test_cross_validation_does_not_invent_a_style() -> None:
    plain = fit_profile(_synthetic(900, 40, {}, seed=4), "sem estilo", 20)
    styled = fit_profile(_synthetic(900, 40, {Tag.CHECK: 80.0, Tag.QUIET: -50.0}, seed=4), "com estilo", 20)
    assert plain is not None and styled is not None
    assert plain.style_prior == 0 and plain.shown_bonus() == [] and plain.signature() == []
    assert styled.style_prior > 0
    assert styled.tag_bonus[Tag.CHECK.value] == pytest.approx(80, abs=20)
    assert styled.tag_bonus[Tag.QUIET.value] == pytest.approx(-50, abs=20)


def test_few_decisions_never_show_invented_tastes() -> None:
    prof = fit_profile(_synthetic(80, 40, {Tag.CHECK: 80.0}, seed=8), "poucos", 2)
    assert prof is not None and prof.style_prior == 0
    assert all(v == 0 for v in prof.tag_bonus.values()) and prof.shown_bonus() == []
    from argus.ui.pages.learning_page import profile_lines

    assert "poucos lances para avaliar o estilo" in profile_lines(prof)["fit"]
