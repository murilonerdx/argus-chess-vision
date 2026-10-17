"""Partidas observadas por jogador (você e cada adversário), decisões estudadas e perfis ajustados.

Fica no mesmo ``argus.sqlite3`` do progresso, em tabelas próprias (``obs_*``). Na primeira vez,
os SEUS lances já registrados para o Rival (``human_moves``) entram como lances observados de "Você".
Cada partida guarda também o ADVERSÁRIO de quem foi observado (``obs_games.opponent``; em bancos
antigos, preenchido a partir dos cabeçalhos White/Black do PGN), para separar quem jogou contra
você (Monitor) de jogadores importados por PGN.
"""

from __future__ import annotations

import io
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.pgn

from argus.chess.coach import MoveReview
from argus.chess.observation import YOU, Analyzer, Decision, ObservedProfile
from argus.storage.settings import app_data_dir

_SCHEMA = """
CREATE TABLE IF NOT EXISTS obs_moves (
    player TEXT NOT NULL, position_key TEXT NOT NULL, move_uci TEXT NOT NULL, count INTEGER NOT NULL,
    total_loss REAL NOT NULL, PRIMARY KEY (player, position_key, move_uci));
CREATE TABLE IF NOT EXISTS obs_games (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL, player TEXT NOT NULL, color TEXT NOT NULL,
    source TEXT NOT NULL, pgn TEXT NOT NULL, moves_key TEXT NOT NULL, studied INTEGER NOT NULL DEFAULT 0,
    opponent TEXT, UNIQUE (player, color, moves_key));
CREATE TABLE IF NOT EXISTS obs_decisions (
    game_id INTEGER NOT NULL, ply INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY (game_id, ply));
CREATE TABLE IF NOT EXISTS obs_profiles (player TEXT PRIMARY KEY, updated REAL NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS obs_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS obs_moves_pos ON obs_moves (position_key);
"""
_MIGRATED = "human_moves_migrated"

MIN_PLIES = 6  # partidas mais curtas não ensinam nada


@dataclass(frozen=True)
class PlayerSummary:
    player: str
    games: int
    studied: int
    decisions: int
    positions: int  # posições diferentes do repertório observado
    profile: ObservedProfile | None

    @property
    def pending(self) -> int:
        return self.games - self.studied


@dataclass(frozen=True)
class PendingGame:
    game_id: int
    player: str
    color: chess.Color
    board: chess.Board  # com os lances


def _color_text(color: chess.Color) -> str:
    return "w" if color == chess.WHITE else "b"


def game_pgn(board: chess.Board, white: str = "?", black: str = "?", source: str = "") -> str:
    game = chess.pgn.Game.from_board(board)
    game.headers["White"] = white
    game.headers["Black"] = black
    game.headers["Event"] = f"ARGUS — {source}" if source else "ARGUS"
    return str(game)


def board_from_pgn(text: str) -> chess.Board | None:
    game = chess.pgn.read_game(io.StringIO(text))
    if game is None:
        return None
    board = game.board()
    for mv in game.mainline_moves():
        board.push(mv)
    return board


class ObservationStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (app_data_dir() / "argus.sqlite3")
        self._lock = threading.Lock()
        with self._connect() as con:
            con.executescript(_SCHEMA)
            self._migrate_human_moves(con)
            self._migrate_opponent(con)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self.path, timeout=10)

    @staticmethod
    def _migrate_human_moves(con: sqlite3.Connection) -> None:
        """Uma vez só (marca em ``obs_meta``): os lances antigos do Rival viram lances de "Você".

        Depois disso cada partida entra por ``add_game``; repetir a cópia contaria a mesma partida duas
        vezes e desfaria ``delete_player("Você")``."""
        if con.execute("SELECT 1 FROM obs_meta WHERE key = ?", (_MIGRATED,)).fetchone():
            return
        has_old = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='human_moves'"
        ).fetchone()
        if has_old and not con.execute("SELECT 1 FROM obs_moves WHERE player = ? LIMIT 1", (YOU,)).fetchone():
            con.execute(
                "INSERT OR IGNORE INTO obs_moves (player, position_key, move_uci, count, total_loss) "
                "SELECT ?, position_key, move_uci, count, total_loss FROM human_moves",
                (YOU,),
            )
        con.execute("INSERT OR REPLACE INTO obs_meta (key, value) VALUES (?, '1')", (_MIGRATED,))

    @staticmethod
    def _migrate_opponent(con: sqlite3.Connection) -> None:
        """Bancos de antes da coluna ``opponent``: cria e preenche pelos cabeçalhos do PGN."""
        cols = {r[1] for r in con.execute("PRAGMA table_info(obs_games)")}
        if "opponent" not in cols:
            con.execute("ALTER TABLE obs_games ADD COLUMN opponent TEXT")
        rows = con.execute("SELECT id, color, pgn FROM obs_games WHERE opponent IS NULL").fetchall()
        updates = []
        for gid, color, pgn in rows:
            headers = chess.pgn.read_headers(io.StringIO(pgn))
            side = "Black" if color == "w" else "White"
            name = headers.get(side, "?") if headers is not None else "?"
            updates.append(((name or "?").strip() or "?", gid))
        con.executemany("UPDATE obs_games SET opponent = ? WHERE id = ?", updates)

    # ------------------------------------------------------------------ gravação
    def add_game(
        self,
        board: chess.Board,
        color: chess.Color,
        player: str,
        source: str,
        reviews: dict[int, MoveReview] | None = None,
        opponent: str = "?",
    ) -> int | None:
        """Guarda a partida para estudo e os lances de ``player`` (posição → lance) na hora.

        Devolve o id da partida, ou None se for curta demais ou já estiver guardada.
        """
        player = player.strip() or "?"
        opponent = opponent.strip() or "?"
        if len(board.move_stack) < MIN_PLIES:
            return None
        root = board.root()
        moves_key = root.fen() + " " + " ".join(m.uci() for m in board.move_stack)
        white, black = (player, opponent) if color == chess.WHITE else (opponent, player)
        rows: list[tuple[str, str, str, float]] = []
        replay = root.copy()
        for i, mv in enumerate(board.move_stack, start=1):
            if replay.turn == color:
                r = (reviews or {}).get(i)
                loss = float(r.loss_cp) if r is not None and r.loss_cp is not None else 0.0
                rows.append((player, replay.epd(), mv.uci(), min(loss, 1000.0)))
            replay.push(mv)
        with self._lock, self._connect() as con:
            cur = con.execute(
                "INSERT OR IGNORE INTO obs_games (created, player, color, source, pgn, moves_key, opponent) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    time.time(),
                    player,
                    _color_text(color),
                    source,
                    game_pgn(board, white, black, source),
                    moves_key,
                    opponent,
                ),
            )
            if cur.rowcount != 1:
                return None
            con.executemany(
                "INSERT INTO obs_moves (player, position_key, move_uci, count, total_loss) VALUES (?,?,?,1,?) "
                "ON CONFLICT(player, position_key, move_uci) DO UPDATE SET count = count + 1, "
                "total_loss = total_loss + excluded.total_loss",
                rows,
            )
            return int(cur.lastrowid or 0)

    def import_pgn(self, text: str, player: str, source: str = "PGN importado") -> tuple[int, int]:
        """Partidas de um PGN em que ``player`` aparece (White/Black). Devolve (novas, ignoradas)."""
        added = skipped = 0
        stream = io.StringIO(text)
        while (game := chess.pgn.read_game(stream)) is not None:
            names = {chess.WHITE: game.headers.get("White", ""), chess.BLACK: game.headers.get("Black", "")}
            board = game.board()
            for mv in game.mainline_moves():
                board.push(mv)
            hit = False
            for color, name in names.items():
                if name.strip().lower() == player.strip().lower():
                    hit = True
                    other = names[not color]
                    if self.add_game(board, color, player, source, opponent=other) is None:
                        skipped += 1
                    else:
                        added += 1
            if not hit:
                skipped += 1
        return added, skipped

    def save_decisions(self, game_id: int, decisions: list[Decision]) -> None:
        with self._lock, self._connect() as con:
            con.executemany(
                "INSERT OR REPLACE INTO obs_decisions (game_id, ply, data) VALUES (?,?,?)",
                [(game_id, d.ply, d.to_json()) for d in decisions],
            )
            con.execute("UPDATE obs_games SET studied = 1 WHERE id = ?", (game_id,))

    def save_profile(self, profile: ObservedProfile) -> bool:
        """Guarda o perfil se o jogador ainda tem partidas estudadas (um ajuste em segundo plano não
        ressuscita um jogador apagado no meio dele). Devolve se gravou."""
        with self._lock, self._connect() as con:
            cur = con.execute(
                "INSERT OR REPLACE INTO obs_profiles (player, updated, data) SELECT ?,?,? "
                "WHERE EXISTS (SELECT 1 FROM obs_games WHERE player = ? AND studied = 1)",
                (profile.player, time.time(), profile.to_json(), profile.player),
            )
            return cur.rowcount > 0

    def delete_player(self, player: str) -> None:
        with self._lock, self._connect() as con:
            ids = [r[0] for r in con.execute("SELECT id FROM obs_games WHERE player = ?", (player,))]
            con.executemany("DELETE FROM obs_decisions WHERE game_id = ?", [(i,) for i in ids])
            con.execute("DELETE FROM obs_games WHERE player = ?", (player,))
            con.execute("DELETE FROM obs_moves WHERE player = ?", (player,))
            con.execute("DELETE FROM obs_profiles WHERE player = ?", (player,))
            if player == YOU:  # os lances antigos do Rival não voltam por migração
                con.execute("INSERT OR REPLACE INTO obs_meta (key, value) VALUES (?, '1')", (_MIGRATED,))

    # ------------------------------------------------------------------ leitura
    def players(self) -> list[PlayerSummary]:
        with self._lock, self._connect() as con:
            games = {
                r[0]: (int(r[1]), int(r[2] or 0))
                for r in con.execute("SELECT player, COUNT(*), SUM(studied) FROM obs_games GROUP BY player")
            }
            decisions = dict(
                con.execute(
                    "SELECT g.player, COUNT(*) FROM obs_decisions d JOIN obs_games g ON g.id = d.game_id "
                    "GROUP BY g.player"
                ).fetchall()
            )
            positions = dict(
                con.execute(
                    "SELECT player, COUNT(DISTINCT position_key) FROM obs_moves GROUP BY player"
                ).fetchall()
            )
            profiles = {r[0]: r[1] for r in con.execute("SELECT player, data FROM obs_profiles")}
        names = sorted(set(games) | set(positions) | set(profiles), key=lambda n: (n != YOU, n.lower()))
        out = []
        for n in names:
            g, s = games.get(n, (0, 0))
            prof = ObservedProfile.from_json(profiles[n]) if n in profiles else None
            out.append(PlayerSummary(n, g, s, int(decisions.get(n, 0)), int(positions.get(n, 0)), prof))
        return out

    def pending(self, player: str | None = None) -> list[PendingGame]:
        sql = "SELECT id, player, color, pgn FROM obs_games WHERE studied = 0"
        args: tuple[str, ...] = ()
        if player is not None:
            sql += " AND player = ?"
            args = (player,)
        with self._lock, self._connect() as con:
            rows = con.execute(sql + " ORDER BY id", args).fetchall()
        out = []
        for gid, name, color, pgn in rows:
            board = board_from_pgn(pgn)
            if board is not None:
                out.append(PendingGame(int(gid), name, chess.WHITE if color == "w" else chess.BLACK, board))
        return out

    def decisions(self, player: str) -> list[Decision]:
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT d.data FROM obs_decisions d JOIN obs_games g ON g.id = d.game_id WHERE g.player = ? "
                "ORDER BY d.game_id, d.ply",
                (player,),
            ).fetchall()
        return [Decision.from_json(r[0]) for r in rows]

    def studied_games(self, player: str) -> int:
        with self._lock, self._connect() as con:
            row = con.execute(
                "SELECT COUNT(*) FROM obs_games WHERE player = ? AND studied = 1", (player,)
            ).fetchone()
        return int(row[0])

    def profile(self, player: str) -> ObservedProfile | None:
        with self._lock, self._connect() as con:
            row = con.execute("SELECT data FROM obs_profiles WHERE player = ?", (player,)).fetchone()
        return ObservedProfile.from_json(row[0]) if row else None

    def moves(self, player: str | None, board: chess.Board) -> list[tuple[str, int, float]]:
        """Lances observados na posição: (uci, vezes, perda média). ``player=None`` soma todos."""
        with self._lock, self._connect() as con:
            if player is None:
                rows = con.execute(
                    "SELECT move_uci, SUM(count), SUM(total_loss) FROM obs_moves WHERE position_key = ? "
                    "GROUP BY move_uci",
                    (board.epd(),),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT move_uci, count, total_loss FROM obs_moves WHERE player = ? AND position_key = ?",
                    (player, board.epd()),
                ).fetchall()
        return [(r[0], int(r[1]), float(r[2]) / max(1, int(r[1]))) for r in rows]

    def moves_except(self, player: str, board: chess.Board) -> list[tuple[str, int, float]]:
        """Lances de TODOS os outros jogadores observados nesta posição (ex.: seus adversários)."""
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT move_uci, SUM(count), SUM(total_loss) FROM obs_moves WHERE position_key = ? AND player <> ? "
                "GROUP BY move_uci",
                (board.epd(), player),
            ).fetchall()
        return [(r[0], int(r[1]), float(r[2]) / max(1, int(r[1]))) for r in rows]

    def replies_except(self, player: str):  # type: ignore[no-untyped-def]
        return lambda board: self.moves_except(player, board)

    def opponents_of(self, player: str) -> list[str]:
        """Jogadores observados em partidas CONTRA ``player`` (ex.: os seus adversários no Monitor);
        quem só entrou por PGN, jogando contra outras pessoas, fica de fora."""
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT DISTINCT player FROM obs_games WHERE opponent = ? AND player <> ?", (player, player)
            ).fetchall()
        return sorted((r[0] for r in rows), key=str.lower)

    def moves_against(self, player: str, board: chess.Board) -> list[tuple[str, int, float]]:
        """Lances, nesta posição, dos jogadores que já jogaram contra ``player`` (``opponents_of``)."""
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT move_uci, SUM(count), SUM(total_loss) FROM obs_moves WHERE position_key = ? AND player IN "
                "(SELECT DISTINCT player FROM obs_games WHERE opponent = ? AND player <> ?) GROUP BY move_uci",
                (board.epd(), player, player),
            ).fetchall()
        return [(r[0], int(r[1]), float(r[2]) / max(1, int(r[1]))) for r in rows]

    def replies_against(self, player: str):  # type: ignore[no-untyped-def]
        """Função ``board -> lances`` dos adversários reais de ``player`` (``moves_against``)."""
        return lambda board: self.moves_against(player, board)

    def replies_of(self, player: str | None):  # type: ignore[no-untyped-def]
        """Função ``board -> lances`` para ``ObservedBook``/``ObservedModel``."""
        return lambda board: self.moves(player, board)

    def repertoire(self, player: str, max_plies: int = 12, min_count: int = 1) -> list[tuple[str, int]]:
        """Linhas mais jogadas por ``player`` a partir da posição inicial (SAN, vezes), seguindo o
        lance mais frequente de quem joga em cada posição (os dois lados, do que foi observado)."""
        out: list[tuple[str, int]] = []
        first = self.moves(player, chess.Board())
        if not first:
            # jogou de Pretas: parte das respostas dele aos primeiros lances observados das Brancas
            starts = self._black_starts(player)
        else:
            starts = [(chess.Board(), "")]
        for start, prefix in starts:
            for uci, count, _ in sorted(self.moves(player, start), key=lambda r: -r[1])[:4]:
                if count < min_count:
                    continue
                board = start.copy()
                sans = [prefix] if prefix else []
                sans.append(board.san(chess.Move.from_uci(uci)))
                board.push_uci(uci)
                for _ in range(max_plies):
                    nxt = self.moves(player, board) or self.moves(None, board)
                    if not nxt:
                        break
                    u, _c, _l = max(nxt, key=lambda r: r[1])
                    mv = chess.Move.from_uci(u)
                    if mv not in board.legal_moves:
                        break
                    sans.append(board.san(mv))
                    board.push(mv)
                out.append((" ".join(sans), count))
        return sorted(out, key=lambda kv: -kv[1])

    def _black_starts(self, player: str) -> list[tuple[chess.Board, str]]:
        starts = []
        root = chess.Board()
        for mv in root.legal_moves:
            b = root.copy()
            b.push(mv)
            if self.moves(player, b):
                starts.append((b, root.san(mv)))
        return starts


