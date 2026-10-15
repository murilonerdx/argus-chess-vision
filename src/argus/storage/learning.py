"""Aprendizado do laboratório: resultados por posição/lance e placar por nível (SQLite local).

Depois de cada partida do laboratório, cada lance dos primeiros ``max_plies`` meios-lances é
registrado com o resultado do ponto de vista de QUEM o jogou (inclusive os lances do
adversário — o agente também aprende com as derrotas). ``move_stats`` devolve esse histórico
para ``argus.chess.strength.choose_move``, que favorece lances que venceram — sempre dentro dos
candidatos aceitáveis do nível. Nada sai da máquina; não há modelo de IA nem serviço externo.

Segundo nível, que generaliza: ``structure_moves`` guarda o resultado por **estrutura de peões** e
lance (peça + casas), em até ``max_struct_plies`` meios-lances, em três granularidades
(``STRUCTURE_LEVELS``): todos os peões, só as colunas centrais c–f e só d–e (+ quem joga). Posições
idênticas quase não se repetem depois da abertura; quanto mais grossa a chave, mais ela se repete
(medido fora da amostra em 80 partidas bot × bot: 4,8% / 13,6% / 40,6% das posições têm um lance
vencedor conhecido) e menos específica é a evidência — por isso cada nível tem um peso menor.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.pgn

from argus.chess.coach import MoveReview
from argus.storage.settings import app_data_dir

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lab_games (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    finished_at REAL NOT NULL,
    agent_level TEXT NOT NULL,
    opponent_level TEXT NOT NULL,
    agent_color TEXT NOT NULL,
    result TEXT NOT NULL,
    agent_score REAL NOT NULL,
    plies INTEGER NOT NULL,
    agent_acpl REAL,
    pgn TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lab_moves (
    position_key TEXT NOT NULL,
    move_uci TEXT NOT NULL,
    wins INTEGER NOT NULL DEFAULT 0,
    draws INTEGER NOT NULL DEFAULT 0,
    losses INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (position_key, move_uci)
);
CREATE TABLE IF NOT EXISTS lab_pawn_moves (
    level TEXT NOT NULL,
    struct_key TEXT NOT NULL,
    move_key TEXT NOT NULL,
    wins INTEGER NOT NULL DEFAULT 0,
    draws INTEGER NOT NULL DEFAULT 0,
    losses INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (level, struct_key, move_key)
);
"""

# (nível, colunas consideradas, peso relativo à posição exata)
STRUCTURE_LEVELS: tuple[tuple[str, tuple[int, ...], float], ...] = (
    ("estrutura completa", tuple(range(8)), 0.5),
    ("centro c–f", (2, 3, 4, 5), 0.3),
    ("centro d–e", (3, 4), 0.15),
)


@dataclass(frozen=True)
class StructureStat:
    level: str
    weight: float
    wins: int
    draws: int
    losses: int


def position_key(board: chess.Board) -> str:
    """Peças + vez + roques + en passant (sem relógios): posições iguais por transposição batem."""
    return board.epd()


def structure_key(board: chess.Board, files: tuple[int, ...] = tuple(range(8))) -> str:
    """Estrutura de peões (casas dos peões brancos e pretos nas colunas ``files``) + quem joga."""
    mask = 0
    for f in files:
        mask |= int(chess.BB_FILES[f])
    w = int(board.pieces(chess.PAWN, chess.WHITE)) & mask
    b = int(board.pieces(chess.PAWN, chess.BLACK)) & mask
    return f"{w:x}:{b:x}:{'w' if board.turn == chess.WHITE else 'b'}"


def move_key(board: chess.Board, move: chess.Move) -> str:
    """Peça + lance (``Ng1f3``): o mesmo lance de outra peça não conta."""
    piece = board.piece_at(move.from_square)
    return (piece.symbol() if piece is not None else "?") + move.uci()


@dataclass(frozen=True)
class LevelRecord:
    agent_level: str
    opponent_level: str
    games: int
    wins: int
    draws: int
    losses: int
    avg_acpl: float | None

    @property
    def score_pct(self) -> float:
        return 100.0 * (self.wins + 0.5 * self.draws) / self.games if self.games else 0.0


