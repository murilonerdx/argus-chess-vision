"""Progresso local (SQLite): rating Elo do ARGUS, conquistas, exercícios dos seus erros e o
histórico dos SEUS lances (usado pela personalidade Rival).

O rating é local e relativo aos bots do próprio app — não é FIDE nem Lichess.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import chess

from argus.chess.coach import MoveQuality, MoveReview
from argus.domain.types import EngineAnalysis
from argus.storage.settings import app_data_dir

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ratings (name TEXT PRIMARY KEY, rating REAL NOT NULL, games INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rating_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, name TEXT NOT NULL, rating REAL NOT NULL);
CREATE TABLE IF NOT EXISTS achievements (key TEXT PRIMARY KEY, unlocked_at REAL NOT NULL, detail TEXT);
CREATE TABLE IF NOT EXISTS puzzles (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, fen TEXT NOT NULL UNIQUE,
    best_uci TEXT NOT NULL, accepted TEXT NOT NULL, played_san TEXT NOT NULL, loss_cp INTEGER NOT NULL,
    source TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, solved INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS human_moves (
    position_key TEXT NOT NULL, move_uci TEXT NOT NULL, count INTEGER NOT NULL, total_loss REAL NOT NULL,
    PRIMARY KEY (position_key, move_uci));
CREATE TABLE IF NOT EXISTS counters (key TEXT PRIMARY KEY, value REAL NOT NULL);
"""

YOU = "Você"
DEFAULT_RATING = 1200.0

ACHIEVEMENTS: dict[str, tuple[str, str]] = {
    "first_win": ("Primeira vitória", "Vença um bot no Laboratório."),
    "beat_strong": ("Derrubou um forte", "Vença um bot com força ≥ 75."),
    "beat_super": ("Matou o chefão", "Vença o Super inteligente."),
    "streak3": ("Em chamas", "3 vitórias seguidas contra bots."),
    "accuracy90": ("Cirúrgico", "Precisão ≥ 90% numa partida."),
    "comeback": ("Virada", "Vença uma partida em que esteve com −3 ou pior."),
    "puzzle5": ("Aprende com os erros", "Resolva 5 exercícios dos seus erros."),
    "guess10": ("Leitor de mentes", "Faça 10 pontos no Adivinhe o lance."),
    "plan_survived": ("Plano à prova de bot", "Um plano seu sobreviveu ao Desafio do plano."),
    "tournament": ("Organizador", "Conclua um torneio entre personalidades."),
    "rating1400": ("Subindo", "Chegue a 1400 de rating local."),
}


def expected_score(ra: float, rb: float) -> float:
    return 1.0 / (1.0 + 10 ** ((rb - ra) / 400.0))


def initial_bot_rating(strength_value: int) -> float:
    """Chute inicial para um bot novo (o rating se ajusta com as partidas)."""
    return 600.0 + 14.0 * max(0, min(100, strength_value))


def adapt_strength(value: int, bot_score: float, k: float = 12.0) -> int:
    """Nivelamento automático: o bot ganhou → fica um pouco mais fraco; perdeu → mais forte.

    ``bot_score``: 1 vitória do bot, 0,5 empate, 0 derrota. Converge para ~50% de pontuação.
    """
    return max(0, min(100, round(value + k * (0.5 - bot_score) * 2)))


@dataclass(frozen=True)
class Puzzle:
    id: int
    fen: str
    best_uci: str
    accepted: tuple[str, ...]
    played_san: str
    loss_cp: int
    source: str
    attempts: int
    solved: bool
    theme: str = ""  # ex.: "garfo", "mate em 2", "final de torre" (vírgulas separam vários)
    rating: float = 1500.0  # dificuldade (escala Elo do app)
    solution: tuple[str, ...] = ()  # solução completa em UCI (lances alternados); vazio = 1 lance


# Colunas acrescentadas depois da 1ª versão (migração simples, idempotente).
_PUZZLE_MIGRATIONS = (
    ("theme", "TEXT NOT NULL DEFAULT ''"),
    ("rating", "REAL NOT NULL DEFAULT 1500"),
    ("rd", "REAL NOT NULL DEFAULT 350"),
    ("solution", "TEXT NOT NULL DEFAULT '[]'"),
)


class ProgressStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (app_data_dir() / "argus.sqlite3")
        self._lock = threading.Lock()
        with self._connect() as con:
            con.executescript(_SCHEMA)
            cols = {r[1] for r in con.execute("PRAGMA table_info(puzzles)").fetchall()}
            for name, decl in _PUZZLE_MIGRATIONS:
                if name not in cols:
                    con.execute(f"ALTER TABLE puzzles ADD COLUMN {name} {decl}")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    # ------------------------------------------------------------- ratings
    def rating(self, name: str, default: float = DEFAULT_RATING) -> tuple[float, int]:
        with self._lock, self._connect() as con:
            row = con.execute("SELECT rating, games FROM ratings WHERE name = ?", (name,)).fetchone()
        return (float(row[0]), int(row[1])) if row else (default, 0)

    def record_result(
        self,
        a: str,
        b: str,
        score_a: float,
        default_a: float = DEFAULT_RATING,
        default_b: float = DEFAULT_RATING,
    ) -> tuple[float, float]:
        """Atualiza Elo (K=32 nas 20 primeiras partidas, depois 20). Devolve os novos ratings."""
        ra, ga = self.rating(a, default_a)
        rb, gb = self.rating(b, default_b)
        ea = expected_score(ra, rb)
        ka = 32.0 if ga < 20 else 20.0
        kb = 32.0 if gb < 20 else 20.0
        na = ra + ka * (score_a - ea)
        nb = rb + kb * ((1 - score_a) - (1 - ea))
        now = time.time()
        with self._lock, self._connect() as con:
            for name, r, g in ((a, na, ga), (b, nb, gb)):
                con.execute(
                    "INSERT INTO ratings (name, rating, games) VALUES (?,?,?) "
                    "ON CONFLICT(name) DO UPDATE SET rating = excluded.rating, games = excluded.games",
                    (name, r, g + 1),
                )
                con.execute("INSERT INTO rating_history (ts, name, rating) VALUES (?,?,?)", (now, name, r))
        return na, nb

    def leaderboard(self) -> list[tuple[str, float, int]]:
        with self._lock, self._connect() as con:
            rows = con.execute("SELECT name, rating, games FROM ratings ORDER BY rating DESC").fetchall()
        return [(r[0], float(r[1]), int(r[2])) for r in rows]

    def history(self, name: str) -> list[tuple[float, float]]:
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT ts, rating FROM rating_history WHERE name = ? ORDER BY id", (name,)
            ).fetchall()
        return [(float(r[0]), float(r[1])) for r in rows]

    # ----------------------------------------------------------- contadores
    def bump(self, key: str, delta: float = 1.0, reset: bool = False) -> float:
        with self._lock, self._connect() as con:
            if reset:
                con.execute(
                    "INSERT INTO counters (key, value) VALUES (?, 0) ON CONFLICT(key) DO UPDATE SET value = 0",
                    (key,),
                )
                return 0.0
            con.execute(
                "INSERT INTO counters (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = value + excluded.value",
                (key, delta),
            )
            return float(con.execute("SELECT value FROM counters WHERE key = ?", (key,)).fetchone()[0])

    def counter(self, key: str) -> float:
        with self._lock, self._connect() as con:
            row = con.execute("SELECT value FROM counters WHERE key = ?", (key,)).fetchone()
        return float(row[0]) if row else 0.0

    # ----------------------------------------------------------- conquistas
    def unlock(self, key: str, detail: str = "") -> bool:
        """True se a conquista foi desbloqueada agora (False se já existia)."""
        if key not in ACHIEVEMENTS:
            raise KeyError(key)
        with self._lock, self._connect() as con:
            cur = con.execute(
                "INSERT OR IGNORE INTO achievements (key, unlocked_at, detail) VALUES (?,?,?)",
                (key, time.time(), detail),
            )
            return cur.rowcount == 1

    def achievements(self) -> dict[str, float]:
        with self._lock, self._connect() as con:
            rows = con.execute("SELECT key, unlocked_at FROM achievements").fetchall()
        return {r[0]: float(r[1]) for r in rows}

    def record_human_game(
        self,
        board: chess.Board,
        human: chess.Color,
        bot_name: str,
        bot_default: float,
        reviews: dict[int, MoveReview],
        min_eval_seen: int | None = None,
    ) -> list[str]:
        """Partida sua contra um bot: Elo, sequência, conquistas. Devolve conquistas novas (títulos)."""
        outcome = board.outcome(claim_draw=True)
        if outcome is None:
            return []
        score = 0.5 if outcome.winner is None else (1.0 if outcome.winner == human else 0.0)
        new_you, _ = self.record_result(YOU, bot_name, score, DEFAULT_RATING, bot_default)
        unlocked: list[str] = []

        def give(key: str) -> None:
            if self.unlock(key):
                unlocked.append(ACHIEVEMENTS[key][0])

        if score == 1.0:
            give("first_win")
            strength = bot_default_to_value(bot_default)
            if strength >= 75:
                give("beat_strong")
            if strength >= 100:
                give("beat_super")
            if self.bump("win_streak") >= 3:
                give("streak3")
            if min_eval_seen is not None and min_eval_seen <= -300:
                give("comeback")
        else:
            self.bump("win_streak", reset=True)
        from argus.chess.summary import summarize

        acc = summarize(reviews).accuracy.get(human)
        if acc is not None and acc >= 90 and len([r for r in reviews.values() if r.color == human]) >= 10:
            give("accuracy90")
        if new_you >= 1400:
            give("rating1400")
        return unlocked

    # ------------------------------------------------- exercícios dos seus erros
    def add_puzzles_from_game(
        self,
        board: chess.Board,
        reviews: dict[int, MoveReview],
        analyses: dict[int, EngineAnalysis],
        my_color: chess.Color,
        source: str,
        accept_cp: int = 50,
    ) -> int:
        """Cria exercícios das posições onde VOCÊ errou (erro ou erro grave) e havia análise."""
        added = 0
        root = board.root()
        positions = [root.copy()]
        for mv in board.move_stack:
            root.push(mv)
            positions.append(root.copy())
        for ply, r in reviews.items():
            if r.color != my_color or r.quality not in (MoveQuality.MISTAKE, MoveQuality.BLUNDER):
                continue
            a = analyses.get(ply - 1)
            if a is None or not a.lines or a.best_move_uci is None or ply - 1 >= len(positions):
                continue
            pos = positions[ply - 1]
            best_line = a.lines[0]
            accepted = [a.best_move_uci]
            for line in a.lines[1:]:
                if not line.moves_uci or line.mate is not None or best_line.mate is not None:
                    continue
                if best_line.score_cp is None or line.score_cp is None:
                    continue
                diff = abs(best_line.score_cp - line.score_cp)
                if diff <= accept_cp:
                    accepted.append(line.moves_uci[0])
            with self._lock, self._connect() as con:
                cur = con.execute(
                    "INSERT OR IGNORE INTO puzzles (created, fen, best_uci, accepted, played_san, loss_cp, source) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        time.time(),
                        pos.fen(),
                        a.best_move_uci,
                        json.dumps(accepted),
                        r.san,
                        r.loss_cp or 0,
                        source,
                    ),
                )
                added += cur.rowcount
        return added

    def puzzles(
        self, only_unsolved: bool = False, theme: str | None = None, source: str | None = None
    ) -> list[Puzzle]:
        q = (
            "SELECT id, fen, best_uci, accepted, played_san, loss_cp, source, attempts, solved, theme, rating, "
            "solution FROM puzzles"
        )
        where: list[str] = []
        params: list[object] = []
        if only_unsolved:
            where.append("solved = 0")
        if theme:
            where.append("(',' || theme || ',') LIKE ?")
            params.append(f"%,{theme},%")
        if source:
            where.append("source = ?")
            params.append(source)
        if where:
            q += " WHERE " + " AND ".join(where)
        q += " ORDER BY solved, loss_cp DESC, id"
        with self._lock, self._connect() as con:
            rows = con.execute(q, params).fetchall()
        return [
            Puzzle(
                r[0],
                r[1],
                r[2],
                tuple(json.loads(r[3])),
                r[4],
                int(r[5]),
                r[6],
                int(r[7]),
                bool(r[8]),
                r[9] or "",
                float(r[10]),
                tuple(json.loads(r[11] or "[]")),
            )
            for r in rows
        ]

    def set_puzzle_rating(self, puzzle_id: int, rating: float, rd: float | None = None) -> None:
        with self._lock, self._connect() as con:
            if rd is None:
                con.execute("UPDATE puzzles SET rating = ? WHERE id = ?", (rating, puzzle_id))
            else:
                con.execute("UPDATE puzzles SET rating = ?, rd = ? WHERE id = ?", (rating, rd, puzzle_id))

    def attempt_puzzle(self, puzzle_id: int, move_uci: str) -> bool:
        with self._lock, self._connect() as con:
            row = con.execute("SELECT accepted FROM puzzles WHERE id = ?", (puzzle_id,)).fetchone()
            if row is None:
                return False
            ok = move_uci in json.loads(row[0])
            con.execute(
                "UPDATE puzzles SET attempts = attempts + 1, solved = MAX(solved, ?) WHERE id = ?",
                (1 if ok else 0, puzzle_id),
            )
        return ok

    def add_puzzle(
        self,
        fen: str,
        best_uci: str,
        accepted: list[str],
        played_san: str,
        loss_cp: int,
        source: str,
        theme: str = "",
        rating: float = 1500.0,
        solution: list[str] | None = None,
    ) -> bool:
        """Exercício novo (ignorado se a mesma posição já existir). ``solution``: lances alternados
        (solução do jogador, resposta, …); vazio = exercício de um lance (``accepted``)."""
        with self._lock, self._connect() as con:
            cur = con.execute(
                "INSERT OR IGNORE INTO puzzles (created, fen, best_uci, accepted, played_san, loss_cp, source, "
                "theme, rating, solution) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    time.time(),
                    fen,
                    best_uci,
                    json.dumps(accepted),
                    played_san,
                    loss_cp,
                    source,
                    theme,
                    rating,
                    json.dumps(solution or []),
                ),
            )
            return cur.rowcount == 1

    # --- táticas ---
    # Rating de táticas (Glicko-2, contas em chess/puzzle_rating.py), revisões espaçadas dos exercícios
    # errados, registro das tentativas e partidas salvas já colhidas pela fábrica de exercícios.
    # Tabelas próprias, criadas na primeira chamada deste bloco (o resto da classe não muda).
    _TACTICS_SCHEMA = """
CREATE TABLE IF NOT EXISTS tactics_players (
    name TEXT PRIMARY KEY, rating REAL NOT NULL, rd REAL NOT NULL, vol REAL NOT NULL, updated REAL NOT NULL,
    rated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS puzzle_reviews (puzzle_id INTEGER PRIMARY KEY, stage INTEGER NOT NULL, due REAL NOT NULL);
CREATE TABLE IF NOT EXISTS puzzle_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, puzzle_id INTEGER NOT NULL, solved INTEGER NOT NULL,
    score REAL NOT NULL, rated INTEGER NOT NULL, user_rating REAL, puzzle_rating REAL);
CREATE TABLE IF NOT EXISTS tactics_harvested (session_id TEXT PRIMARY KEY, ts REAL NOT NULL, found INTEGER NOT NULL);
"""
    _tactics_schema_ready = False

    def _tactics_connect(self) -> sqlite3.Connection:
        con = self._connect()
        if not self._tactics_schema_ready:
            con.executescript(self._TACTICS_SCHEMA)
            self._tactics_schema_ready = True
        return con

    def tactics_player(self, name: str) -> tuple[float, float, float, float, int] | None:
        """(rating, RD, volatilidade, última atualização, tentativas avaliadas) ou None."""
        with self._lock, self._tactics_connect() as con:
            row = con.execute(
                "SELECT rating, rd, vol, updated, rated FROM tactics_players WHERE name = ?", (name,)
            ).fetchone()
        return (float(row[0]), float(row[1]), float(row[2]), float(row[3]), int(row[4])) if row else None

    def puzzle_state(self, puzzle_id: int) -> tuple[float, float, int, bool] | None:
        """(rating, RD, tentativas, resolvido) do exercício ou None."""
        with self._lock, self._connect() as con:
            row = con.execute(
                "SELECT rating, rd, attempts, solved FROM puzzles WHERE id = ?", (puzzle_id,)
            ).fetchone()
        return (float(row[0]), float(row[1]), int(row[2]), bool(row[3])) if row else None

    def puzzle_reviews(self) -> dict[int, tuple[int, float]]:
        """exercício → (estágio, vencimento em epoch s) das revisões pendentes."""
        with self._lock, self._tactics_connect() as con:
            rows = con.execute("SELECT puzzle_id, stage, due FROM puzzle_reviews").fetchall()
        return {int(r[0]): (int(r[1]), float(r[2])) for r in rows}

    def save_puzzle_attempt(
        self,
        puzzle_id: int,
        solved: bool,
        score: float,
        now: float,
        *,
        player: tuple[str, float, float, float] | None = None,
        puzzle_rating: tuple[float, float] | None = None,
        set_review: bool = False,
        review: tuple[int, float] | None = None,
    ) -> None:
        """Grava uma tentativa numa transação: tentativas/resolvido e o registro; com ``player``
        (nome, rating, RD, vol) e ``puzzle_rating`` (rating, RD) os ratings novos — o seu também vai
        para a tabela de ratings e o histórico; com ``set_review`` agenda (``review``) ou tira da
        fila (``review=None``) a revisão do exercício."""
        with self._lock, self._tactics_connect() as con:
            con.execute(
                "UPDATE puzzles SET attempts = attempts + 1, solved = MAX(solved, ?) WHERE id = ?",
                (1 if solved else 0, puzzle_id),
            )
            if puzzle_rating is not None:
                con.execute("UPDATE puzzles SET rating = ?, rd = ? WHERE id = ?", (*puzzle_rating, puzzle_id))
            if player is not None:
                name, rating, rd, vol = player
                con.execute(
                    "INSERT INTO tactics_players (name, rating, rd, vol, updated, rated) VALUES (?,?,?,?,?,1) "
                    "ON CONFLICT(name) DO UPDATE SET rating = excluded.rating, rd = excluded.rd, "
                    "vol = excluded.vol, updated = excluded.updated, rated = rated + 1",
                    (name, rating, rd, vol, now),
                )
                games = int(
                    con.execute("SELECT rated FROM tactics_players WHERE name = ?", (name,)).fetchone()[0]
                )
                con.execute(
                    "INSERT INTO ratings (name, rating, games) VALUES (?,?,?) "
                    "ON CONFLICT(name) DO UPDATE SET rating = excluded.rating, games = excluded.games",
                    (name, rating, games),
                )
                con.execute(
                    "INSERT INTO rating_history (ts, name, rating) VALUES (?,?,?)", (now, name, rating)
                )
            if set_review:
                if review is None:
                    con.execute("DELETE FROM puzzle_reviews WHERE puzzle_id = ?", (puzzle_id,))
                else:
                    con.execute(
                        "INSERT OR REPLACE INTO puzzle_reviews (puzzle_id, stage, due) VALUES (?,?,?)",
                        (puzzle_id, review[0], review[1]),
                    )
            con.execute(
                "INSERT INTO puzzle_attempts (ts, puzzle_id, solved, score, rated, user_rating, puzzle_rating) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    now,
                    puzzle_id,
                    1 if solved else 0,
                    score,
                    1 if player is not None else 0,
                    player[1] if player is not None else None,
                    puzzle_rating[0] if puzzle_rating is not None else None,
                ),
            )

    def puzzle_attempt_log(self, limit: int = 50) -> list[tuple[float, int, bool, float, bool]]:
        """Últimas tentativas: (instante, exercício, resolvido, pontuação, valeu rating)."""
        with self._lock, self._tactics_connect() as con:
            rows = con.execute(
                "SELECT ts, puzzle_id, solved, score, rated FROM puzzle_attempts ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [(float(r[0]), int(r[1]), bool(r[2]), float(r[3]), bool(r[4])) for r in rows]

    def harvested_sessions(self) -> set[str]:
        """Partidas salvas (``SessionStore``) que a fábrica de exercícios já varreu."""
        with self._lock, self._tactics_connect() as con:
            rows = con.execute("SELECT session_id FROM tactics_harvested").fetchall()
        return {str(r[0]) for r in rows}

    def mark_session_harvested(self, session_id: str, found: int, now: float | None = None) -> None:
        with self._lock, self._tactics_connect() as con:
            con.execute(
                "INSERT OR REPLACE INTO tactics_harvested (session_id, ts, found) VALUES (?,?,?)",
                (session_id, time.time() if now is None else now, found),
            )

    # --------------------------------------------------- seus lances (Rival)
    def record_human_moves(
        self, board: chess.Board, human: chess.Color, reviews: dict[int, MoveReview]
    ) -> int:
        """Guarda os SEUS lances (posição → lance, perda) para o Rival aprender com você."""
        rows: list[tuple[str, str, float]] = []
        replay = board.root()
        for i, mv in enumerate(board.move_stack, start=1):
            if replay.turn == human:
                r = reviews.get(i)
                loss = float(r.loss_cp) if r is not None and r.loss_cp is not None else 0.0
                rows.append((replay.epd(), mv.uci(), min(loss, 1000.0)))
            replay.push(mv)
        with self._lock, self._connect() as con:
            con.executemany(
                "INSERT INTO human_moves (position_key, move_uci, count, total_loss) VALUES (?,?,1,?) "
                "ON CONFLICT(position_key, move_uci) DO UPDATE SET count = count + 1, "
                "total_loss = total_loss + excluded.total_loss",
                rows,
            )
        return len(rows)

    def human_replies(self, board: chess.Board) -> list[tuple[str, int, float]]:
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT move_uci, count, total_loss FROM human_moves WHERE position_key = ?", (board.epd(),)
            ).fetchall()
        return [(r[0], int(r[1]), float(r[2]) / max(1, int(r[1]))) for r in rows]


def bot_default_to_value(default_rating: float) -> int:
    return max(0, min(100, round((default_rating - 600.0) / 14.0)))
