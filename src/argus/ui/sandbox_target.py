"""Alvo de execução Qt: cliques SINTÉTICOS (QMouseEvent) no ``ChessBoardWidget`` do laboratório.

Os eventos são entregues apenas ao widget do próprio app via ``QApplication.sendEvent``:
o cursor do sistema não se move e nenhuma outra janela recebe entrada.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QThread, Signal, Slot
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from argus.execution.local_sandbox import AuthorizedSandboxTarget
from argus.sandbox.game import ClickOutcome
from argus.ui.components.chess_board_widget import ChessBoardWidget


class _Clicker(QObject):
    request = Signal(object)

    def __init__(self, widget: ChessBoardWidget) -> None:
        super().__init__()
        self.widget = widget
        self.request.connect(self._perform, Qt.ConnectionType.QueuedConnection)

    @Slot(object)
    def _perform(self, job: dict) -> None:
        out: list[ClickOutcome] = []
        try:
            for sq in job["squares"]:
                abort = job["abort"]
                if abort is not None and abort():
                    break
                out.append(click_widget_square(self.widget, sq))
        finally:
            job["result"] = out
            job["done"].set()


def click_widget_square(widget: ChessBoardWidget, square: int) -> ClickOutcome:
    pos = widget.square_center(square)
    gpos = QPointF(widget.mapToGlobal(pos.toPoint()))
    widget.last_click_outcome = None
    widget.agent_click_in_progress = True
    try:
        for etype in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
            buttons = (
                Qt.MouseButton.LeftButton
                if etype == QEvent.Type.MouseButtonPress
                else Qt.MouseButton.NoButton
            )
            ev = QMouseEvent(
                etype, pos, gpos, Qt.MouseButton.LeftButton, buttons, Qt.KeyboardModifier.NoModifier
            )
            QApplication.sendEvent(widget, ev)
    finally:
        widget.agent_click_in_progress = False
    return widget.last_click_outcome or ClickOutcome.IGNORED


class QtSandboxTarget(AuthorizedSandboxTarget):
    def __init__(self, widget: ChessBoardWidget) -> None:
        if widget.model is None:
            raise ValueError("Widget do laboratório sem modelo")
        self.widget = widget
        self.model = widget.model
        self._clicker = _Clicker(widget)

    def click_squares(
        self, squares: list[int], abort: Callable[[], bool] | None = None, timeout: float = 2.0
    ) -> list[ClickOutcome]:
        if QThread.currentThread() is self._clicker.thread():
            out: list[ClickOutcome] = []
            for sq in squares:
                if abort is not None and abort():
                    break
                out.append(click_widget_square(self.widget, sq))
            return out
        job: dict = {"squares": list(squares), "abort": abort, "done": threading.Event(), "result": []}
        self._clicker.request.emit(job)
        if not job["done"].wait(timeout):
            return []
        return list(job["result"])
