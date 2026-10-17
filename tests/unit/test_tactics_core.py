"""Táticas com motor falso: unicidade, solução de vários lances, corte, temas, rating e colheita."""

from __future__ import annotations

import math

import chess
import pytest

from argus.chess.tactics import (
    HEURISTIC_SHIFT,
    endgame_theme,
    estimate_rating,
    find_tactic,
    harvest_game,
    mating_moves,
    tactic_themes,
)
from tests.unit.tactics_fakes import FakeEngine, FakeHuman, epd_after

# Garfo de cavalo: 1. Cf6+ (rei g8 e dama d7) Rg7 2. Cxd7
FORK = "r5k1/3q1p1p/6p1/3N4/8/8/5PPP/4R1K1 w - - 0 1"
# Légal: 1. Cf6+ gxf6 2. Bxf7#
LEGAL = "r2qkb1r/pp2nppp/3p4/2pNN1B1/2BnP3/3P4/PPP2PPP/R2bK2R w KQkq - 1 1"
# 1. Cxc7 (dama solta) Tb1+ 2. Rh2 é forçado (único lance legal) -> o 2º passo é cortado
HANG = "6k1/2q5/8/3N4/8/7P/1r4P1/7K w - - 0 1"


def _fork_table(third_unique: bool = False) -> dict:
    t = {
        epd_after(FORK): [(["d5f6", "g8g7", "f6d7"], 450, None), (["g2g3"], -470, None)],
        epd_after(FORK, ["d5f6", "g8g7"]): [(["f6d7", "a8a5"], 460, None), (["f6e8", "a8e8"], -300, None)],
    }
    after = epd_after(FORK, ["d5f6", "g8g7", "f6d7", "a8a5"])
    t[after] = (
        [(["d7e5"], 900, None), (["d7f6"], 480, None)]
        if third_unique
        else [(["d7e5"], 480, None), (["d7f6"], 470, None)]
    )
    return t


def test_unique_forcing_move_gives_multi_move_solution():
    eng = FakeEngine(_fork_table())
    t = find_tactic(chess.Board(FORK), eng, max_solver_moves=4)
    assert t is not None
    assert t.solution == ("d5f6", "g8g7", "f6d7")  # o 3º passo não é único: a solução termina
    assert t.player_moves == 2 and t.accepted == ("d5f6",)
    assert t.value_cp == 450 and t.gap_cp == 450 + 470
    assert t.themes[0] == "garfo" and "ganho de material" in t.themes and "final" in t.themes
    assert t.san_line() == "1. Nf6+ Kg7 2. Nxd7" and t.mate_in is None


def test_solution_continues_while_unique_and_respects_max_moves():
    eng = FakeEngine(_fork_table(third_unique=True))
    t = find_tactic(chess.Board(FORK), eng, max_solver_moves=4)
    assert t is not None and t.solution[:5] == ("d5f6", "g8g7", "f6d7", "a8a5", "d7e5")
    short = find_tactic(chess.Board(FORK), FakeEngine(_fork_table(third_unique=True)), max_solver_moves=2)
    assert short is not None and short.solution == ("d5f6", "g8g7", "f6d7")


def test_not_unique_quiet_or_already_winning_is_rejected():
    b = chess.Board(FORK)
    close = FakeEngine({epd_after(FORK): [(["d5f6", "g8g7"], 450, None), (["g2g3"], 330, None)]})
    assert find_tactic(b, close) is None  # 1,2 peão de diferença < 1,5
    assert find_tactic(b, close, gap_cp=100) is not None
    # os dois lances ganham fácil (> +10 limitado): nenhum é "único"
    crushing = FakeEngine({epd_after(FORK): [(["d5f6"], 1800, None), (["g2g3"], 1300, None)]})
    assert find_tactic(b, crushing) is None
    # lance único mas defensivo (quem joga não fica melhor): não é tática
    defend = FakeEngine({epd_after(FORK): [(["d5f6"], 50, None), (["g2g3"], -600, None)]})
    assert find_tactic(b, defend) is None
    # lance tranquilo sem ganho de material
    start = chess.Board()
    quiet = FakeEngine({start.epd(): [(["g1f3"], 300, None), (["a2a3"], 0, None)]})
    assert find_tactic(start, quiet) is None
    # sem a 2ª linha não dá para provar que é único
    single = FakeEngine({epd_after(FORK): [(["d5f6"], 450, None)]})
    assert find_tactic(b, single) is None


def test_swing_from_previous_position_is_required_when_known():
    b = chess.Board(FORK)
    assert find_tactic(b, FakeEngine(_fork_table()), prev_value_cp=400) is None  # já estava ganho
    assert find_tactic(b, FakeEngine(_fork_table()), prev_value_cp=-100) is not None


