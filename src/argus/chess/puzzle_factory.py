"""Fábrica de exercícios: partidas bot × bot (e as suas partidas salvas) viram táticas no banco.

Uma thread daemon joga partidas entre personalidades do laboratório com força sorteada entre 35 e
60 (``sandbox.tournament.play_bot_game`` — erram como gente, o que cria táticas), varre cada
partida com ``tactics.harvest_game`` e grava o que achar com ``ProgressStore.add_puzzle(...,
source="fábrica")``. Também colhe das partidas salvas no histórico (``SessionStore`` com PGN),
cada uma uma vez só. Tudo local: nada joga fora do próprio app.

O motor é próprio da fábrica (1 thread, para não disputar a CPU com a interface) e é fechado no
fim; ``stop`` cancela a análise em andamento e a thread termina na próxima checagem.
"""

from __future__ import annotations

import io
import logging
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

import chess
import chess.pgn

from argus.chess.human_model import HumanModel, MaiaModel
from argus.chess.personality import PERSONALITIES
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.chess.tactics import RATER_RATING, Tactic, harvest_game
from argus.storage.progress import ProgressStore
from argus.storage.sqlite import SessionStore

log = logging.getLogger(__name__)

FACTORY_SOURCE = "fábrica"
# Personalidades sem busca de armadilhas (mais rápidas) e sem o Rival (que estuda VOCÊ)
PERSONALITY_POOL: tuple[str, ...] = tuple(
    k for k, p in PERSONALITIES.items() if not p.rival and p.trap_weight == 0
)


@dataclass
class FactoryStats:
    games: int = 0  # partidas bot × bot jogadas
    sessions: int = 0  # partidas salvas varridas
    positions: int = 0
    tactics: int = 0  # táticas achadas
    saved: int = 0  # exercícios novos no banco (posições repetidas são ignoradas)
    seconds: float = 0.0
    last: str = ""  # última tática gravada (texto curto)


def default_rater() -> HumanModel | None:
    """Maia 1500 se instalada (estima a dificuldade); senão ``None`` (heurística)."""
    model = MaiaModel(RATER_RATING)
    return model if model.available else None


def save_tactic(store: ProgressStore, tactic: Tactic, source: str = FACTORY_SOURCE) -> bool:
    """Grava a tática como exercício (``solution`` vazia = exercício de um lance)."""
    board = chess.Board(tactic.fen)
    played = ""
    if tactic.played_uci:
        mv = chess.Move.from_uci(tactic.played_uci)
        if mv in board.legal_moves:
            played = board.san(mv)
    return store.add_puzzle(
        tactic.fen,
        tactic.solution[0],
        list(tactic.accepted),
        played,
        max(0, tactic.gap_cp),
        source,
        theme=tactic.theme,
        rating=float(tactic.rating),
        solution=list(tactic.solution) if len(tactic.solution) > 1 else [],
    )


