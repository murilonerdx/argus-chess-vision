"""Cliente Stockfish (UCI via python-chess) em processo separado, com cancelamento e watchdog.

* ``find_stockfish``: localiza o executável (configuração, ``ARGUS_STOCKFISH``, pasta
  ``engines/``, PATH e caminhos comuns). Nada é baixado automaticamente.
* ``StockfishClient``: uma instância de motor por sessão; ``analyse`` é cancelável a
  partir de outra thread (``cancel``) e reinicia o processo se ele morrer.
* ``AnalysisService``: worker "somente a posição mais recente" — uma nova posição
  cancela a análise anterior; resultados de ``position_id`` antigos são descartados.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.engine

from argus.chess.analysis import PROFILES, AnalysisProfile, build_analysis
from argus.domain.types import EngineAnalysis

log = logging.getLogger(__name__)


class EngineUnavailableError(RuntimeError):
    pass


def _candidate_paths() -> list[Path]:
    exe = "stockfish.exe" if sys.platform == "win32" else "stockfish"
    paths: list[Path] = []
    env = os.environ.get("ARGUS_STOCKFISH")
    if env:
        paths.append(Path(env))
    repo_root = Path(__file__).resolve().parents[3]
    from argus.storage.settings import app_data_dir

    for base in (app_data_dir() / "engines", repo_root / "engines"):
        if base.is_dir():
            paths.extend(sorted(base.glob("**/stockfish*" + (".exe" if sys.platform == "win32" else ""))))
    which = shutil.which(exe) or shutil.which("stockfish")
    if which:
        paths.append(Path(which))
    if sys.platform == "win32":
        for base in (os.environ.get("PROGRAMFILES", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
            if base:
                paths.extend(sorted(Path(base).glob("Stockfish*/**/stockfish*.exe")))
    else:
        paths.extend(
            [Path("/usr/games/stockfish"), Path("/usr/bin/stockfish"), Path("/opt/homebrew/bin/stockfish")]
        )
    return paths


def find_stockfish(configured: str | os.PathLike[str] | None = None) -> Path | None:
    cands = ([Path(configured)] if configured else []) + _candidate_paths()
    for p in cands:
        try:
            if p.is_file() and (sys.platform == "win32" or os.access(p, os.X_OK)):
                return p
        except OSError:
            continue
    return None


@dataclass(frozen=True)
class EngineOptions:
    threads: int = 2
    hash_mb: int = 64
    skill_level: int | None = None  # 0..20; None = força máxima


class StockfishClient:
    def __init__(
        self, path: str | os.PathLike[str] | None = None, options: EngineOptions | None = None
    ) -> None:
        found = find_stockfish(path)
        if found is None:
            raise EngineUnavailableError(
                "Stockfish não encontrado. Instale-o (scripts/bootstrap.ps1 explica) ou defina ARGUS_STOCKFISH."
            )
        self.path = found
        self.options = options or EngineOptions()
        self._engine: chess.engine.SimpleEngine | None = None
        self._lock = threading.RLock()
        self._current: chess.engine.SimpleAnalysisResult | None = None
        self._cancel = threading.Event()
        self.restarts = 0
        self.id_name = ""

    # ----------------------------------------------------------- ciclo de vida
    def start(self) -> None:
        with self._lock:
            if self._engine is not None:
                return
            self._engine = chess.engine.SimpleEngine.popen_uci(str(self.path), timeout=15)
            self.id_name = self._engine.id.get("name", "UCI engine")
            self._configure(self.options)

    def _configure(self, opts: EngineOptions) -> None:
        assert self._engine is not None
        cfg: dict[str, int | bool] = {}
        available = self._engine.options
        if "Threads" in available:
            cfg["Threads"] = max(1, opts.threads)
        if "Hash" in available:
            cfg["Hash"] = max(1, opts.hash_mb)
        if opts.skill_level is not None and "Skill Level" in available:
            cfg["Skill Level"] = int(min(20, max(0, opts.skill_level)))
        if "UCI_ShowWDL" in available:
            cfg["UCI_ShowWDL"] = True  # probabilidades V/E/D por linha
        if cfg:
            self._engine.configure(cfg)

    def configure(self, options: EngineOptions) -> None:
        with self._lock:
            self.options = options
            if self._engine is not None:
                self._configure(options)

    def close(self) -> None:
        self.cancel()
        with self._lock:
            eng, self._engine = self._engine, None
        if eng is not None:
            try:
                eng.close()
            except Exception:  # processo já morto
                log.debug("Falha ao encerrar motor", exc_info=True)

    def _restart(self) -> None:
        with self._lock:
            eng, self._engine = self._engine, None
            if eng is not None:
                try:
                    eng.close()
                except Exception:
                    log.debug("Falha ao fechar motor travado", exc_info=True)
            self.restarts += 1
            log.warning("Reiniciando Stockfish (reinício #%d)", self.restarts)
        self.start()

    def __enter__(self) -> StockfishClient:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def running(self) -> bool:
        return self._engine is not None

    # ---------------------------------------------------------------- análise
    def cancel(self) -> None:
        """Interrompe a análise em andamento (thread-safe; retorna imediatamente)."""
        self._cancel.set()
        cur = self._current
        if cur is not None:
            try:
                cur.stop()
            except Exception:
                log.debug("stop() falhou", exc_info=True)

    def analyse(
        self,
        board: chess.Board,
        position_id: str,
        profile: AnalysisProfile = PROFILES["instantaneo"],
        on_update: Callable[[EngineAnalysis], None] | None = None,
        update_interval_s: float = 0.15,
    ) -> EngineAnalysis:
        """Análise MultiPV bloqueante (chamar em worker). Retorna parcial se cancelada."""
        if board.is_game_over():
            return build_analysis(position_id, board, {}, 0.0, True)
        for attempt in range(2):
            try:
                return self._analyse_once(board, position_id, profile, on_update, update_interval_s)
            except (chess.engine.EngineTerminatedError, chess.engine.EngineError, TimeoutError):
                log.exception("Erro no motor (tentativa %d)", attempt + 1)
                if attempt == 0:
                    self._restart()
                else:
                    raise
        raise AssertionError("inalcançável")

    def _analyse_once(
        self,
        board: chess.Board,
        position_id: str,
        profile: AnalysisProfile,
        on_update: Callable[[EngineAnalysis], None] | None,
        update_interval_s: float,
    ) -> EngineAnalysis:
        self.start()
        assert self._engine is not None
        self._cancel.clear()
        limit = chess.engine.Limit(time=profile.time_s, depth=profile.depth)
        multipv = max(1, min(profile.multipv, board.legal_moves.count()))
        infos: dict[int, chess.engine.InfoDict] = {}
        t0 = time.perf_counter()
        watchdog_s = profile.time_s + 10.0
        last_emit = 0.0
        wanted = chess.engine.INFO_BASIC | chess.engine.INFO_SCORE | chess.engine.INFO_PV
        with self._engine.analysis(board, limit, multipv=multipv, info=wanted) as an:
            self._current = an
            try:
                if self._cancel.is_set():
                    an.stop()
                for info in an:
                    k = int(info.get("multipv", 1))
                    if "pv" in info:
                        infos[k] = info
                    now = time.perf_counter()
                    if now - t0 > watchdog_s:
                        an.stop()
                        raise TimeoutError("watchdog: análise excedeu o orçamento")
                    if on_update and infos and now - last_emit >= update_interval_s:
                        last_emit = now
                        on_update(build_analysis(position_id, board, dict(infos), (now - t0) * 1000, False))
            finally:
                self._current = None
        complete = not self._cancel.is_set()
        return build_analysis(position_id, board, infos, (time.perf_counter() - t0) * 1000, complete)

    def play(self, board: chess.Board, time_s: float = 0.1) -> chess.Move:
        """Lance do motor (usado pelo ADVERSÁRIO do laboratório local)."""
        self.start()
        assert self._engine is not None
        try:
            result = self._engine.play(board, chess.engine.Limit(time=time_s))
        except chess.engine.EngineTerminatedError:
            self._restart()
            assert self._engine is not None
            result = self._engine.play(board, chess.engine.Limit(time=time_s))
        if result.move is None or result.move not in board.legal_moves:
            raise chess.engine.EngineError(f"Motor devolveu lance inválido: {result.move}")
        return result.move


class AnalysisService:
    """Worker de análise com fila de tamanho 1 (sempre a posição mais nova)."""

    def __init__(
        self,
        client: StockfishClient,
        on_result: Callable[[EngineAnalysis], None],
        profile: AnalysisProfile = PROFILES["instantaneo"],
    ) -> None:
        self.client = client
        self.on_result = on_result
        self.profile = profile
        self._pending: tuple[str, chess.Board] | None = None
        self._current_id: str | None = None
        self._cv = threading.Condition()
        self._stop = False
        self._paused = False
        self._thread = threading.Thread(target=self._run, name="argus-engine", daemon=True)
        self.errors: list[str] = []

    def start(self) -> None:
        self._thread.start()

    def submit(self, position_id: str, board: chess.Board) -> None:
        with self._cv:
            self._pending = (position_id, board.copy())
            if self._current_id is not None and self._current_id != position_id:
                self.client.cancel()  # análise antiga perdeu relevância
            self._cv.notify_all()

    @property
    def current_position_id(self) -> str | None:
        return self._current_id

    def set_paused(self, paused: bool) -> None:
        with self._cv:
            self._paused = paused
            if paused:
                self.client.cancel()
            self._cv.notify_all()

    def cancel_current(self) -> None:
        with self._cv:
            self._pending = None
        self.client.cancel()

    def stop(self, timeout: float = 3.0) -> None:
        with self._cv:
            self._stop = True
            self._pending = None
            self._cv.notify_all()
        self.client.cancel()
        if self._thread.is_alive():
            self._thread.join(timeout)

    def _emit_if_current(self, a: EngineAnalysis) -> None:
        with self._cv:
            stale = self._pending is not None and self._pending[0] != a.position_id
        if not stale and not self._stop:
            self.on_result(a)

    def _run(self) -> None:
        try:
            self.client.start()  # aquece o processo do motor antes da primeira posição
        except Exception as exc:
            log.exception("Motor não iniciou")
            self.errors.append(f"{type(exc).__name__}: {exc}")
        while True:
            with self._cv:
                while not self._stop and (self._pending is None or self._paused):
                    self._cv.wait()
                if self._stop:
                    return
                assert self._pending is not None
                pid, board = self._pending
                self._pending = None
                self._current_id = pid
            try:
                result = self.client.analyse(board, pid, self.profile, on_update=self._emit_if_current)
                self._emit_if_current(result)
            except Exception as exc:
                log.exception("Falha na análise")
                self.errors.append(f"{type(exc).__name__}: {exc}")
            finally:
                with self._cv:
                    self._current_id = None
