"""Aprendizado por observação ligado ao app: Monitor grava os dois lados, bots sem repositórios."""

from __future__ import annotations

import uuid

import chess

from argus.chess.observation import YOU, MirrorPolicy, ObservedBook, ObservedModel
from argus.storage.observation_store import ObservationStore


def _game() -> chess.Board:
    board = chess.Board()
    for san in ["d4", "d5", "c4", "e6", "Nc3", "Nf6", "Bg5", "Be7", "e3", "O-O"]:
        board.push_san(san)
    return board


def test_monitor_end_records_you_and_the_named_opponent(qgui) -> None:
    from argus.bootstrap import Services
    from argus.ui.session_manager import SessionManager

    services = Services()
    opponent = f"Rival {uuid.uuid4().hex[:6]}"
    services.settings.extra.update(
        {"observe_learn": True, "observe_auto_study": False, "observe_opponent": opponent}
    )
    sessions = SessionManager(services)
    msgs: list[str] = []
    sessions.bridge.message.connect(lambda _lvl, text: msgs.append(text))
    board = _game()
    sessions._observe_players(board, chess.BLACK, {})
    store = ObservationStore()
    names = {p.player: p for p in store.players()}
    assert names[opponent].games == 1 and names[opponent].pending == 1
    assert store.pending(opponent)[0].color == chess.WHITE
    assert ("d2d4", 1, 0.0) in store.moves(opponent, chess.Board())
    after = chess.Board()
    after.push_san("d4")
    assert any(u == "d7d5" for u, _c, _l in store.moves(YOU, after))
    assert msgs and opponent in msgs[0]
    # desligado: não grava nada
    services.settings.extra["observe_learn"] = False
    other = _game()
    other.push_san("Nf3")
    sessions._observe_players(other, chess.BLACK, {})
    assert ObservationStore().players() == store.players()
    store.delete_player(opponent)


def test_observed_only_bots_use_no_repository_data(tmp_path) -> None:
    from argus.sandbox.bots import bot_openings, make_policy

    store = ObservationStore(tmp_path / "o.sqlite3")
    store.add_game(_game(), chess.BLACK, YOU, "teste")
    book = bot_openings(True, store)
    assert isinstance(book, ObservedBook)
    after = chess.Board()
    after.push_san("d4")
    assert [k.move_uci for k in book.known_moves(after)] == ["d7d5"]
    assert book.known_moves(after)[0].named is None
    trap = make_policy("custom", 50, "armadilheiro", observed_only=True, observation=store, seed=1)
    try:
        assert isinstance(trap.human_model, ObservedModel)
        assert trap.human_model.reply_distribution(after)["d7d5"] > 0.5
    finally:
        trap.close()
    normal = make_policy("custom", 50, "atacante", openings=book, observation=store, seed=1)
    assert normal.openings is book and not isinstance(normal, MirrorPolicy)
    try:
        make_policy("custom", 50, "espelho:Ninguém", observation=store)
    except ValueError as exc:
        assert "Aprendizado" in str(exc)
    else:
        raise AssertionError("espelho sem perfil deveria falhar com uma mensagem clara")
