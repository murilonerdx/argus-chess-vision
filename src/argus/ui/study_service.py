"""Estudo das partidas observadas em segundo plano (Stockfish próprio, 1 thread).

Um único serviço por processo (``study_service``): o Monitor dispara ao fim de uma partida observada
e a página Aprendizado mostra o progresso e o resultado. Nada roda na thread da interface.
"""

from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QObject, Signal

from argus.storage.observation_store import ObservationStore, study_pending
from argus.storage.settings import Settings

log = logging.getLogger(__name__)


class StudyService(QObject):
    progress = Signal(int, int, str)  # feitas, total, jogador
    finished = Signal(object)  # list[ObservedProfile] reajustados
    failed = Signal(str)
    busyChanged = Signal(bool)
    imported = Signal(int, int, str)  # novas, ignoradas, jogador (importação de PGN em segundo plano)

    def __init__(self, settings: Settings, store: ObservationStore | None = None) -> None:
        super().__init__()
        self.settings = settings
        self.store = store
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, player: str | None = None) -> bool:
        """Estuda as partidas pendentes (de ``player`` ou de todos). False se já estiver rodando."""
        if self.running:
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(player,), name="argus-estudo", daemon=True)
        self._thread.start()
        self.busyChanged.emit(True)
        return True

    def refit(self, player: str) -> bool:
        """Reajusta o perfil de ``player`` sem motor (validação cruzada leva alguns segundos)."""
        if self.running:
            return False
        self._thread = threading.Thread(
            target=self._run_refit, args=(player,), name="argus-ajuste", daemon=True
        )
        self._thread.start()
        self.busyChanged.emit(True)
        return True

    def _run_refit(self, player: str) -> None:
        from argus.storage.observation_store import refit

        try:
            prof = refit(self.store or ObservationStore(), player)
            self.finished.emit([prof] if prof is not None else [])
        except Exception as exc:
            log.exception("Falha ao reajustar o perfil")
            self.failed.emit(str(exc))
        finally:
            self.busyChanged.emit(False)

    def import_pgn(self, text: str, player: str) -> bool:
        """Importa um PGN (pode ter milhares de partidas) fora da thread da interface."""
        if self.running:
            return False
        self._thread = threading.Thread(
            target=self._run_import, args=(text, player), name="argus-importar", daemon=True
        )
        self._thread.start()
        self.busyChanged.emit(True)
        return True

    def _run_import(self, text: str, player: str) -> None:
        try:
            added, skipped = (self.store or ObservationStore()).import_pgn(text, player)
            self.imported.emit(added, skipped, player)
        except Exception as exc:
            log.exception("Falha ao importar o PGN")
            self.failed.emit(str(exc))
        finally:
            self.busyChanged.emit(False)

    def stop(self) -> None:
        self._stop.set()

    def wait(self, timeout: float = 30.0) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self, player: str | None) -> None:
        from argus.chess.stockfish_client import EngineOptions, StockfishClient

        engine = None
        try:
            store = self.store or ObservationStore()
            if not store.pending(player):
                self.finished.emit([])
                return
            engine = StockfishClient(
                self.settings.stockfish_path or None, EngineOptions(threads=1, hash_mb=32)
            )
            profiles = study_pending(store, engine, self._stop, self.progress.emit, player)
            self.finished.emit(profiles)
        except Exception as exc:
            log.exception("Falha no estudo das partidas observadas")
            self.failed.emit(str(exc))
        finally:
            if engine is not None:
                engine.close()
            self.busyChanged.emit(False)


_service: StudyService | None = None


def study_service(settings: Settings) -> StudyService:
    global _service
    if _service is None:
        _service = StudyService(settings)
    return _service