class LearningStore:
    def __init__(self, path: Path | None = None, max_plies: int = 30, max_struct_plies: int = 120) -> None:
        self.path = path or (app_data_dir() / "argus.sqlite3")
        self.max_plies = max_plies
        self.max_struct_plies = max_struct_plies
        self._lock = threading.Lock()
        with self._connect() as con:
            con.executescript(_SCHEMA)
            old = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lab_struct_moves'"
            ).fetchone()
            if old:  # versão anterior (só a estrutura completa): migra e descarta a tabela velha
                con.execute(
                    "INSERT OR IGNORE INTO lab_pawn_moves (level, struct_key, move_key, wins, draws, losses) "
                    "SELECT ?, struct_key, move_key, wins, draws, losses FROM lab_struct_moves",
                    (STRUCTURE_LEVELS[0][0],),
                )
                con.execute("DROP TABLE lab_struct_moves")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    # ------------------------------------------------------------ gravação
    def record_game(
        self,
        board: chess.Board,
        agent_color: chess.Color,
        agent_level: str,
        opponent_level: str,
        agent_acpl: float | None = None,
        learn: bool = True,
        result: str | None = None,
    ) -> None:
        """``board``: partida terminada (com ``move_stack``). Partidas sem resultado são ignoradas.

        ``result`` ("1-0"/"0-1"/"1/2-1/2"): para partidas encerradas sem fim no tabuleiro
        (adjudicação, desistência, tempo).
        """
        if result is None:
            outcome = board.outcome(claim_draw=True)
            if outcome is None:
                return
            result = outcome.result()
        if result not in ("1-0", "0-1", "1/2-1/2"):
            return
        winner = {"1-0": chess.WHITE, "0-1": chess.BLACK}.get(result)
        agent_score = 0.5 if winner is None else (1.0 if winner == agent_color else 0.0)
        game = chess.pgn.Game.from_board(board)
        game.headers["Event"] = "ARGUS laboratório local"
        game.headers["White"] = (
            f"agente ({agent_level})" if agent_color == chess.WHITE else f"adversário ({opponent_level})"
        )
        game.headers["Black"] = (
            f"agente ({agent_level})" if agent_color == chess.BLACK else f"adversário ({opponent_level})"
        )
        rows: list[tuple[str, str, int, int, int]] = []
        struct_rows: list[tuple[str, str, str, int, int, int]] = []
        if learn:
            replay = board.root()
            for ply, mv in enumerate(board.move_stack[: max(self.max_plies, self.max_struct_plies)]):
                mover = replay.turn
                if winner is None:
                    w, d, lo = 0, 1, 0
                elif winner == mover:
                    w, d, lo = 1, 0, 0
                else:
                    w, d, lo = 0, 0, 1
                if ply < self.max_plies:
                    rows.append((position_key(replay), mv.uci(), w, d, lo))
                if ply < self.max_struct_plies:
                    mk = move_key(replay, mv)
                    for level, files, _weight in STRUCTURE_LEVELS:
                        struct_rows.append((level, structure_key(replay, files), mk, w, d, lo))
                replay.push(mv)
        with self._lock, self._connect() as con:
            con.execute(
                "INSERT INTO lab_games (finished_at, agent_level, opponent_level, agent_color, result, "
                "agent_score, plies, agent_acpl, pgn) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    time.time(),
                    agent_level,
                    opponent_level,
                    "white" if agent_color == chess.WHITE else "black",
                    result,
                    agent_score,
                    len(board.move_stack),
                    agent_acpl,
                    str(game),
                ),
            )
            con.executemany(
                "INSERT INTO lab_moves (position_key, move_uci, wins, draws, losses) VALUES (?,?,?,?,?) "
                "ON CONFLICT(position_key, move_uci) DO UPDATE SET wins = wins + excluded.wins, "
                "draws = draws + excluded.draws, losses = losses + excluded.losses",
                rows,
            )
            con.executemany(
                "INSERT INTO lab_pawn_moves (level, struct_key, move_key, wins, draws, losses) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(level, struct_key, move_key) DO UPDATE SET wins = wins + excluded.wins, "
                "draws = draws + excluded.draws, losses = losses + excluded.losses",
                struct_rows,
            )

    # ------------------------------------------------------------- consulta
    def move_stats(self, board: chess.Board) -> dict[str, tuple[int, int, int]]:
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT move_uci, wins, draws, losses FROM lab_moves WHERE position_key = ?",
                (position_key(board),),
            ).fetchall()
        return {r[0]: (int(r[1]), int(r[2]), int(r[3])) for r in rows}

    def structure_moves(self, board: chess.Board) -> dict[str, StructureStat]:
        """``uci -> StructureStat`` dos lances LEGAIS aqui já jogados (mesma peça, mesmas casas) noutra
        posição com a mesma estrutura de peões, no nível MAIS específico em que aparecem."""
        legal = {move_key(board, m): m.uci() for m in board.legal_moves}
        out: dict[str, StructureStat] = {}
        with self._lock, self._connect() as con:
            for level, files, weight in STRUCTURE_LEVELS:  # do mais específico ao mais grosso
                rows = con.execute(
                    "SELECT move_key, wins, draws, losses FROM lab_pawn_moves WHERE level = ? AND struct_key = ?",
                    (level, structure_key(board, files)),
                ).fetchall()
                for mk, w, d, lo in rows:
                    uci = legal.get(mk)
                    if uci is not None and uci not in out:
                        out[uci] = StructureStat(level, weight, int(w), int(d), int(lo))
        return out

    def level_records(self) -> list[LevelRecord]:
        with self._lock, self._connect() as con:
            rows = con.execute(
                "SELECT agent_level, opponent_level, COUNT(*), "
                "SUM(agent_score = 1.0), SUM(agent_score = 0.5), SUM(agent_score = 0.0), AVG(agent_acpl) "
                "FROM lab_games GROUP BY agent_level, opponent_level ORDER BY COUNT(*) DESC"
            ).fetchall()
        return [
            LevelRecord(r[0], r[1], int(r[2]), int(r[3] or 0), int(r[4] or 0), int(r[5] or 0), r[6])
            for r in rows
        ]

    def counts(self) -> tuple[int, int]:
        """(partidas registradas, pares posição/lance aprendidos)."""
        with self._lock, self._connect() as con:
            g = con.execute("SELECT COUNT(*) FROM lab_games").fetchone()[0]
            m = con.execute("SELECT COUNT(*) FROM lab_moves").fetchone()[0]
        return int(g), int(m)

    def clear(self) -> None:
        with self._lock, self._connect() as con:
            con.execute("DELETE FROM lab_games")
            con.execute("DELETE FROM lab_moves")
            con.execute("DELETE FROM lab_pawn_moves")


def agent_acpl(reviews: dict[int, MoveReview], agent_color: chess.Color, cap_cp: int = 1000) -> float | None:
    """Perda média em centipeões dos lances do agente (cada perda limitada a ``cap_cp``)."""
    losses = [
        min(cap_cp, r.loss_cp) for r in reviews.values() if r.color == agent_color and r.loss_cp is not None
    ]
    return sum(losses) / len(losses) if losses else None