def test_final_forced_step_is_cut_and_hanging_piece_theme():
    table = {
        epd_after(HANG): [(["d5c7", "b2b1", "h1h2"], 600, None), (["g2g4"], -800, None)],
        epd_after(HANG, ["d5c7", "b2b1"]): [(["h1h2", "b1b7"], 600, None)],
        epd_after(HANG, ["d5c7", "b2b1", "h1h2", "b1b7"]): [(["c7e6"], 600, None), (["c7d5"], 590, None)],
    }
    eng = FakeEngine(table)
    t = find_tactic(chess.Board(HANG), eng)
    assert t is not None and t.solution == ("d5c7",)  # Rh2 era o único lance legal: cortado
    assert "peça pendurada" in t.themes and "ganho de material" in t.themes


def test_mate_in_two_and_mate_in_one_alternatives():
    b = chess.Board(LEGAL)
    table = {
        b.epd(): [(["d5f6", "g7f6", "c4f7"], None, 2), (["e5f7", "e8f7"], -500, None)],
        epd_after(LEGAL, ["d5f6", "g7f6"]): [(["c4f7"], None, 1), (["e5f7"], 300, None)],
    }
    t = find_tactic(b, FakeEngine(table))
    assert t is not None and t.solution == ("d5f6", "g7f6", "c4f7")
    assert t.themes[:2] == ("mate em 2", "sacrifício") and t.mate_in == 2
    # mate em 1 com dois mates: os dois são aceitos
    two = chess.Board("6k1/5ppp/8/8/8/8/5PPP/RR4K1 w - - 0 1")
    assert sorted(mating_moves(two)) == ["a1a8", "b1b8"]
    eng = FakeEngine({two.epd(): [(["a1a8"], None, 1), (["b1b8"], None, 1)]})
    t1 = find_tactic(two, eng)
    assert t1 is not None and t1.solution == ("a1a8",) and set(t1.accepted) == {"a1a8", "b1b8"}
    assert t1.themes[0] == "mate em 1" and t1.rating == 900 + HEURISTIC_SHIFT  # heurística: mate em 1
    # mate em 2 com outra continuação que também dá mate: não é único
    alt = FakeEngine({b.epd(): [(["d5f6", "g7f6", "c4f7"], None, 2), (["e5f7"], None, 4)]})
    assert find_tactic(b, alt) is None


def test_themes_promotion_discovered_attack_and_endgames():
    # promoção
    b = chess.Board("8/4P1k1/8/8/8/8/6K1/8 w - - 0 1")
    assert "promoção" in tactic_themes(b, ["e7e8q"]) and "final de peões" in tactic_themes(b, ["e7e8q"])
    # ataque descoberto: o cavalo sai da frente da torre, que passa a atacar a dama
    d = chess.Board("3q2k1/8/8/8/8/8/3N4/3R2K1 w - - 0 1")
    assert "ataque descoberto" in tactic_themes(d, ["d2e4"])
    assert endgame_theme(chess.Board()) == ""
    assert endgame_theme(chess.Board("8/8/4k3/8/8/2R5/8/4K2r w - - 0 1")) == "final de torre"
    assert endgame_theme(chess.Board("8/8/4k3/8/8/2B5/8/4K2n w - - 0 1")) == "final de peças menores"
    assert endgame_theme(chess.Board("8/8/4k3/8/8/2Q5/8/4K2q w - - 0 1")) == "final de dama"


def test_rating_with_human_model_and_heuristic():
    b = chess.Board(FORK)
    r, by = estimate_rating(b, ["d5f6"], rater=FakeHuman({"d5f6": 0.25, "g2g3": 0.75}))
    assert by == "Maia 1500" and r == round(1500 + 400 * math.log10(3))
    r2, _ = estimate_rating(b, ["d5f6", "g8g7", "f6d7"], rater=FakeHuman({"d5f6": 0.25, "g2g3": 0.75}))
    assert r2 == r + 150  # +150 por lance extra
    hard, _ = estimate_rating(b, ["d5f6"], rater=FakeHuman({"g2g3": 1.0}))
    assert hard == 2600  # p ~ 0: limitado a 2600
    easy, _ = estimate_rating(b, ["d5f6"], rater=FakeHuman({"d5f6": 1.0}))
    assert easy == 600
    # sem modelo (ou modelo que não sabe a posição): heurística pelo tipo do 1º lance
    h, by = estimate_rating(b, ["d5f6"], rater=FakeHuman({}))
    assert by == "heurística" and h == 1400 + HEURISTIC_SHIFT  # xeque
    q, _ = estimate_rating(chess.Board(HANG), ["d5c7"])
    assert q == 1000 + HEURISTIC_SHIFT  # peça de graça


