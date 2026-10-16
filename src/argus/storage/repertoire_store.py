"""Repertórios e cartões de repetição espaçada no SQLite local (``argus.sqlite3``, tabelas ``rep_*``).

* ``rep_repertoires``: nome e cor de cada repertório;
* ``rep_roots`` / ``rep_nodes``: o grafo de posições (EPD), com o seu lance e as respostas;
* ``rep_cards``: um cartão SM-2 por posição sua com lance preparado (``argus.chess.srs``);
* ``rep_reviews``: histórico de notas (retenção, lances novos do dia);
* ``rep_practice``: treinos que NÃO mexem no agendamento (reforço do dia, treino adiantado, cartão
  já revisado hoje) — com ``rep_reviews`` do dia, dizem o que ainda precisa de reforço hoje.

``save`` sincroniza os cartões com o repertório: posição nova → cartão novo; lance preparado
trocado → cartão recomeça; posição removida → cartão apagado. O relógio é injetável.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import chess

from argus.chess.repertoire import Repertoire, RepNode
from argus.chess.srs import DAY, Card, day_end, day_start, new_card, sm2
from argus.chess.srs import due as due_cards
from argus.storage.settings import app_data_dir

_SCHEMA = """
CREATE TABLE IF NOT EXISTS rep_repertoires (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, color INTEGER NOT NULL, created REAL NOT NULL,
    UNIQUE (name, color));
CREATE TABLE IF NOT EXISTS rep_roots (
    rep_id INTEGER NOT NULL, idx INTEGER NOT NULL, epd TEXT NOT NULL, PRIMARY KEY (rep_id, epd));
CREATE TABLE IF NOT EXISTS rep_nodes (
    rep_id INTEGER NOT NULL, epd TEXT NOT NULL, fen TEXT NOT NULL, my_move TEXT,
    replies TEXT NOT NULL DEFAULT '[]', PRIMARY KEY (rep_id, epd));
CREATE TABLE IF NOT EXISTS rep_cards (
    rep_id INTEGER NOT NULL, epd TEXT NOT NULL, move_uci TEXT NOT NULL, ease REAL NOT NULL,
    interval REAL NOT NULL, due REAL NOT NULL, reps INTEGER NOT NULL, lapses INTEGER NOT NULL,
    last_review REAL, first_review REAL, created REAL NOT NULL, PRIMARY KEY (rep_id, epd));
CREATE TABLE IF NOT EXISTS rep_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT, rep_id INTEGER NOT NULL, epd TEXT NOT NULL, move_uci TEXT NOT NULL,
    ts REAL NOT NULL, grade INTEGER NOT NULL, reps_before INTEGER NOT NULL, interval REAL NOT NULL,
    ease REAL NOT NULL);
