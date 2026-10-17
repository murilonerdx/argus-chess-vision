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


def _after_e4() -> chess.Board:
    b = chess.Board()
    b.push_san("e4")
    return b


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


def test_observed_lines_follow_your_moves_and_real_replies(tmp_path) -> None:
    from argus.chess.observation import observed_lines

    store = ObservationStore(tmp_path / "o.sqlite3")
    games = [
        ["e4", "c5", "Nf3", "d6", "d4", "cxd4"],
        ["e4", "c5", "Nf3", "Nc6", "d4", "cxd4"],
        ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6"],
        ["d4", "d5", "c4", "e6", "Nc3", "Nf6"],  # você jogou 1.d4 uma vez: o mais jogado é 1.e4
    ]
    for i, sans in enumerate(games):
        b = chess.Board()
        for san in sans:
            b.push_san(san)
        store.add_game(b, chess.WHITE, YOU, "teste", opponent=f"Adv{i}")
        store.add_game(b, chess.BLACK, f"Adv{i}", "teste", opponent=YOU)
    lines = observed_lines(store.replies_of(YOU), store.replies_except(YOU), chess.WHITE)
    sans = []
    for ln in lines:
        b = chess.Board()
        sans.append(" ".join(b.san_and_push(chess.Move.from_uci(u)) for u in ln))
    assert all(s.startswith("e4") for s in sans)  # só o SEU lance mais jogado
    assert any(s.startswith("e4 c5 Nf3 d6 d4 cxd4") for s in sans)
    assert any(s.startswith("e4 c5 Nf3 Nc6 d4 cxd4") for s in sans)
    assert any(s.startswith("e4 e5 Nf3 Nc6 Bb5 a6") for s in sans)
    assert observed_lines(store.replies_of("Ninguém"), store.replies_except(YOU), chess.WHITE) == []


def test_repertoire_page_builds_from_observed_games(qgui, tmp_path) -> None:
    from argus.bootstrap import Services
    from argus.storage.repertoire_store import RepertoireStore
    from argus.ui.pages.repertoire_page import RepertoirePage, observed_model
    from argus.ui.session_manager import SessionManager

    obs = ObservationStore(tmp_path / "o.sqlite3")
    b = chess.Board()
    for san in ["e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6"]:
        b.push_san(san)
    obs.add_game(b, chess.BLACK, YOU, "teste", opponent="Alguém")
    obs.add_game(b, chess.WHITE, "Alguém", "teste", opponent=YOU)
    page = RepertoirePage(SessionManager(Services()), store=RepertoireStore(tmp_path / "r.sqlite3"))
    try:
        page.create_repertoire("Pretas observadas", chess.BLACK)
        lines, added = page.build_from_observed(obs)
        assert lines == 1 and added >= 4
        after = chess.Board()
        after.push_san("e4")
        assert page.rep is not None and page.rep.prepared_move(after) == "c7c5"
        assert "observadas de Pretas" in page.msg.text()
        model = observed_model("*", obs)
        assert model.reply_distribution(chess.Board()) == {"e2e4": 1.0}  # lance do adversário
        assert model.reply_distribution(after) == {}  # o SEU 1…c5 não conta como adversário
    finally:
        page.shutdown()


def _counts(games: list[list[str]], color: chess.Color) -> dict[str, dict[str, int]]:
    """EPD -> {lance: vezes} dos lances de ``color`` em ``games`` (UCI)."""
    out: dict[str, dict[str, int]] = {}
    for moves in games:
        b = chess.Board()
        for uci in moves:
            if b.turn == color:
                row = out.setdefault(b.epd(), {})
                row[uci] = row.get(uci, 0) + 1
            b.push_uci(uci)
    return out


