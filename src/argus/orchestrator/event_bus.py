"""Eventos tipados emitidos pelo controlador. A UI assina via adaptador Qt (sinais enfileirados)."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import chess

from argus.chess.coach import MoveReview
from argus.chess.game_tracker import TrackerEvent
from argus.domain.types import (
    AppState,
    BoardObservation,
    CapturedFrame,
    ChessPosition,
    EngineAnalysis,
    Orientation,
)
from argus.execution.base import ExecutionResult

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class MetricsSnapshot:
    capture_fps: float
    target_fps: float
    capture_ms_p50: float
    capture_ms_p95: float
    frames_captured: int
    frames_dropped: int
    recognitions: int
    recognition_ms_p50: float
    recognition_ms_p95: float
    inference_ms_p50: float
    reconcile_ms_p50: float
    engine_ms_p50: float
    decision_ms_p50: float  # frame estável -> análise final disponível
    cpu_percent: float
    rss_mb: float
    backend: str
    errors: int
    incidents: dict[str, int]


class ControllerListener:
    """Base com métodos vazios; sobrescreva o que precisar. Chamados de threads de trabalho."""

    def on_state(self, old: AppState, new: AppState, reason: str) -> None: ...
    def on_frame(self, frame: CapturedFrame) -> None: ...
    def on_observation(self, obs: BoardObservation) -> None: ...
    def on_tracker(self, event: TrackerEvent) -> None: ...
    def on_position(self, position: ChessPosition) -> None: ...
    def on_analysis(self, analysis: EngineAnalysis) -> None: ...
    def on_execution(self, result: ExecutionResult) -> None: ...
    def on_metrics(self, metrics: MetricsSnapshot) -> None: ...
    def on_needs_metadata(self, obs: BoardObservation) -> None: ...
    def on_move_review(self, review: MoveReview) -> None: ...
    def on_orientation(self, orientation: Orientation, my_color: chess.Color | None) -> None: ...
    def on_message(self, level: str, text: str) -> None: ...


class ListenerFanout(ControllerListener):
    """Repasse para vários ouvintes; uma exceção em um ouvinte nunca derruba o pipeline."""

    def __init__(self) -> None:
        self.listeners: list[ControllerListener] = []

    def add(self, listener: ControllerListener) -> None:
        self.listeners.append(listener)

    def _call(self, name: str, *args: object) -> None:
        for listener in list(self.listeners):
            try:
                getattr(listener, name)(*args)
            except Exception:
                log.exception("Ouvinte %s.%s falhou", type(listener).__name__, name)

    def on_state(self, old: AppState, new: AppState, reason: str) -> None:
        self._call("on_state", old, new, reason)

    def on_frame(self, frame: CapturedFrame) -> None:
        self._call("on_frame", frame)

    def on_observation(self, obs: BoardObservation) -> None:
        self._call("on_observation", obs)

    def on_tracker(self, event: TrackerEvent) -> None:
        self._call("on_tracker", event)

    def on_position(self, position: ChessPosition) -> None:
        self._call("on_position", position)

    def on_analysis(self, analysis: EngineAnalysis) -> None:
        self._call("on_analysis", analysis)

    def on_execution(self, result: ExecutionResult) -> None:
        self._call("on_execution", result)

    def on_metrics(self, metrics: MetricsSnapshot) -> None:
        self._call("on_metrics", metrics)

    def on_needs_metadata(self, obs: BoardObservation) -> None:
        self._call("on_needs_metadata", obs)

    def on_orientation(self, orientation: Orientation, my_color: chess.Color | None) -> None:
        self._call("on_orientation", orientation, my_color)

    def on_message(self, level: str, text: str) -> None:
        self._call("on_message", level, text)

    def on_move_review(self, review: MoveReview) -> None:
        self._call("on_move_review", review)