def test_harvest_game_finds_tactic_after_blunder_without_repeating_it():
    root = "r5k1/5p1p/3q2p1/3N4/8/8/5PPP/4R1K1 b - - 0 1"
    table = _fork_table()
    table[epd_after(root)] = [(["d6e6"], 0, None), (["d6d7", "d5f6"], -450, None)]
    eng = FakeEngine(table)
    board = chess.Board(root)
    for u in ("d6d7", "d5f6", "g8g7", "f6d7", "a8a5"):
        board.push_uci(u)
    seen: list[tuple[int, int]] = []
    found = harvest_game(board, eng, on_progress=lambda i, n: seen.append((i, n)))
    assert [(t.ply, t.solution, t.played_uci) for t in found] == [(1, ("d5f6", "g8g7", "f6d7"), "d5f6")]
    assert seen[0] == (0, 6) and seen[-1] == (5, 6)
    # cada posição analisada uma vez + as análises da própria tática (a posição do Cxd7 não repete)
    assert eng.calls.count(epd_after(root, ["d6d7", "d5f6", "g8g7"])) == 2


def test_harvest_respects_stop():
    import threading

    stop = threading.Event()
    stop.set()
    eng = FakeEngine()
    b = chess.Board()
    b.push_uci("e2e4")
    assert harvest_game(b, eng, stop=stop) == [] and eng.calls == []


@pytest.mark.parametrize("fen", [FORK, LEGAL, HANG])
def test_test_positions_are_legal(fen):
    assert chess.Board(fen).is_valid()


def test_mate_against_a_huge_advantage_is_not_a_unique_move():
    """Revisão adversarial: "mate contra +12" contava como lance único; a análise funda achava mate
    nos dois. Agora vale o mesmo gap limitado de sempre (mate = +10)."""
    b = chess.Board(LEGAL)
    huge = FakeEngine({b.epd(): [(["d5f6", "g7f6", "c4f7"], None, 2), (["e5f7", "e8f7"], 1200, None)]})
    assert find_tactic(b, huge) is None
    table = {
        b.epd(): [(["d5f6", "g7f6", "c4f7"], None, 2), (["e5f7", "e8f7"], 840, None)],
        epd_after(LEGAL, ["d5f6", "g7f6"]): [(["c4f7"], None, 1), (["e5f7"], 300, None)],
    }
    t = find_tactic(b, FakeEngine(table))  # +10 − 8,4 = 1,6 peão ≥ 1,5: único
    assert t is not None and t.solution == ("d5f6", "g7f6", "c4f7")


def test_already_decided_position_is_not_a_tactic():
    table = {epd_after(FORK): [(["d5f6", "g8g7", "f6d7"], 1500, None), (["g2g3"], -470, None)]}
    from argus.chess.tactics import DECIDED_CP

    assert find_tactic(chess.Board(FORK), FakeEngine(table), prev_value_cp=DECIDED_CP) is None
    assert find_tactic(chess.Board(FORK), FakeEngine(table), prev_value_cp=100) is not None


def test_verification_discards_unstable_candidates_and_cuts_steps():
    from tests.unit.tactics_fakes import DeepFakeEngine

    shallow = _fork_table()
    # a análise funda vê outro lance tão bom quanto: o candidato é descartado
    tie = DeepFakeEngine(
        shallow, {epd_after(FORK): [(["d5f6", "g8g7"], 450, None), (["e1e8", "a8e8"], 420, None)]}
    )
    assert find_tactic(chess.Board(FORK), tie, verify_time_s=1.0) is None
    assert tie.deep_calls == 1
    # o 1º lance se mantém, o 2º deixa de ser único: a solução é cortada no 1º
    mid = epd_after(FORK, ["d5f6", "g8g7"])
    cut = DeepFakeEngine(shallow, {mid: [(["f6d7", "a8a5"], 460, None), (["f6e8", "a8e8"], 400, None)]})
    t = find_tactic(chess.Board(FORK), cut, verify_time_s=1.0)
    assert t is not None and t.solution == ("d5f6",)
    # nada muda na análise funda: a solução inteira fica; sem verify_time_s não há conferência
    same = DeepFakeEngine(shallow, {})
    t2 = find_tactic(chess.Board(FORK), same, verify_time_s=1.0)
    assert t2 is not None and t2.solution == ("d5f6", "g8g7", "f6d7")
    plain = DeepFakeEngine(shallow, {epd_after(FORK): [(["g2g3"], 900, None), (["d5f6"], 0, None)]})
    assert find_tactic(chess.Board(FORK), plain) is not None and plain.deep_calls == 0