def test_observed_lines_expand_frequent_replies_first() -> None:
    """M5: 81 partidas espalhadas em sub-variações depois de 1…c5 (1× cada) e 60 partidas iguais
    depois de 1…e5. Em profundidade-primeiro, as 40 linhas acabavam todas dentro de 1…c5 e a
    resposta frequente 1…e5 sumia; pela frequência ela é a primeira."""
    from argus.chess.observation import observed_lines

    games: list[list[str]] = []

    def tree(board: chess.Board, path: list[str], left: int) -> None:
        if left == 0:
            games.append(path)
            return
        moves = sorted(board.legal_moves, key=lambda m: m.uci())
        for mv in moves[:1] if board.turn == chess.WHITE else moves[:3]:
            board.push(mv)
            tree(board, [*path, mv.uci()], left - (board.turn == chess.WHITE))
            board.pop()

    start = chess.Board()
    start.push_uci("e2e4")
    start.push_uci("c7c5")
    tree(start, ["e2e4", "c7c5"], 4)
    assert len(games) == 81
    games += [["e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6"]] * 60
    mine, theirs = _counts(games, chess.WHITE), _counts(games, chess.BLACK)

    def replies(table: dict[str, dict[str, int]]):  # type: ignore[no-untyped-def]
        return lambda b: [(u, c, 0.0) for u, c in table.get(b.epd(), {}).items()]

    lines = observed_lines(replies(mine), replies(theirs), chess.WHITE)
    assert len(lines) == 40
    assert lines[0] == ["e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6"]  # a mais provável
    assert {ln[1] for ln in lines} == {"c7c5", "e7e5"}
    short = observed_lines(replies(mine), replies(theirs), chess.WHITE, max_lines=1)
    assert short == [lines[0]]


def test_real_opponents_are_only_the_ones_who_played_you(tmp_path) -> None:
    """L8: 'Adversários reais' e 'Montar com as suas partidas' só usam quem jogou CONTRA você —
    não um mestre importado por PGN nem as suas próprias partidas importadas com outro nome."""
    from argus.chess.observation import observed_lines
    from argus.ui.pages.repertoire_page import observed_model, observed_opponent_options

    store = ObservationStore(tmp_path / "o.sqlite3")
    mon = chess.Board()
    for san in ["e4", "c5", "Nf3", "d6", "d4", "cxd4"]:
        mon.push_san(san)
    store.add_game(mon, chess.WHITE, YOU, "Monitor", opponent="Alguém")
    store.add_game(mon, chess.BLACK, "Alguém", "Monitor", opponent=YOU)
    gm = chess.Board()
    for san in ["e4", "c6", "d4", "d5", "Nc3", "dxe4"]:
        gm.push_san(san)
    store.add_game(gm, chess.BLACK, "Carlsen", "PGN importado", opponent="Outro GM")
    pgn = '[White "astaro"]\n[Black "rival1"]\n\n1. d4 d5 2. c4 e6 3. Nc3 Nf6 *\n'
    assert store.import_pgn(pgn, "astaro") == (1, 0)  # o próprio usuário, pelo nome da conta
    assert store.opponents_of(YOU) == ["Alguém"]
    real = observed_model("*", store)
    assert set(real.reply_distribution(_after_e4())) == {"c7c5"}  # sem o 1…c6 de Carlsen
    assert real.reply_distribution(chess.Board()) == {}  # o 1.d4 de "astaro" não é de um adversário
    sans = [
        chess.Board().variation_san([chess.Move.from_uci(u) for u in ln])
        for ln in observed_lines(store.replies_of(YOU), store.replies_against(YOU), chess.WHITE)
    ]
    assert sans == ["1. e4 c5 2. Nf3 d6 3. d4 cxd4"]
    labels = [label for label, _key in observed_opponent_options(store)]
    assert labels[0] == "Adversários reais (só o observado)" and "Carlsen (só o observado)" in labels
    only_pgn = ObservationStore(tmp_path / "p.sqlite3")
    only_pgn.import_pgn(pgn, "astaro")
    assert [k for _l, k in observed_opponent_options(only_pgn)] == ["obs:astaro"]  # sem "Adversários reais"


