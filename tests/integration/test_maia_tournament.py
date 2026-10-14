"""Maia (lc0) e partidas bot × bot. Pulam sem lc0/pesos ou sem Stockfish."""

from __future__ import annotations

import random
from collections import Counter

import chess
import pytest

from argus.chess.maia import MaiaPolicy, available_ratings, maia_level

needs_maia = pytest.mark.skipif(1500 not in available_ratings(), reason="Maia não instalado (lc0 + pesos)")


def test_maia_sampling_is_topp_and_temperature_aware():
    class _Fake:
        rating = 1500

        def policy(self, board):
            return {}

    pol = MaiaPolicy(_Fake(), temperature=0.0, top_p=0.95, seed=1)  # type: ignore[arg-type]
    probs = {"e2e4": 0.6, "d2d4": 0.3, "g2g4": 0.1}
    assert pol.sample(probs) == "e2e4"  # temperatura 0 = lance mais provável
    pol = MaiaPolicy(_Fake(), temperature=1.0, top_p=0.85, seed=2)  # type: ignore[arg-type]
    freq = Counter(pol.sample(probs) for _ in range(2000))
    assert freq["g2g4"] == 0  # cortado pelo top-p
    assert 0.6 < freq["e2e4"] / 2000 < 0.74  # ~0,6/0,9
    assert pol.sample({}) is None
    assert maia_level(1900).label == "Maia 1900 (humano)"


@needs_maia
def test_maia_policy_from_real_network():
    from argus.chess.maia import MaiaClient

    client = MaiaClient(1100)
    try:
        b = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3")
        probs = client.policy(b)
        assert abs(sum(probs.values()) - 1) < 1e-6
        assert all(chess.Move.from_uci(u) in b.legal_moves for u in probs)
        top = max(probs, key=probs.__getitem__)
        assert top in {"f1c4", "b1c3", "d2d4", "f1b5", "d2d3"}  # lances humanos típicos
        pol = MaiaPolicy(client, seed=3)
        moves = {pol.choose(b).move.uci() for _ in range(15)}  # type: ignore[union-attr]
        assert len(moves) >= 2  # varia como um humano
        assert client.policy(chess.Board("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1")) == {}  # sem lances legais
    finally:
        client.close()


@pytest.mark.stockfish
def test_bot_game_and_mini_tournament(tmp_path):
    from argus.chess.stockfish_client import EngineOptions, StockfishClient
    from argus.sandbox.tournament import BotSpec, run_tournament
    from argus.storage.progress import ProgressStore

    store = ProgressStore(tmp_path / "t.sqlite3")
    bots = [BotSpec("atacante", 30), BotSpec("muralha", 30)]
    seen: list[str] = []
    with StockfishClient(options=EngineOptions(threads=1, hash_mb=16)) as client:
        res = run_tournament(
            bots,
            client,
            2,
            0.02,
            max_plies=120,
            store=store,
            on_game=lambda d, n, w, b, r: seen.append(r),
            seed=5,
        )
    assert len(res.games) == 2 and len(seen) == 2
    assert {g[0] for g in res.games} == {"Atacante 30", "Muralha 30"}  # cores alternadas
    assert sum(s.points for s in res.standings) == pytest.approx(2.0)
    assert all(s.games == 2 for s in res.standings)
    random.seed(0)
