"""Histórico local de sessões em SQLite (somente metadados, PGN e contadores; nenhuma imagem)."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from argus.storage.settings import app_data_dir

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    started_at REAL NOT NULL,
    ended_at REAL,
    mode TEXT NOT NULL,
    source TEXT NOT NULL,
    pgn TEXT,
    plies INTEGER DEFAULT 0,
    incidents TEXT DEFAULT '{}',
    metrics TEXT DEFAULT '{}'
);
"""


@dataclass(frozen=True)
class SessionRecord:
    id: str
    started_at: float
    ended_at: float | None
    mode: str
    source: str
    pgn: str
    plies: int
    incidents: dict[str, int]
    metrics: dict[str, float]


class SessionStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (app_data_dir() / "argus.sqlite3")
        self._lock = threading.Lock()
        with self._connect() as con:
            con.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def save(self, rec: SessionRecord) -> None:
        with self._lock, self._connect() as con:
            con.execute(
                "INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    rec.id,
                    rec.started_at,
                    rec.ended_at or time.time(),
                    rec.mode,
                    rec.source,
                    rec.pgn,
                    rec.plies,
                    json.dumps(rec.incidents),
                    json.dumps(rec.metrics),
                ),
            )

    def recent(self, limit: int = 20) -> list[SessionRecord]:
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT id, started_at, ended_at, mode, source, pgn, plies, incidents, metrics "
                "FROM sessions ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            SessionRecord(
                r[0], r[1], r[2], r[3], r[4], r[5] or "", r[6] or 0, json.loads(r[7]), json.loads(r[8])
            )
            for r in rows
        ]

    def delete(self, session_id: str) -> None:
        with self._lock, self._connect() as con:
            con.execute("DELETE FROM sessions WHERE id = ?", (session_id,))

    def clear(self) -> None:
        with self._lock, self._connect() as con:
            con.execute("DELETE FROM sessions")