CREATE INDEX IF NOT EXISTS rep_reviews_by_rep ON rep_reviews (rep_id, ts);
CREATE TABLE IF NOT EXISTS rep_practice (
    id INTEGER PRIMARY KEY AUTOINCREMENT, rep_id INTEGER NOT NULL, epd TEXT NOT NULL, ts REAL NOT NULL,
    grade INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS rep_practice_by_rep ON rep_practice (rep_id, ts);
"""

_CARD_COLS = "epd, move_uci, ease, interval, due, reps, lapses, last_review, first_review, created"
DEFAULT_NAME = "Meu repertório"
RETENTION_DAYS = 30
RELEARN_BELOW = 4  # SM-2, passo 7: repetir hoje o que ficou abaixo de 4


@dataclass(frozen=True)
class RepertoireInfo:
    id: int
    name: str
    color: chess.Color
    positions: int
    cards: int

    @property
    def label(self) -> str:
        return f"{'Brancas' if self.color == chess.WHITE else 'Pretas'} — {self.name}"


@dataclass(frozen=True)
class Review:
    key: str
    move_uci: str
    ts: float
    grade: int
    reps_before: int
    interval: float
    ease: float


@dataclass(frozen=True)
class RepertoireStats:
    cards: int
    new: int  # nunca revisados
    learned: int  # acertados na última revisão (repetições ≥ 1)
    mature: int  # intervalo ≥ 21 dias
    due_today: int  # revisões que vencem até o fim do dia (sem contar os novos)
    leeches: int  # lapsos ≥ 4
    retention: float | None  # acertos / revisões de cartões já aprendidos (30 dias)
    reviews_30d: int

    def text(self) -> str:
        ret = "—" if self.retention is None else f"{self.retention:.0%}"
        return (
            f"{_plural(self.cards, 'cartão', 'cartões')} · {_plural(self.learned, 'aprendido', 'aprendidos')} "
            f"({_plural(self.mature, 'maduro', 'maduros')}) · "
            f"{_plural(self.due_today, 'revisão vencida', 'revisões vencidas')} hoje · "
            f"{_plural(self.new, 'novo', 'novos')} · "
            f"retenção {ret} ({_plural(self.reviews_30d, 'revisão', 'revisões')} em 30 dias)"
            + (f" · {_plural(self.leeches, 'sanguessuga', 'sanguessugas')}" if self.leeches else "")
        )


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _row_to_card(r: Sequence[Any]) -> Card:
    return Card(
        r[0],
        r[1],
        float(r[2]),
        float(r[3]),
        float(r[4]),
        int(r[5]),
        int(r[6]),
        None if r[7] is None else float(r[7]),
        None if r[8] is None else float(r[8]),
        float(r[9]),
    )


class RepertoireStore:
    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time) -> None:
        self.path = path or (app_data_dir() / "argus.sqlite3")
        self.clock = clock
        self._lock = threading.Lock()
        with self._connect() as con:
            con.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def _now(self, now: float | None) -> float:
        return self.clock() if now is None else now

    # ------------------------------------------------------------ repertórios
    def repertoires(self) -> list[RepertoireInfo]:
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT r.id, r.name, r.color, "
                "(SELECT COUNT(*) FROM rep_nodes n WHERE n.rep_id = r.id), "
                "(SELECT COUNT(*) FROM rep_cards c WHERE c.rep_id = r.id) "
                "FROM rep_repertoires r ORDER BY r.color DESC, r.name"
            ).fetchall()
        return [RepertoireInfo(int(r[0]), r[1], bool(r[2]), int(r[3]), int(r[4])) for r in rows]

    def create(self, name: str, color: chess.Color) -> Repertoire:
        """Repertório vazio novo (``ValueError`` se já existir um com o mesmo nome e cor)."""
        name = name.strip() or DEFAULT_NAME
        with self._lock, self._connect() as con:
            try:
                cur = con.execute(
                    "INSERT INTO rep_repertoires (name, color, created) VALUES (?,?,?)",
                    (name, int(color), self.clock()),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Já existe um repertório '{name}' dessa cor") from exc
            rep_id = int(cur.lastrowid or 0)
        return Repertoire(name, color, rep_id)

    def ensure_default(self, color: chess.Color) -> Repertoire:
        """O primeiro repertório da cor (cria "Meu repertório" se não houver nenhum)."""
        for info in self.repertoires():
            if info.color == color:
                return self.load(info.id)
        return self.create(DEFAULT_NAME, color)

    def rename(self, rep_id: int, name: str) -> None:
        with self._lock, self._connect() as con:
            con.execute("UPDATE rep_repertoires SET name = ? WHERE id = ?", (name.strip(), rep_id))

    def delete(self, rep_id: int) -> None:
        with self._lock, self._connect() as con:
            for table in ("rep_roots", "rep_nodes", "rep_cards", "rep_reviews", "rep_practice"):
                con.execute(f"DELETE FROM {table} WHERE rep_id = ?", (rep_id,))
            con.execute("DELETE FROM rep_repertoires WHERE id = ?", (rep_id,))

    def load(self, rep_id: int) -> Repertoire:
        with self._lock, self._connect() as con:
            head = con.execute("SELECT name, color FROM rep_repertoires WHERE id = ?", (rep_id,)).fetchone()
            if head is None:
                raise KeyError(rep_id)
            roots = con.execute(
                "SELECT epd FROM rep_roots WHERE rep_id = ? ORDER BY idx", (rep_id,)
            ).fetchall()
            nodes = con.execute(
                "SELECT epd, fen, my_move, replies FROM rep_nodes WHERE rep_id = ?", (rep_id,)
            ).fetchall()
        rep = Repertoire(head[0], bool(head[1]), rep_id)
        rep.roots = [r[0] for r in roots]
        rep.nodes = {r[0]: RepNode(r[1], r[2], list(json.loads(r[3]))) for r in nodes}
        return rep

    def save(self, rep: Repertoire, now: float | None = None) -> int:
        """Grava o repertório (cria se ``rep.id`` for None) e sincroniza os cartões."""
        if rep.id is None:
            rep.id = self.create(rep.name, rep.color).id
        assert rep.id is not None
        now = self._now(now)
        rid = rep.id
        with self._lock, self._connect() as con:
            con.execute("UPDATE rep_repertoires SET name = ? WHERE id = ?", (rep.name, rid))
            con.execute("DELETE FROM rep_roots WHERE rep_id = ?", (rid,))
            con.executemany(
                "INSERT OR IGNORE INTO rep_roots (rep_id, idx, epd) VALUES (?,?,?)",
                [(rid, i, k) for i, k in enumerate(rep.roots)],
            )
            con.execute("DELETE FROM rep_nodes WHERE rep_id = ?", (rid,))
            con.executemany(
                "INSERT INTO rep_nodes (rep_id, epd, fen, my_move, replies) VALUES (?,?,?,?,?)",
                [(rid, k, n.fen, n.my_move, json.dumps(n.replies)) for k, n in rep.nodes.items()],
            )
            existing = {
                r[0]: r[1]
                for r in con.execute("SELECT epd, move_uci FROM rep_cards WHERE rep_id = ?", (rid,))
            }
            wanted = dict(rep.cards())
            gone = [(rid, k) for k in existing if k not in wanted]
            con.executemany("DELETE FROM rep_cards WHERE rep_id = ? AND epd = ?", gone)
            fresh = [new_card(k, u, now) for k, u in wanted.items() if existing.get(k) != u]
            con.executemany(
                f"INSERT OR REPLACE INTO rep_cards (rep_id, {_CARD_COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        rid,
                        c.key,
                        c.move_uci,
                        c.ease,
                        c.interval,
                        c.due,
                        c.reps,
                        c.lapses,
                        c.last_review,
                        c.first_review,
                        c.created,
                    )
                    for c in fresh
                ],
            )
        return rid

    # ----------------------------------------------------------------- cartões
    def cards(self, rep_id: int) -> list[Card]:
        with self._lock, self._connect() as con:
            rows = con.execute(f"SELECT {_CARD_COLS} FROM rep_cards WHERE rep_id = ?", (rep_id,)).fetchall()
        return [_row_to_card(r) for r in rows]

    def due(self, rep_id: int, now: float | None = None) -> list[Card]:
        """Cartões vencidos até o fim do dia (o mais atrasado primeiro; inclui os novos)."""
        return due_cards(self.cards(rep_id), self._now(now))

    def card(self, rep_id: int, key: str) -> Card | None:
        with self._lock, self._connect() as con:
            r = con.execute(
                f"SELECT {_CARD_COLS} FROM rep_cards WHERE rep_id = ? AND epd = ?", (rep_id, key)
            ).fetchone()
        return _row_to_card(r) if r else None

    def grade(self, rep_id: int, key: str, quality: int, now: float | None = None) -> Card | None:
        """Registra uma revisão SM-2 (nota 0–5). None se o cartão não existir."""
        now = self._now(now)
        with self._lock, self._connect() as con:
            r = con.execute(
                f"SELECT {_CARD_COLS} FROM rep_cards WHERE rep_id = ? AND epd = ?", (rep_id, key)
            ).fetchone()
            if r is None:
                return None
            before = _row_to_card(r)
            after = sm2(before, quality, now)
            con.execute(
                "UPDATE rep_cards SET ease = ?, interval = ?, due = ?, reps = ?, lapses = ?, last_review = ?, "
                "first_review = ? WHERE rep_id = ? AND epd = ?",
                (
                    after.ease,
                    after.interval,
                    after.due,
                    after.reps,
                    after.lapses,
                    after.last_review,
                    after.first_review,
                    rep_id,
                    key,
                ),
            )
            con.execute(
                "INSERT INTO rep_reviews (rep_id, epd, move_uci, ts, grade, reps_before, interval, ease) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (rep_id, key, before.move_uci, now, int(quality), before.reps, after.interval, after.ease),
            )
        return after

    def reviews(self, rep_id: int, since: float = 0.0) -> list[Review]:
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT epd, move_uci, ts, grade, reps_before, interval, ease FROM rep_reviews "
                "WHERE rep_id = ? AND ts >= ? ORDER BY id",
                (rep_id, since),
            ).fetchall()
        return [Review(r[0], r[1], float(r[2]), int(r[3]), int(r[4]), float(r[5]), float(r[6])) for r in rows]

    def practice(self, rep_id: int, key: str, quality: int, now: float | None = None) -> None:
        """Registra um treino que não mexe no agendamento SM-2 (reforço, adiantado, já revisado hoje)."""
        with self._lock, self._connect() as con:
            con.execute(
                "INSERT INTO rep_practice (rep_id, epd, ts, grade) VALUES (?,?,?,?)",
                (rep_id, key, self._now(now), int(quality)),
            )

    def relearn_keys(self, rep_id: int, since: float) -> list[str]:
        """Cartões cuja ÚLTIMA nota desde ``since`` (revisão SM-2 ou treino sem agendamento) ficou
        abaixo de 4: o reforço do dia, na ordem do primeiro tropeço."""
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT epd, ts, grade, 0 AS src, id FROM rep_reviews WHERE rep_id = ? AND ts >= ? "
                "UNION ALL SELECT epd, ts, grade, 1 AS src, id FROM rep_practice WHERE rep_id = ? AND ts >= ? "
                "ORDER BY ts, src, id",
                (rep_id, since, rep_id, since),
            ).fetchall()
        last: dict[str, int] = {}
        first_slip: dict[str, int] = {}
        for i, (key, _ts, grade, _src, _id) in enumerate(rows):
            last[key] = int(grade)
            if int(grade) < RELEARN_BELOW:
                first_slip.setdefault(key, i)
        return sorted((k for k, g in last.items() if g < RELEARN_BELOW), key=lambda k: first_slip[k])

    def new_introduced_since(self, rep_id: int, since: float) -> int:
        """Quantos cartões tiveram a 1ª revisão a partir de ``since`` (limite de novos por dia)."""
        with self._lock, self._connect() as con:
            row = con.execute(
                "SELECT COUNT(*) FROM rep_cards WHERE rep_id = ? AND first_review >= ?", (rep_id, since)
            ).fetchone()
        return int(row[0])

    def stats(self, rep_id: int, now: float | None = None) -> RepertoireStats:
        now = self._now(now)
        cards = self.cards(rep_id)
        recent = [r for r in self.reviews(rep_id, now - RETENTION_DAYS * DAY) if r.reps_before >= 1]
        ok = sum(r.grade >= 3 for r in recent)
        end = day_end(now)
        return RepertoireStats(
            cards=len(cards),
            new=sum(c.is_new for c in cards),
            learned=sum(c.reps >= 1 for c in cards),
            mature=sum(c.mature for c in cards),
            due_today=sum(not c.is_new and c.due < end for c in cards),
            leeches=sum(c.leech for c in cards),
            retention=ok / len(recent) if recent else None,
            reviews_30d=len(recent),
        )

    def today_start(self, now: float | None = None) -> float:
        return day_start(self._now(now))