def test_old_observation_database_gets_the_opponent_column(tmp_path) -> None:
    """L8: bancos de antes da coluna ``opponent`` são migrados pelos cabeçalhos do PGN."""
    import sqlite3

    from argus.storage.observation_store import game_pgn

    path = tmp_path / "old.sqlite3"
    b = chess.Board()
    for san in ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6"]:
        b.push_san(san)
    with sqlite3.connect(path) as con:
        con.executescript(
            "CREATE TABLE obs_moves (player TEXT NOT NULL, position_key TEXT NOT NULL, move_uci TEXT NOT NULL, "
            "count INTEGER NOT NULL, total_loss REAL NOT NULL, PRIMARY KEY (player, position_key, move_uci));"
            "CREATE TABLE obs_games (id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, "
            "player TEXT NOT NULL, color TEXT NOT NULL, source TEXT NOT NULL, pgn TEXT NOT NULL, "
            "moves_key TEXT NOT NULL, studied INTEGER NOT NULL DEFAULT 0, UNIQUE (player, color, moves_key));"
        )
        pgn = game_pgn(b, YOU, "Fulano", "Monitor")
        rows = [("Fulano", "b", pgn, "k1"), (YOU, "w", pgn, "k2")]
        con.executemany(
            "INSERT INTO obs_games (created, player, color, source, pgn, moves_key) VALUES (0, ?, ?, 'Monitor', ?, ?)",
            rows,
        )
        con.execute("INSERT INTO obs_moves VALUES ('Fulano', ?, 'e7e5', 1, 0)", (_after_e4().epd(),))
    store = ObservationStore(path)
    assert store.opponents_of(YOU) == ["Fulano"] and store.opponents_of("Fulano") == [YOU]
    assert [u for u, _c, _l in store.moves_against(YOU, _after_e4())] == ["e7e5"]
    ObservationStore(path)  # reabrir não refaz nada


def test_rival_moves_migrate_once_and_deleting_you_is_final(tmp_path) -> None:
    from argus.storage.progress import ProgressStore

    db = tmp_path / "a.sqlite3"
    progress = ProgressStore(db)
    ObservationStore(db)  # instalação nova: a página Aprendizado abre o store logo no início
    board = _game()
    progress.record_human_moves(board, chess.WHITE, {})  # 1ª partida: o Rival grava…
    store = ObservationStore(db)
    store.add_game(board, chess.WHITE, YOU, "Monitor")  # …e a observação grava a mesma partida
    assert store.moves(YOU, chess.Board()) == [("d2d4", 1, 0.0)]  # contada UMA vez
    store.delete_player(YOU)
    assert YOU not in {p.player for p in ObservationStore(db).players()}  # não volta pela migração


def test_old_rival_history_is_migrated_once(tmp_path) -> None:
    from argus.storage.progress import ProgressStore

    db = tmp_path / "b.sqlite3"
    ProgressStore(db).record_human_moves(_game(), chess.WHITE, {})  # histórico de antes da observação
    assert ObservationStore(db).moves(YOU, chess.Board()) == [("d2d4", 1, 0.0)]
    assert ObservationStore(db).moves(YOU, chess.Board()) == [("d2d4", 1, 0.0)]  # reabrir não duplica


def test_refit_after_delete_does_not_resurrect_the_profile(tmp_path) -> None:
    from argus.storage.observation_store import refit
    from tests.unit.test_observation_core import _synthetic

    store = ObservationStore(tmp_path / "c.sqlite3")
    gid = store.add_game(_game(), chess.WHITE, "Fulano", "teste")
    assert gid is not None
    store.save_decisions(gid, _synthetic(200, 50, {}, seed=1))
    decisions = store.decisions("Fulano")
    store.delete_player("Fulano")  # apagado enquanto um ajuste rodava em segundo plano
    from argus.chess.observation import fit_profile

    prof = fit_profile(decisions, "Fulano", 1)
    assert prof is not None and store.save_profile(prof) is False
    assert store.profile("Fulano") is None and refit(store, "Fulano") is None
