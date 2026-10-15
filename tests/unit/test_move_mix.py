"""Mistura de lances: muito bons + aprendidos + razoáveis, e o ciclo "experimenta → aprende"."""

from __future__ import annotations

import collections

import chess
import pytest

from argus.chess.move_mix import (
    LEARNED_MAX_LOSS,
    LearnedMoves,
    MixPolicy,
    MoveMix,
    Source,
    mix_report,
)
from argus.chess.strength import strength_from_value
from argus.domain.types import EngineAnalysis, EngineLine
from argus.storage.learning import LearningStore


def _analysis(board: chess.Board, values: dict[str, int]) -> EngineAnalysis:
    """Linhas falsas: ``values`` = uci -> valor para QUEM JOGA (cp)."""
    lines = []
    for i, (uci, v) in enumerate(sorted(values.items(), key=lambda kv: -kv[1])):
        white = v if board.turn == chess.WHITE else -v
        lines.append(EngineLine(i + 1, (uci,), ("?",), white, None, 14))
    return EngineAnalysis("x", board.fen(), tuple(lines), 14, 1, 1, 1.0, lines[0].moves_uci[0], True)


START = chess.Board()
VALUES = {
    "e2e4": 40,  # muito bom (perda 0)
    "d2d4": 30,  # muito bom (10)
    "g1f3": 20,  # muito bom (20)
    "c2c4": 5,  # razoável (35)
    "b1c3": -40,  # razoável (80)
    "g2g3": -90,  # razoável (130)
    "a2a3": -200,  # fora (240)
}


class FakeLearned:
    def __init__(self, moves: dict[str, tuple[float, str]]) -> None:
        self.moves = moves

    def learned_moves(self, board: chess.Board) -> dict[str, tuple[float, str]]:
        return self.moves


def test_moves_are_split_into_three_sources() -> None:
    learned = FakeLearned(
        {"c2c4": (3.0, "visto 3×"), "a2a3": (9.0, "visto 9×"), "h2h4": (5.0, "sem avaliação")}
    )
    rep = mix_report(START, _analysis(START, VALUES), MoveMix(50, 30, 20), learned)
    by = {s: {o.uci for o in opts} for s, opts in rep.options.items()}
    assert by[Source.VERY_GOOD] == {"e2e4", "d2d4", "g1f3"}
    assert by[Source.REASONABLE] == {"c2c4", "b1c3", "g2g3"}
    # a2a3 perde 240 cp (> LEARNED_MAX_LOSS) e h2h4 não tem avaliação: nenhum dos dois entra
    assert by[Source.LEARNED] == {"c2c4"} and LEARNED_MAX_LOSS < 240
    assert rep.source_prob == pytest.approx(
        {Source.VERY_GOOD: 0.5, Source.LEARNED: 0.3, Source.REASONABLE: 0.2}
    )
    probs = rep.move_probabilities()
    assert sum(probs.values()) == pytest.approx(1.0)
    assert "a2a3" not in probs and "h2h4" not in probs
    assert probs["e2e4"] > probs["g1f3"]  # dentro dos muito bons, a melhor pesa mais


def test_missing_source_gives_its_weight_to_the_others() -> None:
    rep = mix_report(START, _analysis(START, VALUES), MoveMix(50, 30, 20), learned=None)
    assert Source.LEARNED not in rep.options
    assert rep.source_prob == pytest.approx({Source.VERY_GOOD: 50 / 70, Source.REASONABLE: 20 / 70})
    only_best = mix_report(START, _analysis(START, {"e2e4": 10}), MoveMix(0, 0, 100))
    assert only_best.source_prob == {Source.VERY_GOOD: 1.0}  # só há lance muito bom: ele é jogado


def test_policy_draws_sources_with_the_configured_mix() -> None:
    learned = FakeLearned({"b1c3": (2.0, "laboratório: 2V 0E 0D")})
    pol = MixPolicy(strength_from_value(60), MoveMix(50, 30, 20), learned, seed=11)
    assert pol.strength.multipv >= 12
    analysis = _analysis(START, VALUES)
    sources = collections.Counter()
    for _ in range(3000):
        choice = pol.choose(START, analysis)
        assert choice is not None
        sources[choice.source] += 1
        if choice.source == Source.LEARNED.value:
            assert choice.move.uci() == "b1c3" and "2V" in choice.note and choice.learned
            assert "lance aprendido (laboratório: 2V" in choice.describe(START)
    assert sources[Source.VERY_GOOD.value] / 3000 == pytest.approx(0.5, abs=0.03)
    assert sources[Source.LEARNED.value] / 3000 == pytest.approx(0.3, abs=0.03)
    assert sources[Source.REASONABLE.value] / 3000 == pytest.approx(0.2, abs=0.03)
    assert pol.summary().startswith("Mistura: ") and "aprendidos" in pol.summary()


