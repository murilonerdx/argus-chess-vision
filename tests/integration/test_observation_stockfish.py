"""Aprendizado por observação com o Stockfish real: estudo de uma partida e espelho no torneio."""

from __future__ import annotations

import uuid

import chess
import pytest

from argus.chess.observation import OUTSIDE_RANK, MirrorPolicy, mirror_key, study_game
from argus.storage.observation_store import ObservationStore, refit
from tests.unit.test_observation_core import _synthetic

pytestmark = pytest.mark.stockfish


@pytest.fixture(scope="module")
def engine():
    from argus.chess.stockfish_client import EngineOptions, StockfishClient

    client = StockfishClient(None, EngineOptions(threads=1, hash_mb=16))
    yield client
    client.close()


def test_study_a_real_game_scores_the_blunder(engine) -> None:
    board = chess.Board()
    # 3…Nf6?? permite Qxf7#: o estudo precisa ver a perda (mate em 1)
    for san in ["e4", "e5", "Bc4", "Nc6", "Qh5", "Nf6", "Qxf7#"]:
        board.push_san(san)
    decisions = study_game(board, chess.BLACK, engine, time_s=0.05, multipv=8)
    assert [d.played for d in decisions] == ["e7e5", "b8c6", "g8f6"]
    blunder = decisions[-1]
    po = blunder.played_option
    assert po is not None and blunder.loss_of(po) >= 5000  # deixou mate em 1
    assert po.rank == OUTSIDE_RANK or blunder.loss_of(po) > 0
    best = min(blunder.options, key=lambda o: o.rank)
    assert best.uci in {"g7g6", "d8e7", "d8f6"}


def test_mirror_plays_a_tournament_game(engine) -> None:
    from argus.sandbox.tournament import BotSpec, run_tournament

    player = f"Torneio {uuid.uuid4().hex[:6]}"
    store = ObservationStore()
    board = chess.Board()
    for san in ["d4", "d5", "c4", "e6", "Nc3", "Nf6"]:
        board.push_san(san)
    gid = store.add_game(board, chess.WHITE, player, "teste")
    assert gid is not None
    store.save_decisions(gid, _synthetic(200, 60, {}, seed=2))
    prof = refit(store, player)
    assert prof is not None
    spec = BotSpec(mirror_key(player), 50)
    assert spec.name == f"Espelho: {player}" and spec.default_rating == prof.rating
    res = run_tournament(
        [spec, BotSpec("equilibrado", 20)], engine, games_per_pair=2, time_s=0.02, max_plies=30
    )
    assert len(res.games) == 2
    assert {s.name for s in res.standings} == {spec.name, "Equilibrado 20"}
    from argus.sandbox.tournament import _Policy

    pol = _Policy(spec, None, 3, engine)
    try:
        assert isinstance(pol.policy, MirrorPolicy)
    finally:
        pol.close()
    store.delete_player(player)
