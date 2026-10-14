from __future__ import annotations

import os
import signal
import threading
import time

import chess
import pytest

from argus.chess.analysis import PROFILES, AnalysisProfile
from argus.chess.stockfish_client import AnalysisService, EngineOptions, StockfishClient, find_stockfish

pytestmark = pytest.mark.stockfish


@pytest.fixture(scope="module")
def sf():
    with StockfishClient(options=EngineOptions(threads=1, hash_mb=16)) as c:
        yield c


def test_multipv_legal_and_white_perspective(sf):
    b = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3")
    a = sf.analyse(b, "p1", AnalysisProfile("t", 0.15, 3))
    assert a.complete and a.best_move_uci is not None
    assert chess.Move.from_uci(a.best_move_uci) in b.legal_moves
    assert 1 <= len(a.lines) <= 3 and a.lines[0].san
    mate = chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
    m = sf.analyse(mate, "p2", AnalysisProfile("t", 0.2, 1))
    assert m.lines[0].mate == 1 and m.best_move_uci == "a1a8"
    black_mates = chess.Board("r5k1/5ppp/8/8/8/8/5PPP/6K1 b - - 0 1")
    bm = sf.analyse(black_mates, "p3", AnalysisProfile("t", 0.2, 1))
    assert bm.lines[0].mate is not None and bm.lines[0].mate < 0  # perspectiva das Brancas


def test_wdl_and_candidates_from_real_engine(sf):
    from argus.chess.candidates import build_candidates, style_options

    b = chess.Board("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4")
    a = sf.analyse(b, "w", AnalysisProfile("t", 0.2, 5))
    assert all(line.wdl is not None and sum(line.wdl) == 1000 for line in a.lines)
    cands = build_candidates(b, a)
    assert cands[0].san == "Qxf7#" and cands[0].wdl == (1.0, 0.0, 0.0)
    assert len({c.move_uci for c in cands}) == len(cands) >= 3
    assert all(chess.Move.from_uci(c.move_uci) in b.legal_moves for c in cands)
    assert style_options(cands)


def test_game_over_returns_without_move(sf):
    b = chess.Board("7k/5QQ1/8/8/8/8/8/6K1 b - - 0 1")
    a = sf.analyse(b, "x", PROFILES["instantaneo"])
    assert a.best_move_uci is None and a.complete


def test_cancel_is_fast(sf):
    threading.Timer(0.2, sf.cancel).start()
    t0 = time.perf_counter()
    a = sf.analyse(chess.Board(), "c", AnalysisProfile("long", 10.0, 3))
    assert time.perf_counter() - t0 < 1.0
    assert not a.complete


def test_restart_after_engine_crash():
    c = StockfishClient(options=EngineOptions(threads=1, hash_mb=16))
    c.start()
    pid = c._engine.transport.get_pid()  # type: ignore[union-attr]
    os.kill(pid, signal.SIGKILL)
    time.sleep(0.2)
    a = c.analyse(chess.Board(), "r", AnalysisProfile("t", 0.1, 1))
    assert a.best_move_uci is not None and c.restarts == 1
    c.close()


def test_service_discards_stale_positions():
    results = []
    with StockfishClient(options=EngineOptions(threads=1, hash_mb=16)) as c:
        svc = AnalysisService(c, results.append, AnalysisProfile("t", 3.0, 1))
        svc.start()
        svc.submit("old", chess.Board())
        time.sleep(0.3)
        b = chess.Board()
        b.push_san("e4")
        t_new = time.perf_counter()
        svc.submit("new", b)
        deadline = time.time() + 6
        while time.time() < deadline and not any(r.position_id == "new" and r.complete for r in results):
            time.sleep(0.05)
        svc.stop()
    assert any(r.position_id == "new" and r.complete for r in results)
    first_new = next(i for i, r in enumerate(results) if r.position_id == "new")
    assert all(r.position_id == "new" for r in results[first_new:])
    assert time.perf_counter() - t_new < 6


def test_engine_missing_is_diagnosed(monkeypatch):
    from argus.chess import stockfish_client as m

    monkeypatch.setattr(m, "_candidate_paths", lambda: [])
    assert find_stockfish("/nao/existe/stockfish") is None
    with pytest.raises(m.EngineUnavailableError):
        StockfishClient("/nao/existe/stockfish")
