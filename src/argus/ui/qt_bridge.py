"""Ponte thread-safe entre o ``SessionController`` (threads de trabalho) e a UI (thread Qt).

Sinais emitidos de outras threads chegam aos slots da UI via conexão enfileirada.
Frames de preview são limitados para não inundar o event loop.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QObject, Signal

from argus.chess.coach import MoveReview
from argus.chess.game_tracker import TrackerEvent
from argus.domain.types import AppState, BoardObservation, CapturedFrame, ChessPosition, EngineAnalysis
from argus.execution.base import ExecutionResult
from argus.orchestrator.event_bus import ControllerListener, MetricsSnapshot


class QtControllerBridge(QObject):
    state = Signal(str, str, str)
    frame = Signal(object)
    observation = Signal(object)
    tracker = Signal(object)
    position = Signal(object)
    analysis = Signal(object)
    execution = Signal(object)
    metrics = Signal(object)
    needsMetadata = Signal(object)
    message = Signal(str, str)
    moveReview = Signal(object)
    orientation = Signal(object, object)  # Orientation, cor do usuário (ou None)

    def __init__(self, max_preview_fps: float = 15.0) -> None:
        super().__init__()
        self._min_dt = 1.0 / max_preview_fps
        self._last_frame = 0.0
        bridge = self

        class _L(ControllerListener):
            def on_state(self, old: AppState, new: AppState, reason: str) -> None:
                bridge.state.emit(str(old), str(new), reason)

            def on_frame(self, frame: CapturedFrame) -> None:
                now = time.monotonic()
                if now - bridge._last_frame >= bridge._min_dt:
                    bridge._last_frame = now
                    bridge.frame.emit(frame)

            def on_observation(self, obs: BoardObservation) -> None:
                bridge.observation.emit(obs)

            def on_tracker(self, event: TrackerEvent) -> None:
                bridge.tracker.emit(event)

            def on_position(self, position: ChessPosition) -> None:
                bridge.position.emit(position)

            def on_analysis(self, analysis: EngineAnalysis) -> None:
                bridge.analysis.emit(analysis)

            def on_execution(self, result: ExecutionResult) -> None:
                bridge.execution.emit(result)

            def on_metrics(self, metrics: MetricsSnapshot) -> None:
                bridge.metrics.emit(metrics)

            def on_needs_metadata(self, obs: BoardObservation) -> None:
                bridge.needsMetadata.emit(obs)

            def on_message(self, level: str, text: str) -> None:
                bridge.message.emit(level, text)

            def on_move_review(self, review: MoveReview) -> None:
                bridge.moveReview.emit(review)

            def on_orientation(self, orientation: object, my_color: object) -> None:
                bridge.orientation.emit(orientation, my_color)

        self.listener = _L()