def test_personality_shifts_the_draw_inside_a_source() -> None:
    from argus.chess.personality import personality

    board = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 3 3")
    values = {"g8f6": 20, "f8c5": 18, "f8e7": 5, "d7d6": 12}
    plain = mix_report(board, _analysis(board, values), MoveMix(100, 0, 0)).move_probabilities()
    posit = mix_report(board, _analysis(board, values), MoveMix(100, 0, 0), pers=personality("posicional"))
    # o Posicional gosta de desenvolvimento: Bc5/Nf6/Be7 sobem em relação a …d6
    assert posit.move_probabilities()["d7d6"] < plain["d7d6"]


def test_learned_moves_merge_observation_and_experience(tmp_path) -> None:
    store = LearningStore(tmp_path / "l.sqlite3")
    won = chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
    won.push_san("Ra8#")
    store.record_game(won, chess.WHITE, "custom", "custom")
    learned = LearnedMoves(
        observed=lambda b: [("e2e4", 4, 10.0)] if b.fullmove_number == 1 and b.turn == chess.WHITE else [],
        experience=store.move_stats,
    )
    first = learned.learned_moves(chess.Board())
    assert first["e2e4"][0] == 4.0 and "visto 4×" in first["e2e4"][1]
    mate = learned.learned_moves(chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1"))
    assert "a1a8" in mate and "1V" in mate["a1a8"][1]
    lost = learned.learned_moves(chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1").mirror())
    assert lost == {}  # do outro lado só há derrotas: nada aprendido


def test_reasonable_experiment_that_wins_becomes_learned(tmp_path) -> None:
    """O ciclo: o bot joga um lance razoável, vence, e na partida seguinte ele é "aprendido"."""
    store = LearningStore(tmp_path / "l.sqlite3")
    pol = MixPolicy(strength_from_value(70), MoveMix(0, 50, 50), LearnedMoves(None, store.move_stats), seed=3)
    analysis = _analysis(START, {"e2e4": 40, "b1c3": -40})  # 1.Nc3 é o único razoável
    first = pol.choose(START, analysis)
    assert first is not None and first.source == Source.REASONABLE.value  # nada aprendido ainda
    assert first.move.uci() == "b1c3"
    game = chess.Board()
    for uci in ["b1c3", "f7f6", "e2e4", "g7g5", "d1h5"]:
        game.push_uci(uci)
    assert game.is_checkmate()
    store.record_game(game, chess.WHITE, "custom", "custom")
    learned = pol.choose(START, analysis)
    assert learned is not None and learned.move.uci() == "b1c3"
    rep = mix_report(START, analysis, pol.mix, pol.learned)
    assert {o.uci for o in rep.options.get(Source.LEARNED, [])} == {first.move.uci()}


def test_mix_roundtrip_and_label() -> None:
    mix = MoveMix.from_dict({"very_good": 60, "learned": 25, "reasonable": 15})
    assert MoveMix.from_dict(mix.to_dict()) == mix
    assert mix.label == "muito bom 60% · aprendido 25% · razoável 15%"
    assert MoveMix.from_dict(None) == MoveMix()


def test_make_policy_builds_a_mix_bot_but_not_for_maia_mirror_or_trapper(tmp_path) -> None:
    from argus.sandbox.bots import make_policy
    from argus.storage.observation_store import ObservationStore

    obs = ObservationStore(tmp_path / "o.sqlite3")
    pol = make_policy("custom", 55, "atacante", mix=MoveMix(), observation=obs, seed=1)
    assert isinstance(pol, MixPolicy) and pol.personality is not None and pol.personality.key == "atacante"
    assert "mistura" in pol.label
    trap = make_policy("custom", 55, "armadilheiro", mix=MoveMix(), observation=obs, seed=1)
    try:
        assert not isinstance(trap, MixPolicy)
    finally:
        trap.close()
    assert make_policy("manual", 50, "equilibrado", mix=MoveMix()) is None


def test_structure_experience_generalizes_to_other_positions_with_the_same_pawns(tmp_path) -> None:
    from argus.storage.learning import STRUCTURE_LEVELS, structure_key

    store = LearningStore(tmp_path / "l.sqlite3")
    # partida vencida pelas Brancas em que elas jogaram Cxe5 com uma certa estrutura de peões
    won = chess.Board("r1bqkb1r/ppp2ppp/2n2n2/3pp3/3PP3/2N2N2/PPP2PPP/R1BQKB1R w KQkq - 0 5")
    won.push_san("Nxe5")
    store.record_game(won, chess.WHITE, "custom", "custom", result="1-0")  # adjudicada
    full, cf, de = (lv[0] for lv in STRUCTURE_LEVELS)
    # outra posição (bispo em outra casa, mas a MESMA estrutura de peões) — Cxe5 também é legal
    other = chess.Board("r1bqkb1r/ppp2ppp/2n2n2/3pp3/3PP3/2N2N2/PPPB1PPP/R2QKB1R w KQkq - 0 5")
    assert structure_key(other) == structure_key(chess.Board(won.root().fen()))
    assert store.move_stats(other) == {}  # a posição exata nunca foi vista
    st = store.structure_moves(other)["f3e5"]
    assert (st.level, st.wins, st.draws, st.losses) == (full, 1, 0, 0)  # o nível mais específico vence
    learned = LearnedMoves(None, store.move_stats, store.structure_moves).learned_moves(other)
    assert learned["f3e5"][0] == pytest.approx(st.weight * 1.0)
    assert f"mesma estrutura de peões ({full}): 1V 0E 0D" in learned["f3e5"][1]
    # peões das alas diferentes (a/h) mas o MESMO centro: cai no nível c–f, com peso menor
    flank = chess.Board("r1bqkb1r/1pp2ppp/p1n2n2/3pp3/3PP3/2N2N1P/PPP2PP1/R1BQKB1R w KQkq - 0 6")
    assert structure_key(flank) != structure_key(other)
    st_flank = store.structure_moves(flank)["f3e5"]
    assert st_flank.level == cf and st_flank.weight < st.weight
    # só os peões d/e iguais (c e f diferentes): nível d–e, o mais fraco
    center = chess.Board("r1bqkb1r/pp3ppp/2n2n2/2ppp3/3PP3/2N2N2/PPP2PPP/R1BQKB1R w KQkq - 0 6")
    assert store.structure_moves(center)["f3e5"].level == de
    # na posição exata, vale a experiência exata (sem somar a estrutura de novo)
    exact = LearnedMoves(None, store.move_stats, store.structure_moves).learned_moves(won.root())
    assert exact["f3e5"] == (1.0, "laboratório: 1V 0E 0D")
    # outra peça para a mesma casa não conta (é outro lance)
    knight_elsewhere = chess.Board("r1bqkb1r/ppp2ppp/2n2n2/3pp3/3PP3/2N5/PPP1NPPP/R1BQKB1R w KQkq - 0 5")
    assert "f3e5" not in store.structure_moves(knight_elsewhere)
    assert store.counts()[0] == 1
    store.clear()
    assert store.structure_moves(other) == {}


def test_old_structure_table_is_migrated(tmp_path) -> None:
    import sqlite3

    from argus.storage.learning import STRUCTURE_LEVELS, structure_key

    db = tmp_path / "old.sqlite3"
    board = chess.Board()
    with sqlite3.connect(db) as con:
        con.execute(
            "CREATE TABLE lab_struct_moves (struct_key TEXT NOT NULL, move_key TEXT NOT NULL, wins INTEGER NOT NULL "
            "DEFAULT 0, draws INTEGER NOT NULL DEFAULT 0, losses INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY (struct_key, move_key))"
        )
        con.execute("INSERT INTO lab_struct_moves VALUES (?, 'Pe2e4', 3, 0, 1)", (structure_key(board),))
    store = LearningStore(db)
    st = store.structure_moves(board)["e2e4"]
    assert (st.level, st.wins, st.losses) == (STRUCTURE_LEVELS[0][0], 3, 1)
    with sqlite3.connect(db) as con:
        assert not con.execute("SELECT 1 FROM sqlite_master WHERE name='lab_struct_moves'").fetchone()
    LearningStore(db)  # reabrir não duplica nem falha


def test_record_game_accepts_a_declared_result_and_ignores_unfinished(tmp_path) -> None:
    store = LearningStore(tmp_path / "l.sqlite3")
    board = chess.Board()
    board.push_san("e4")
    store.record_game(board, chess.WHITE, "a", "b")  # sem fim e sem resultado declarado: ignorada
    assert store.counts() == (0, 0)
    store.record_game(board, chess.WHITE, "a", "b", result="0-1")
    assert store.move_stats(chess.Board()) == {"e2e4": (0, 0, 1)}
    store.record_game(board, chess.WHITE, "a", "b", result="*")
    assert store.counts()[0] == 1
