"""Persistência do repertório e dos cartões SM-2 no SQLite local (tabelas ``rep_*``)."""

from __future__ import annotations

import datetime as dt
import sqlite3

import chess
import pytest

from argus.chess.repertoire import Repertoire, key_of
from argus.chess.srs import DAY
from argus.storage.repertoire_store import RepertoireStore
from tests.unit.repertoire_fakes import board_after, ucis

START = chess.STARTING_FEN
T0 = dt.datetime(2026, 1, 5, 10, 0).timestamp()


def test_same_database_file_as_the_rest_of_the_app(tmp_path):
    from argus.storage.progress import ProgressStore
    from argus.storage.settings import app_data_dir

    assert RepertoireStore().path == app_data_dir() / "argus.sqlite3"
    path = tmp_path / "argus.sqlite3"
    ProgressStore(path)
    RepertoireStore(path)
    with sqlite3.connect(path) as con:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"rep_repertoires", "rep_nodes", "rep_roots", "rep_cards", "rep_reviews", "puzzles"} <= tables


def test_save_load_and_card_sync(tmp_path):
    store = RepertoireStore(tmp_path / "r.sqlite3", clock=lambda: T0)
    rep = store.create("Siciliana", chess.BLACK)
    assert rep.id is not None and rep.color == chess.BLACK
    with pytest.raises(ValueError):
        store.create("Siciliana", chess.BLACK)  # mesmo nome e cor
    store.create("Siciliana", chess.WHITE)  # outra cor: pode
    rep.add_line(START, ucis("e4 c5 Nf3 d6 d4 cxd4"))
    rep.add_line(START, ucis("d4 Nf6 c4 e6"))
    store.save(rep)
    loaded = store.load(rep.id)
    assert (loaded.name, loaded.color, loaded.roots) == ("Siciliana", chess.BLACK, rep.roots)
    assert {k: (n.my_move, n.replies) for k, n in loaded.nodes.items()} == {
        k: (n.my_move, n.replies) for k, n in rep.nodes.items()
    }
    cards = {c.key: c for c in store.cards(rep.id)}
    assert {k: c.move_uci for k, c in cards.items()} == dict(rep.cards())
    assert all(c.is_new and c.created == T0 and c.due == T0 for c in cards.values())
    infos = {i.label: i for i in store.repertoires()}
    assert infos["Pretas — Siciliana"].cards == 5 and infos["Pretas — Siciliana"].positions == len(rep)
    # revisão: SM-2 + histórico
    k = key_of(board_after("e4"))
    after = store.grade(rep.id, k, 5, now=T0 + 60)
    assert after is not None and after.reps == 1 and after.due == pytest.approx(T0 + 60 + DAY)
    assert store.card(rep.id, k) == after and store.grade(rep.id, "nada", 5) is None
    assert [(r.grade, r.reps_before) for r in store.reviews(rep.id)] == [(5, 0)]
    assert store.new_introduced_since(rep.id, T0) == 1
    # lance trocado: o cartão recomeça; posição removida: o cartão some
    rep.add_line(START, ucis("e4 e5"), replace=True)
    rep.remove_line(START, ucis("d4 Nf6 c4 e6"))
    store.save(rep, now=T0 + 120)
    cards = {c.key: c for c in store.cards(rep.id)}
    assert cards[k].move_uci == "e7e5" and cards[k].is_new and cards[k].created == T0 + 120
    assert key_of(board_after("d4 Nf6 c4")) not in cards and len(cards) == 2
    store.rename(rep.id, "Aberta")
    assert store.load(rep.id).name == "Aberta"
    store.delete(rep.id)
    assert [i.color for i in store.repertoires()] == [chess.WHITE]
    with pytest.raises(KeyError):
        store.load(rep.id)


def test_stats_learned_due_and_retention(tmp_path):
    store = RepertoireStore(tmp_path / "r.sqlite3", clock=lambda: T0)
    rep = Repertoire("Italiana", chess.WHITE)
    rep.add_line(START, ucis("e4 e5 Nf3 Nc6 Bc4 Bc5 c3"))
    store.save(rep)
    assert rep.id is not None
    keys = [k for k, _ in rep.cards()]
    assert len(keys) == 4
    st = store.stats(rep.id)
    assert (st.cards, st.new, st.learned, st.due_today, st.retention) == (4, 4, 0, 0, None)
    for k in keys[:3]:
        store.grade(rep.id, k, 5, T0)  # 1ª revisão: não conta para a retenção (nada aprendido antes)
    t1 = T0 + DAY
    store.grade(rep.id, keys[0], 5, t1)
    store.grade(rep.id, keys[1], 1, t1)  # esqueceu
    st = store.stats(rep.id, t1)
    assert (st.new, st.learned, st.due_today) == (1, 2, 1)  # só keys[2] vence hoje (keys[1]: amanhã)
    assert st.retention == pytest.approx(0.5) and st.reviews_30d == 2
    assert "retenção 50%" in st.text() and "2 aprendidos" in st.text()
    assert [c.key for c in store.due(rep.id, t1)] == [keys[3], keys[2]]  # o novo venceu antes
    assert store.ensure_default(chess.BLACK).name == "Meu repertório"
    assert store.ensure_default(chess.WHITE).id == rep.id


def test_practice_and_relearn_of_the_day(tmp_path):
    """M4: o reforço do dia sai do banco — a ÚLTIMA nota de hoje de cada cartão (revisão SM-2 ou
    treino sem agendamento) abaixo de 4, na ordem do primeiro tropeço."""
    store = RepertoireStore(tmp_path / "r.sqlite3", clock=lambda: T0)
    rep = Repertoire("Italiana", chess.WHITE)
    rep.add_line(START, ucis("e4 e5 Nf3 Nc6 Bc4"))
    store.save(rep)
    assert rep.id is not None
    a, b, c = (k for k, _ in rep.cards())
    store.grade(rep.id, a, 5, T0 - DAY)  # ontem: não conta
    store.grade(rep.id, b, 1, T0 - DAY)
    store.grade(rep.id, c, 3, T0 + 10)
    store.grade(rep.id, a, 1, T0 + 20)
    store.practice(rep.id, b, 1, T0 + 30)
    assert store.relearn_keys(rep.id, T0) == [c, a, b]
    store.practice(rep.id, c, 5, T0 + 40)  # reforço de primeira: sai
    store.practice(rep.id, a, 3, T0 + 50)  # com dica: continua
    assert store.relearn_keys(rep.id, T0) == [a, b]
    assert [r.grade for r in store.reviews(rep.id, T0)] == [3, 1]  # treinos não viram revisões
    assert store.stats(rep.id, T0 + 60).reviews_30d == 1  # só a revisão de ``a`` (aprendido); treinos não
    store.delete(rep.id)
    assert store.relearn_keys(rep.id, T0) == []
