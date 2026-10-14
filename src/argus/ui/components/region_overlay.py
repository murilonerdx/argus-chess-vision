"""``RegionSelectionOverlay``: seleção de região por arrastar, com handles, crosshair e coordenadas.

Uma janela transparente por monitor (nenhuma captura de tela é feita para selecionar).
Confirmação: botão "Confirmar e iniciar" junto da seleção, Enter ou duplo clique; cancelar:
botão "Cancelar", Esc ou clique direito. Setas ajustam 1 px (Shift = 10 px, Ctrl =
redimensiona); M seleciona o monitor inteiro; W (Windows) a janela sob o cursor.
O resultado é emitido como ``Region`` em coordenadas FÍSICAS.

Particularidades do Windows tratadas aqui:
* pixels com alfa 0 numa janela translúcida deixam o clique ATRAVESSAR para a janela de baixo;
  o interior da seleção é pintado com alfa 1/255 (invisível) para continuar recebendo o mouse;
* janelas ``Tool`` sem moldura frequentemente não recebem foco de teclado; usamos uma janela
  comum sem moldura, ativamos explicitamente e oferecemos botões (não dependem do teclado).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QScreen,
)
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from argus.capture.monitors import list_monitors
from argus.domain.types import Region
from argus.execution.coordinate_transform import ScreenMapping, build_mapping

HANDLE = 8
ACCENT = QColor("#2bd4c4")


def window_rect_at(px: int, py: int) -> tuple[int, int, int, int] | None:
    """(left, top, right, bottom) físico da janela de topo sob o ponto (somente Windows)."""
    if sys.platform != "win32":
        return None
    assert sys.platform == "win32"
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    own_pid = os.getpid()
    hwnd = user32.GetTopWindow(None)
    GW_HWNDNEXT = 2
    while hwnd:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != own_pid and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            rect = wintypes.RECT()
            # DWMWA_EXTENDED_FRAME_BOUNDS = 9 (sem sombra invisível)
            if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) != 0:
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
            if rect.left <= px < rect.right and rect.top <= py < rect.bottom and rect.right - rect.left > 50:
                return (rect.left, rect.top, rect.right, rect.bottom)
        hwnd = user32.GetWindow(hwnd, GW_HWNDNEXT)
    return None


class _ScreenOverlay(QWidget):
    confirmed = Signal(object)  # Region
    cancelled = Signal()

    def __init__(self, screen: QScreen, mapping: ScreenMapping, initial: QRectF | None = None) -> None:
        super().__init__(None)
        self.mapping = mapping
        self.setWindowFlags(
            Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setGeometry(screen.geometry())
        self.sel: QRectF | None = initial  # coordenadas locais desta janela (lógicas)
        self._drag_mode: str | None = None
        self._drag_origin = QPointF()
        self._sel_origin = QRectF()
        self._mouse = QPointF(-1, -1)
        self.message = ""
        # Barra de ações junto da seleção: funciona só com o mouse, sem depender de foco.
        self.toolbar = QWidget(self)
        self.toolbar.setObjectName("RegionToolbar")
        self.toolbar.setStyleSheet(
            "#RegionToolbar { background: rgba(15,18,22,235); border: 1px solid #2bd4c4; border-radius: 8px; }"
            "QPushButton { padding: 7px 14px; border-radius: 6px; font-weight: 700; font-size: 10pt; }"
            "QPushButton#Confirm { background: #2bd4c4; color: #06201d; border: none; }"
            "QPushButton#Cancel { background: #2a333e; color: #e6edf3; border: 1px solid #3a4552; }"
        )
        bar = QHBoxLayout(self.toolbar)
        bar.setContentsMargins(6, 6, 6, 6)
        bar.setSpacing(6)
        self.confirm_btn = QPushButton("✔ Confirmar e iniciar (Enter)")
        self.confirm_btn.setObjectName("Confirm")
        self.cancel_btn = QPushButton("✖ Cancelar (Esc)")
        self.cancel_btn.setObjectName("Cancel")
        for b in (self.confirm_btn, self.cancel_btn):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # teclas continuam indo para o overlay
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            bar.addWidget(b)
        self.confirm_btn.clicked.connect(self._confirm)
        self.cancel_btn.clicked.connect(self.cancelled.emit)
        self.toolbar.adjustSize()
        self.toolbar.hide()
        self._place_toolbar()

    def grab_focus(self) -> None:
        """Ativa a janela e pega o teclado (Windows pode recusar a 1ª tentativa)."""
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)

    def _place_toolbar(self) -> None:
        if self.sel is None or self._drag_mode is not None or self._region() is None:
            self.toolbar.hide()
            return
        s = self.sel.normalized()
        self.toolbar.adjustSize()
        tw, th = self.toolbar.width(), self.toolbar.height()
        x = int(min(max(4.0, s.right() - tw), self.width() - tw - 4))
        y = int(s.bottom() + 10)
        if y + th > self.height() - 4:  # sem espaço abaixo: acima da seleção ou dentro dela
            y = int(s.top() - th - 30) if s.top() - th - 30 > 4 else int(s.bottom() - th - 10)
        self.toolbar.move(x, y)
        self.toolbar.show()
        self.toolbar.raise_()

    # ------------------------------------------------------------ utilidades
    def _region(self) -> Region | None:
        if self.sel is None or self.sel.width() < 8 or self.sel.height() < 8:
            return None
        g = self.geometry()
        s = self.sel.normalized()
        return self.mapping.logical_rect_to_region(g.x() + s.x(), g.y() + s.y(), s.width(), s.height())

    def _handles(self) -> dict[str, QRectF]:
        if self.sel is None:
            return {}
        s = self.sel.normalized()
        pts = {
            "tl": s.topLeft(), "tr": s.topRight(), "bl": s.bottomLeft(), "br": s.bottomRight(),
            "t": QPointF(s.center().x(), s.top()), "b": QPointF(s.center().x(), s.bottom()),
            "l": QPointF(s.left(), s.center().y()), "r": QPointF(s.right(), s.center().y()),
        }  # fmt: skip
        return {k: QRectF(p.x() - HANDLE, p.y() - HANDLE, 2 * HANDLE, 2 * HANDLE) for k, p in pts.items()}

    def _hit(self, pos: QPointF) -> str | None:
        for k, r in self._handles().items():
            if r.contains(pos):
                return k
        if self.sel is not None and self.sel.normalized().contains(pos):
            return "move"
        return None

    # --------------------------------------------------------------- eventos
    def mousePressEvent(self, e: QMouseEvent) -> None:
        if not self.hasFocus():
            self.grab_focus()
        if e.button() == Qt.MouseButton.RightButton:
            self.cancelled.emit()
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position()
        hit = self._hit(pos)
        self._drag_origin = pos
        if hit is None:
            self.sel = QRectF(pos, pos)
            self._drag_mode = "br"
        else:
            self._drag_mode = hit
        self._sel_origin = QRectF(self.sel) if self.sel is not None else QRectF()
        self.toolbar.hide()
        self.update()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        pos = e.position()
        self._mouse = pos
        if self._drag_mode and self.sel is not None:
            d = pos - self._drag_origin
            s = QRectF(self._sel_origin)
            m = self._drag_mode
            if m == "move":
                s.translate(d)
                s.moveLeft(min(max(0, s.left()), self.width() - s.width()))
                s.moveTop(min(max(0, s.top()), self.height() - s.height()))
            else:
                if "l" in m:
                    s.setLeft(s.left() + d.x())
                if "r" in m:
                    s.setRight(s.right() + d.x())
                if "t" in m:
                    s.setTop(s.top() + d.y())
                if "b" in m:
                    s.setBottom(s.bottom() + d.y())
            self.sel = s
        else:
            hit = self._hit(pos)
            cursors = {
                "move": Qt.CursorShape.SizeAllCursor,
                "tl": Qt.CursorShape.SizeFDiagCursor, "br": Qt.CursorShape.SizeFDiagCursor,
                "tr": Qt.CursorShape.SizeBDiagCursor, "bl": Qt.CursorShape.SizeBDiagCursor,
                "t": Qt.CursorShape.SizeVerCursor, "b": Qt.CursorShape.SizeVerCursor,
                "l": Qt.CursorShape.SizeHorCursor, "r": Qt.CursorShape.SizeHorCursor,
            }  # fmt: skip
            self.setCursor(cursors.get(hit or "", Qt.CursorShape.CrossCursor))
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        self._drag_mode = None
        if self.sel is not None:
            self.sel = self.sel.normalized()
        self._place_toolbar()
        self.update()

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:
        self._confirm()

    def keyPressEvent(self, e: QKeyEvent) -> None:
        k = e.key()
        mods = e.modifiers()
        if k == Qt.Key.Key_Escape:
            self.cancelled.emit()
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._confirm()
        elif k == Qt.Key.Key_M:
            self.sel = QRectF(0, 0, self.width(), self.height())
        elif k == Qt.Key.Key_W:
            g = self.geometry()
            p = QCursor.pos()
            px, py = self.mapping.to_physical_point(p.x(), p.y())
            rect = window_rect_at(px, py)
            if rect is None:
                self.message = "Seleção por janela disponível apenas no Windows"
            else:
                lx0, ly0 = self.mapping.to_logical_point(rect[0], rect[1])
                lx1, ly1 = self.mapping.to_logical_point(rect[2], rect[3])
                self.sel = QRectF(lx0 - g.x(), ly0 - g.y(), lx1 - lx0, ly1 - ly0).intersected(
                    QRectF(0, 0, self.width(), self.height())
                )
        elif self.sel is not None and k in (
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
        ):
            step = (10 if mods & Qt.KeyboardModifier.ShiftModifier else 1) / self.mapping.dpr
            dx = {Qt.Key.Key_Left: -step, Qt.Key.Key_Right: step}.get(Qt.Key(k), 0.0)
            dy = {Qt.Key.Key_Up: -step, Qt.Key.Key_Down: step}.get(Qt.Key(k), 0.0)
            if mods & Qt.KeyboardModifier.ControlModifier:
                self.sel.setWidth(max(8, self.sel.width() + dx))
                self.sel.setHeight(max(8, self.sel.height() + dy))
            else:
                self.sel.translate(dx, dy)
        self._place_toolbar()
        self.update()

    def _confirm(self) -> None:
        region = self._region()
        if region is None:
            self.message = "Selecione uma área de pelo menos 8x8 px"
            self.update()
            return
        self.confirmed.emit(region)

    # ---------------------------------------------------------------- pintura
    def paintEvent(self, _e: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))
        font = QFont()
        font.setPointSize(10)
        p.setFont(font)
        if self.sel is not None:
            s = self.sel.normalized()
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            # Alfa 1/255: visualmente transparente, mas o Windows não deixa o clique atravessar.
            p.fillRect(s, QColor(0, 0, 0, 1))
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            p.setPen(QPen(ACCENT, 2))
            p.drawRect(s)
            p.setBrush(ACCENT)
            for r in self._handles().values():
                p.drawRect(r.adjusted(3, 3, -3, -3))
            region = self._region()
            if region is not None:
                label = (
                    f"{region.width}×{region.height} px  @ ({region.left}, {region.top})  {region.monitor_id}"
                )
                self._label(p, QPointF(s.left(), max(18, s.top() - 8)), label)
        if self._mouse.x() >= 0 and self._drag_mode is None:
            p.setPen(QPen(QColor(255, 255, 255, 90), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(self._mouse.x(), 0), QPointF(self._mouse.x(), self.height()))
            p.drawLine(QPointF(0, self._mouse.y()), QPointF(self.width(), self._mouse.y()))
            g = self.geometry()
            px, py = self.mapping.to_physical_point(g.x() + self._mouse.x(), g.y() + self._mouse.y())
            self._label(p, self._mouse + QPointF(14, 24), f"({px}, {py})")
        help_text = (
            "Arraste sobre o tabuleiro → ✔ Confirmar e iniciar · Esc/clique direito cancela · "
            "M = monitor inteiro · W = janela"
        )
        self._label(p, QPointF(16, 28), help_text)
        if self.message:
            self._label(p, QPointF(16, 54), self.message, QColor("#e6b450"))
        p.end()

    def _label(self, p: QPainter, at: QPointF, text: str, color: QColor | None = None) -> None:
        fm = p.fontMetrics()
        w = fm.horizontalAdvance(text) + 14
        h = fm.height() + 6
        rect = QRectF(at.x(), at.y() - h + 4, w, h)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(15, 18, 22, 220))
        p.drawRoundedRect(rect, 5, 5)
        p.setPen(color or QColor("#e6edf3"))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


class RegionSelectionOverlay:
    """Coordena um overlay por tela; chama ``on_done(Region | None)`` uma única vez."""

    def __init__(self, on_done: Callable[[Region | None], None], initial: Region | None = None) -> None:
        self._on_done = on_done
        self._overlays: list[_ScreenOverlay] = []
        self._finished = False
        monitors = list_monitors()
        for i, screen in enumerate(QGuiApplication.screens()):
            g: QRect = screen.geometry()
            mapping = build_mapping(
                screen.name(), (g.x(), g.y(), g.width(), g.height()), screen.devicePixelRatio(), monitors, i
            )
            init_rect = None
            if initial is not None and initial.monitor_id == mapping.monitor_id:
                x, y, w, h = mapping.region_to_logical_rect(initial)
                init_rect = QRectF(x - g.x(), y - g.y(), w, h)
            ov = _ScreenOverlay(screen, mapping, init_rect)
            ov.confirmed.connect(self._confirmed)
            ov.cancelled.connect(self._cancelled)
            self._overlays.append(ov)

    def show(self) -> None:
        for ov in self._overlays:
            ov.show()
            ov.raise_()
            ov._place_toolbar()
        target = next(
            (ov for ov in self._overlays if ov.geometry().contains(QPoint(QCursor.pos()))),
            self._overlays[0] if self._overlays else None,
        )
        if target is not None:
            target.grab_focus()
            # O Windows às vezes nega o foco na 1ª tentativa (proteção de primeiro plano).
            QTimer.singleShot(0, target, target.grab_focus)
            QTimer.singleShot(200, target, target.grab_focus)

    def _close_all(self) -> None:
        for ov in self._overlays:
            ov.close()
        self._overlays.clear()

    def _confirmed(self, region: Region) -> None:
        if self._finished:
            return
        self._finished = True
        self._close_all()
        self._on_done(region)

    def _cancelled(self) -> None:
        if self._finished:
            return
        self._finished = True
        self._close_all()
        self._on_done(None)