def refit(store: ObservationStore, player: str) -> ObservedProfile | None:
    """Reajusta o perfil de ``player`` com todas as decisões estudadas (rápido: sem motor)."""
    from argus.chess.observation import fit_profile

    prof = fit_profile(store.decisions(player), player, store.studied_games(player))
    if prof is None or not store.save_profile(prof):
        return None
    return prof


def study_pending(
    store: ObservationStore,
    engine: Analyzer,
    stop: threading.Event | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    player: str | None = None,
    time_s: float | None = None,
    multipv: int | None = None,
) -> list[ObservedProfile]:
    """Estuda as partidas pendentes com o motor (thread de trabalho) e reajusta os perfis tocados.

    Uma partida interrompida no meio não é salva (volta a ficar pendente).
    """
    from argus.chess.observation import STUDY_MULTIPV, STUDY_TIME_S, study_game

    games = store.pending(player)
    touched: list[str] = []
    for i, g in enumerate(games):
        if stop is not None and stop.is_set():
            break
        if on_progress is not None:
            on_progress(i, len(games), g.player)
        decisions = study_game(
            g.board, g.color, engine, time_s or STUDY_TIME_S, multipv or STUDY_MULTIPV, stop
        )
        if stop is not None and stop.is_set():
            break
        store.save_decisions(g.game_id, decisions)
        if g.player not in touched:
            touched.append(g.player)
    if on_progress is not None:
        on_progress(len(games), len(games), "")
    return [p for name in touched if (p := refit(store, name)) is not None]
