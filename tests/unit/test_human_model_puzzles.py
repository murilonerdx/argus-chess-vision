"""Base comum: modelos de jogador humano e exercícios com tema/rating/solução."""

from __future__ import annotations

import chess
import pytest

from argus.chess.human_model import BlendModel, BookModel, PersonalModel, normalize, top_p
from argus.storage.progress import ProgressStore


def test_normalize_and_top_p():
    b = chess.Board()
    assert normalize({"e2e4": 2, "d2d4": 2, "e7e5": 5}, b) == {"e2e4": 0.5, "d2d4": 0.5}
    assert normalize({}, b) == {}
    d = top_p({"a": 0.5, "b": 0.3, "c": 0.15, "d": 0.05}, p=0.8)
    assert set(d) == {"a", "b"} and sum(d.values()) == pytest.approx(1)


def test_book_personal_and_blend_models():
    from argus.chess.openings import default_book

    book = BookModel(default_book())
    d = book.reply_distribution(chess.Board())
    assert max(d, key=d.__getitem__) == "e2e4" and sum(d.values()) == pytest.approx(1)
    weird = chess.Board("8/8/8/8/8/2k5/8/K7 w - - 0 1")
    assert book.reply_distribution(weird) == {}
    personal = PersonalModel(lambda board: [("d2d4", 5, 30.0), ("e2e4", 1, 0.0)], min_count=2)
    pd = personal.reply_distribution(chess.Board())
    assert pd["d2d4"] > pd["e2e4"]
    blend = BlendModel([(personal, 1.0), (book, 1.0)])
    bd = blend.reply_distribution(chess.Board())
    assert sum(bd.values()) == pytest.approx(1) and bd["d2d4"] > d["d2d4"]
    empty = PersonalModel(lambda board: [], min_count=1)
    assert BlendModel([(empty, 1.0), (book, 0.3)]).reply_distribution(chess.Board()) == pytest.approx(d)


def test_puzzle_theme_rating_solution_and_migration(tmp_path):
    import sqlite3

    path = tmp_path / "p.sqlite3"
    # banco no formato antigo (sem as colunas novas) é migrado ao abrir
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE puzzles (id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, fen TEXT NOT NULL "
        "UNIQUE, best_uci TEXT NOT NULL, accepted TEXT NOT NULL, played_san TEXT NOT NULL, loss_cp INTEGER NOT "
        "NULL, source TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, solved INTEGER NOT NULL DEFAULT 0)"
    )
    con.execute("INSERT INTO puzzles (created, fen, best_uci, accepted, played_san, loss_cp, source) VALUES "
                "(0, 'x', 'e2e4', '[\"e2e4\"]', 'g4', 100, 'velho')")  # fmt: skip
    con.commit()
    con.close()
    store = ProgressStore(path)
    (old,) = store.puzzles()
    assert old.theme == "" and old.rating == 1500 and old.solution == ()
    assert store.add_puzzle(
        "fen2", "d1h5", ["d1h5"], "Nf3", 300, "tatica", "garfo,mate em 2", 1650, ["d1h5", "g7g6", "h5e5"]
    )
    pz = store.puzzles(theme="garfo")
    assert len(pz) == 1 and pz[0].solution == ("d1h5", "g7g6", "h5e5") and pz[0].rating == 1650
    assert store.puzzles(theme="mate em 2")[0].id == pz[0].id and store.puzzles(theme="cravada") == []
    assert [p.source for p in store.puzzles(source="velho")] == ["velho"]
    store.set_puzzle_rating(pz[0].id, 1700, 200)
    assert store.puzzles(theme="garfo")[0].rating == 1700