class PuzzleFactory:
    def __init__(
        self,
        store: ProgressStore,
        make_engine: Callable[[], StockfishClient | None],
        bot_time_s: float = 0.05,
        tactic_time_s: float = 0.15,
        verify_time_s: float | None = 1.0,  # conferência dos candidatos (análise curta oscila)
        strengths: tuple[int, int] = (35, 60),
        max_plies: int = 160,
        make_rater: Callable[[], HumanModel | None] | None = default_rater,
        seed: int | None = None,
        on_update: Callable[[FactoryStats], None] | None = None,
        on_finished: Callable[[FactoryStats, str], None] | None = None,
    ) -> None:
        self.store = store
        self.make_engine = make_engine
        self.bot_time_s = bot_time_s
        self.tactic_time_s = tactic_time_s
        self.verify_time_s = verify_time_s
        self.strengths = strengths
        self.max_plies = max_plies
        self.make_rater = make_rater
        self.rng = random.Random(seed)
        self.on_update = on_update
        self.on_finished = on_finished
        self.stats = FactoryStats()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._client: StockfishClient | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------ thread
    def start(
        self, games: int | None = None, sessions: SessionStore | None = None, session_limit: int = 30
    ) -> str | None:
        """Começa numa thread daemon (``games=None`` = até ``stop``). ``sessions``: um
        ``SessionStore`` para colher as partidas salvas antes. Devolve o motivo se não começar."""
        if self.running:
            return "A fábrica já está rodando."
        client = self.make_engine()
        if client is None:
            return "Stockfish não encontrado."
        self._stop.clear()
        self._client = client
        self._thread = threading.Thread(
            target=self._run,
            args=(client, games, sessions, session_limit),
            name="argus-puzzle-factory",
            daemon=True,
        )
        self._thread.start()
        return None

    def stop(self) -> None:
        self._stop.set()
        client = self._client
        if client is not None:
            client.cancel()

    def join(self, timeout: float | None = None) -> bool:
        t = self._thread
        if t is not None:
            t.join(timeout)
        return not self.running

    def _run(
        self, client: StockfishClient, games: int | None, sessions: SessionStore | None, session_limit: int
    ) -> None:
        msg = ""
        rater: HumanModel | None = None
        try:
            client.configure(EngineOptions(threads=1, hash_mb=32))
            rater = self.make_rater() if self.make_rater is not None else None
            if sessions is not None:
                self.harvest_sessions(client, sessions, rater, session_limit)
            n = 0
            while not self._stop.is_set() and (games is None or n < games):
                self.play_and_harvest(client, rater)
                n += 1
        except Exception as exc:
            log.exception("Fábrica de exercícios falhou")
            msg = f"Erro: {exc}"
        finally:
            client.close()
            close = getattr(rater, "close", None)
            if callable(close):
                close()
            self._client = None
            if self.on_finished is not None:
                self.on_finished(replace(self.stats), msg)

    # ------------------------------------------------------------ trabalho (síncrono)
    def _emit(self) -> None:
        if self.on_update is not None:
            self.on_update(replace(self.stats))

    def _save_all(self, tactics: list[Tactic]) -> int:
        added = 0
        for t in tactics:
            if save_tactic(self.store, t):
                added += 1
                self.stats.last = f"{t.san_line()} ({t.theme}, {t.rating:.0f})"
        self.stats.tactics += len(tactics)
        self.stats.saved += added
        return added

    def play_and_harvest(self, client: StockfishClient, rater: HumanModel | None = None) -> int:
        """Uma partida bot × bot + colheita. Devolve quantos exercícios novos foram gravados."""
        from argus.chess.openings import book_if_ready
        from argus.sandbox.tournament import BotSpec, _Policy, play_bot_game

        t0 = time.perf_counter()
        lo, hi = self.strengths
        specs = [
            BotSpec(self.rng.choice(PERSONALITY_POOL), self.rng.randint(lo, hi)),
            BotSpec(self.rng.choice(PERSONALITY_POOL), self.rng.randint(lo, hi)),
        ]
        seed = self.rng.randrange(1 << 30)
        openings = book_if_ready()
        white = _Policy(specs[0], openings, seed, client)
        black = _Policy(specs[1], openings, seed + 1, client)
        try:
            board, result = play_bot_game(white, black, client, self.bot_time_s, self.max_plies, self._stop)
        finally:
            white.close()
            black.close()
        if result == "*" and self._stop.is_set():
            return 0
        tactics = harvest_game(
            board,
            client,
            self.tactic_time_s,
            rater=rater,
            stop=self._stop,
            min_ply=4,
            verify_time_s=self.verify_time_s,
        )
        self.stats.games += 1
        self.stats.positions += len(board.move_stack) + 1
        added = self._save_all(tactics)
        self.stats.seconds += time.perf_counter() - t0
        log.info(
            "Fábrica: %s × %s (%s) → %d tática(s), %d nova(s)",
            specs[0].name,
            specs[1].name,
            result,
            len(tactics),
            added,
        )
        self._emit()
        return added

    def harvest_sessions(
        self,
        client: StockfishClient,
        sessions: SessionStore,
        rater: HumanModel | None = None,
        limit: int = 30,
    ) -> int:
        """Colhe das partidas salvas (``SessionStore.recent``) ainda não varridas."""
        done = self.store.harvested_sessions()
        added = 0
        for rec in sessions.recent(limit):
            if self._stop.is_set():
                break
            if rec.id in done or not rec.pgn:
                continue
            game = chess.pgn.read_game(io.StringIO(rec.pgn))
            if game is None:
                continue
            board = game.end().board()
            if not board.move_stack:
                self.store.mark_session_harvested(rec.id, 0)
                continue
            t0 = time.perf_counter()
            tactics = harvest_game(
                board,
                client,
                self.tactic_time_s,
                rater=rater,
                stop=self._stop,
                verify_time_s=self.verify_time_s,
            )
            added += self._save_all(tactics)
            if self._stop.is_set():
                break  # varredura interrompida: a partida fica para a próxima vez
            self.stats.sessions += 1
            self.stats.positions += len(board.move_stack) + 1
            self.stats.seconds += time.perf_counter() - t0
            self.store.mark_session_harvested(rec.id, len(tactics))
            self._emit()
        return added
