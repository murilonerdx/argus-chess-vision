"""Táticas, finais e fábrica de exercícios com o Stockfish de verdade."""

from __future__ import annotations

import random
import time

import chess
import pytest

from argus.chess.endgames import CATALOG, classify, generate_endgame
from argus.chess.puzzle_factory import FACTORY_SOURCE, PuzzleFactory
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.chess.tactics import find_tactic, harvest_game
from argus.storage.progress import ProgressStore
from argus.storage.sqlite import SessionRecord, SessionStore

pytestmark = pytest.mark.stockfish

FORK = "r5k1/3q1p1p/6p1/3N4/8/8/5PPP/4R1K1 w - - 0 1"
LEGAL = "r2qkb1r/pp2nppp/3p4/2pNN1B1/2BnP3/3P4/PPP2PPP/R2bK2R w KQkq - 1 1"
SCHOLAR = "1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7# 1-0"


@pytest.fixture(scope="module")
def engine():
    client = StockfishClient(options=EngineOptions(threads=1, hash_mb=32))
    client.start()
    try:
        yield client
    finally:
        client.close()


def test_knight_fork_wins_the_queen(engine):
    t = find_tactic(chess.Board(FORK), engine, time_s=0.2)
    assert t is not None
    assert t.solution[0] == "d5f6" and len(t.solution) >= 3 and t.solution[2] == "f6d7"
    assert "garfo" in t.themes and "ganho de material" in t.themes
    assert t.value_cp >= 200 and t.gap_cp >= 150 and 600 <= t.rating <= 3100


def test_mate_in_two(engine):
    t = find_tactic(chess.Board(LEGAL), engine, time_s=0.2)
    assert t is not None
    assert t.solution == ("d5f6", "g7f6", "c4f7") and t.mate_in == 2
    assert t.themes[0] == "mate em 2" and "sacrifício" in t.themes


def test_quiet_opening_position_is_not_a_tactic(engine):
    b = chess.Board()
    for san in ("e4", "e5", "Nf3", "Nc6"):
        b.push_san(san)
    assert find_tactic(b, engine, time_s=0.15) is None


def test_harvest_scholars_mate(engine):
    import io

    import chess.pgn

    game = chess.pgn.read_game(io.StringIO(SCHOLAR))
    board = game.end().board()
    found = harvest_game(board, engine, time_s=0.15)
    mates = [t for t in found if t.themes and t.themes[0] == "mate em 1"]
    assert [(t.ply, t.solution, t.played_uci) for t in mates] == [(6, ("h5f7",), "h5f7")]


def test_catalog_classification_matches_goals(engine):
    for spec in CATALOG:
        strong = spec.user if spec.goal.kind == "vença" else not spec.user
        outcome, value = classify(spec.board, engine, strong, time_s=0.3)
        if spec.optional:
            assert value > 0, spec.key  # B + C: o Stockfish sem tabelas não vê o mate em pouco tempo
        else:
            assert outcome == ("vitória" if spec.goal.kind == "vença" else "empate"), (spec.key, value)


def test_random_endgames_classified_by_engine(engine):
    rng = random.Random(5)
    win = generate_endgame("KRvK", engine, "vitória", rng, time_s=0.1)
    assert win is not None and win.board.is_valid() and win.value_cp >= 400
    draw = generate_endgame("KPvK", engine, "empate", rng, time_s=0.1)
    assert draw is not None and draw.board.is_valid() and abs(draw.value_cp) <= 80
    assert draw.as_spec().user == draw.board.turn  # quem defende começa
    assert generate_endgame("KQvK", engine, "empate", rng, tries=3, time_s=0.05) is None


@pytest.mark.slow
def test_factory_bot_game_generates_exercises(tmp_path):
    store = ProgressStore(tmp_path / "f.sqlite3")
    factory = PuzzleFactory(store, lambda: None, seed=1, make_rater=None)
    client = StockfishClient(options=EngineOptions(threads=1, hash_mb=32))
    try:
        for _ in range(3):  # bots de força 35–60 costumam errar já na 1ª partida
            factory.play_and_harvest(client)
            if factory.stats.saved:
                break
    finally:
        client.close()
    assert factory.stats.games >= 1 and factory.stats.saved >= 1
    pz = store.puzzles(source=FACTORY_SOURCE)
    assert len(pz) == factory.stats.saved
    for p in pz:
        b = chess.Board(p.fen)
        line = list(p.solution) or [p.best_uci]
        assert len(line) % 2 == 1 and p.theme and 600 <= p.rating <= 3100
        for u in line:  # a solução é jogável
            mv = chess.Move.from_uci(u)
            assert mv in b.legal_moves
            b.push(mv)


@pytest.mark.slow
def test_factory_thread_harvests_saved_games_once_and_plays(tmp_path):
    path = tmp_path / "argus.sqlite3"
    store = ProgressStore(path)
    sessions = SessionStore(path)
    sessions.save(SessionRecord("s-scholar", time.time(), None, "observe", "teste", SCHOLAR, 7, {}, {}))
    finished: list[tuple[object, str]] = []
    factory = PuzzleFactory(
        store,
        lambda: StockfishClient(),
        tactic_time_s=0.12,
        max_plies=40,
        make_rater=None,
        seed=3,
        on_finished=lambda st, msg: finished.append((st, msg)),
    )
    assert factory.start(games=1, sessions=sessions) is None
    assert factory.start() == "A fábrica já está rodando."
    assert factory.join(240), "a fábrica não terminou"
    st, msg = finished[0]
    assert msg == "" and st.sessions == 1 and st.games == 1
    assert "s-scholar" in store.harvested_sessions()
    assert any(p.best_uci == "h5f7" for p in store.puzzles(source=FACTORY_SOURCE))
    # a mesma partida salva não é varrida de novo; parar interrompe uma fábrica sem fim
    again = PuzzleFactory(store, lambda: StockfishClient(), make_rater=None, seed=4)
    assert again.start(games=None, sessions=sessions) is None
    time.sleep(1.0)
    again.stop()
    assert again.join(30), "parar não parou"
    assert again.stats.sessions == 0
