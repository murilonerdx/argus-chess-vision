"""Gerencia o ciclo de vida de UMA sessão ativa (controlador + motor + captura) para a UI."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from pathlib import Path

import chess
from PySide6.QtCore import QObject, Signal

from argus.bootstrap import Services
from argus.capture.base import ThreadedCapture
from argus.chess.coach import MoveReview
from argus.chess.pgn import board_to_pgn
from argus.chess.plan import Plan
from argus.chess.stockfish_client import StockfishClient
from argus.chess.strength import MovePolicy
from argus.domain.types import BoardCorners, Orientation
from argus.execution.base import ActionExecutor
from argus.orchestrator.controller import ControllerConfig, SessionController, SessionMode
from argus.storage.settings import app_data_dir
from argus.storage.sqlite import SessionRecord, SessionStore
from argus.ui.qt_bridge import QtControllerBridge

log = logging.getLogger(__name__)


class SessionManager(QObject):
    runningChanged = Signal(bool, bool)  # running, paused
    planChanged = Signal(object)  # Plan | None (Planejador / opção escolhida -> Monitor)

    def __init__(self, services: Services) -> None:
        super().__init__()
        self.services = services
        self.bridge = QtControllerBridge()
        self.controller: SessionController | None = None
        self.engine: StockfishClient | None = None
        self.session_id = ""
        self.source = ""
        self.started_at = 0.0
        self.paused = False
        self.active_plan: Plan | None = None
        self._autosaved: tuple[str, int] | None = None  # (sessão, meios-lances) do último PGN automático
        self.last_autosave: Path | None = None
        try:
            self.store: SessionStore | None = SessionStore()
        except Exception:
            log.exception("SQLite indisponível; histórico desativado")
            self.store = None

    def set_plan(self, plan: Plan | None) -> None:
        self.active_plan = plan
        self.planChanged.emit(plan)

    @property
    def running(self) -> bool:
        return self.controller is not None and self.controller.running

    def start(
        self,
        capture: ThreadedCapture,
        mode: SessionMode,
        source: str,
        executor: ActionExecutor | None = None,
        agent_color: chess.Color = chess.WHITE,
        corners: BoardCorners | None = None,
        orientation: Orientation | None = None,
        my_color: chess.Color | None = None,
        move_policy: MovePolicy | None = None,
        my_color_is_bottom: bool = False,
        manual_choice: bool = False,
    ) -> SessionController:
        if self.running:
            self.stop()
        if self.services.recognizer is None:
            raise RuntimeError(f"Classificador indisponível: {self.services.model_error}")
        s = self.services.settings
        record_dir = None
        self.session_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        if s.record_frames:
            record_dir = app_data_dir() / "recordings" / self.session_id
        cfg = ControllerConfig(
            stable_frames=s.stable_frames,
            profile=self.services.profile(),
            record_dir=record_dir,
            move_policy=move_policy if mode == SessionMode.SANDBOX_AUTOPLAY else None,
            manual_choice=manual_choice and mode == SessionMode.SANDBOX_AUTOPLAY,
        )
        self.engine = self.services.make_engine()
        ctrl = SessionController(self.services.recognizer, self.engine, executor, cfg)
        ctrl.add_listener(self.bridge.listener)
        self.controller = ctrl
        self.source = source
        self.started_at = time.time()
        self.paused = False
        try:
            ctrl.start(capture, mode, agent_color, corners, orientation, my_color, my_color_is_bottom)
        except Exception:
            self._close_engine_async()
            self.controller = None
            raise
        if self.engine is None:
            self.bridge.message.emit(
                "warning", "Stockfish não encontrado: apenas reconhecimento (sem recomendações)"
            )
        self.runningChanged.emit(True, False)
        return ctrl

    def pause(self) -> None:
        if self.controller is not None and self.running:
            self.controller.pause()
            self.paused = True
            self.runningChanged.emit(True, True)

    def resume(self) -> None:
        if self.controller is not None and self.running:
            self.controller.resume()
            self.paused = False
            self.runningChanged.emit(True, False)

    def stop(self) -> None:
        ctrl = self.controller
        if ctrl is not None:
            ctrl.stop(timeout=1.0)
            self._persist(ctrl)
            self.autosave_pgn()
        self._close_engine_async()
        self.paused = False
        self.runningChanged.emit(False, False)

    def _close_engine_async(self) -> None:
        eng, self.engine = self.engine, None
        if eng is not None:
            threading.Thread(target=eng.close, name="argus-engine-close", daemon=True).start()

    def current_pgn(self) -> str:
        ctrl = self.controller
        if ctrl is None:
            return ""
        board = ctrl.tracker.board
        if board is None:
            return ""
        pos = ctrl.tracker.position()
        return board_to_pgn(
            board,
            session_id=self.session_id,
            source=f"ARGUS {ctrl.mode.value}",
            analyses=ctrl.analysis_history,
            reviews=ctrl.reviews,
            metadata_verified=pos.metadata_verified if pos else False,
        )

    def autosave_pgn(self) -> Path | None:
        """Salva o PGN da sessão do Monitor em ``app_data_dir()/pgn/AAAA-MM-DD_HHMMSS.pgn``.

        Chamado no fim da partida e ao parar uma sessão com lances (``settings.extra["autosave_pgn"]``,
        ligado por padrão). Não repete o mesmo conteúdo (mesma sessão e mesmo número de lances).
        """
        if not self.services.settings.extra.get("autosave_pgn", True):
            return None
        ctrl = self.controller
        if ctrl is None or ctrl.mode != SessionMode.OBSERVE:
            return None
        board = ctrl.tracker.board
        if board is None or not board.move_stack:
            return None
        key = (self.session_id, len(board.move_stack))
        if key == self._autosaved:
            return None
        try:
            pgn = self.current_pgn()
            if not pgn:
                return None
            folder = app_data_dir() / "pgn"
            folder.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d_%H%M%S")
            path = folder / f"{stamp}.pgn"
            n = 2
            while path.exists():  # duas partidas no mesmo segundo
                path = folder / f"{stamp}-{n}.pgn"
                n += 1
            path.write_text(pgn + "\n", encoding="utf-8")
        except OSError:
            log.exception("Falha ao salvar o PGN automaticamente")
            return None
        self._autosaved = key
        self.last_autosave = path
        self.bridge.message.emit("info", f"PGN salvo automaticamente em {path}")
        return path

    def _persist(self, ctrl: SessionController) -> None:
        if self.store is None:
            return
        try:
            board = ctrl.tracker.board
            m = ctrl.metrics()
            self.store.save(
                SessionRecord(
                    id=self.session_id,
                    started_at=self.started_at,
                    ended_at=time.time(),
                    mode=ctrl.mode.value,
                    source=self.source,
                    pgn=self.current_pgn(),
                    plies=len(board.move_stack) if board else 0,
                    incidents=dict(ctrl.incidents),
                    metrics={
                        "recognition_ms_p50": m.recognition_ms_p50,
                        "decision_ms_p50": m.decision_ms_p50,
                        "verified_moves": float(ctrl.verified_moves),
                    },
                )
            )
        except Exception:
            log.exception("Falha ao salvar sessão")
        self._learn_from_observed_game(ctrl)

    def _learn_from_observed_game(self, ctrl: SessionController) -> None:
        """Monitor com a sua cor definida: seus erros viram exercícios e o Rival aprende seus lances."""
        board = ctrl.tracker.board
        if ctrl.mode != SessionMode.OBSERVE or ctrl.my_color is None or board is None or not board.move_stack:
            return
        try:
            from argus.storage.observation_store import ObservationStore
            from argus.storage.progress import ProgressStore

            progress = ProgressStore()
            ObservationStore()  # antes de gravar os lances do Rival: a migração única não os copia de novo
            reviews = dict(ctrl.reviews)
            n = progress.add_puzzles_from_game(
                board, reviews, dict(ctrl.analysis_history), ctrl.my_color, "Monitor"
            )
            progress.record_human_moves(board, ctrl.my_color, reviews)
            if n:
                self.bridge.message.emit("info", f"{n} exercício(s) dos seus erros em Jogar & Treinar")
        except Exception:
            log.exception("Falha ao registrar exercícios")
        self._observe_players(board, ctrl.my_color, dict(ctrl.reviews))

    def _observe_players(
        self, board: chess.Board, my_color: chess.Color, reviews: dict[int, MoveReview]
    ) -> None:
        """Aprendizado por observação: guarda a partida para os DOIS jogadores (você e o adversário,
        pelo nome digitado no Monitor) e estuda em segundo plano. O que se aprende só é usado no
        Laboratório (espelhos) e nos treinos — nunca como dica durante a partida."""
        extra = self.services.settings.extra
        if not extra.get("observe_learn", True):
            return
        try:
            from argus.chess.observation import OPPONENTS, YOU
            from argus.storage.observation_store import ObservationStore

            store = ObservationStore()
            opponent = str(extra.get("observe_opponent", "")).strip() or OPPONENTS
            added = store.add_game(board, my_color, YOU, "Monitor", reviews, opponent=opponent)
            added_opp = store.add_game(board, not my_color, opponent, "Monitor", reviews, opponent=YOU)
            if added is None and added_opp is None:
                return
            self.bridge.message.emit(
                "info", f"Aprendendo com a partida: você e {opponent} (veja a página Aprendizado)"
            )
            if extra.get("observe_auto_study", True):
                from argus.ui.study_service import study_service

                study_service(self.services.settings).start()
        except Exception:
            log.exception("Falha ao registrar a partida observada")
