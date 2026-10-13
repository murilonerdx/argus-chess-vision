"""Componentes reutilizáveis: StatusChip, StartStopControl, RegionPreview, EngineScore,
MoveList, PerformanceTimeline e NotificationToast."""

from __future__ import annotations

import collections

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from argus.domain.types import AppState, BoardCorners, EngineAnalysis
from argus.ui.icons import icon
from argus.ui.styles.theme import DARK, STATE_COLORS, Palette

STATE_LABELS = {
    "idle": "Ocioso",
    "calibrating": "Calibrando",
    "watching": "Observando",
    "recognizing": "Reconhecendo",
    "syncing": "Sincronizando",
    "thinking": "Analisando",
    "proposing": "Propondo",
    "executing-local": "Executando (lab)",
    "verifying": "Verificando",
    "paused": "Pausado",
    "error": "Erro",
    "stopped": "Parado",
}


class StatusChip(QLabel):
    def __init__(self, palette: Palette = DARK, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.palette_ = palette
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumWidth(130)
        self.set_state(AppState.IDLE)

    def set_state(self, state: AppState | str, detail: str = "") -> None:
        key = str(state)
        color = getattr(self.palette_, STATE_COLORS.get(key, "muted"))
        self.setText(f"● {STATE_LABELS.get(key, key)}")
        self.setToolTip(detail or key)
        self.setStyleSheet(
            f"QLabel {{ color: {color}; border: 1px solid {color}; border-radius: 12px; padding: 3px 10px;"
            f" font-weight: 600; background: transparent; }}"
        )


class StartStopControl(QWidget):
    startRequested = Signal()
    pauseRequested = Signal()
    resumeRequested = Signal()
    stopRequested = Signal()

    def __init__(self, parent: QWidget | None = None, start_text: str = "Iniciar") -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.start_btn = QPushButton(icon("play", "#06201d"), start_text)
        self.start_btn.setObjectName("Primary")
        self.pause_btn = QPushButton(icon("pause"), "Pausar")
        self.stop_btn = QPushButton(icon("stop", "white"), "Parar")
        self.stop_btn.setObjectName("Danger")
        for b in (self.start_btn, self.pause_btn, self.stop_btn):
            lay.addWidget(b)
        self._paused = False
        self.start_btn.clicked.connect(self.startRequested)
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.stop_btn.clicked.connect(self.stopRequested)
        self.set_running(False)

    def _toggle_pause(self) -> None:
        if self._paused:
            self.resumeRequested.emit()
        else:
            self.pauseRequested.emit()

    def set_running(self, running: bool, paused: bool = False) -> None:
        self._paused = paused
        self.start_btn.setEnabled(not running)
        self.pause_btn.setEnabled(running)
        self.stop_btn.setEnabled(running)
        self.pause_btn.setText("Retomar" if paused else "Pausar")
        self.pause_btn.setIcon(icon("play" if paused else "pause"))


def rgb_to_qimage(rgb: np.ndarray) -> QImage:
    rgb = np.ascontiguousarray(rgb)
    h, w = rgb.shape[:2]
    img = QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888)
    return img.copy()  # desacopla do buffer numpy


class RegionPreview(QWidget):
    """Preview da captura real; a grade detectada é desenhada AQUI, nunca sobre a tela capturada."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(200, 200)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._img: QImage | None = None
        self.corners: BoardCorners | None = None
        self.caption = "Sem captura"

    def set_frame(self, rgb: np.ndarray, caption: str = "") -> None:
        self._img = rgb_to_qimage(rgb)
        if caption:
            self.caption = caption
        self.update()

    def clear(self) -> None:
        self._img = None
        self.corners = None
        self.update()

    def paintEvent(self, _e: object) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0b0e12"))
        if self._img is None:
            p.setPen(QColor("#8b97a5"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.caption)
            p.end()
            return
        iw, ih = self._img.width(), self._img.height()
        scale = min(self.width() / iw, self.height() / ih)
        tw, th = iw * scale, ih * scale
        target = QRectF((self.width() - tw) / 2, (self.height() - th) / 2, tw, th)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(target, self._img)
        if self.corners is not None:
            c = self.corners
            p.setPen(QPen(QColor(43, 212, 196, 220), 1.5))
            x0 = target.x() + c.x0 * scale
            y0 = target.y() + c.y0 * scale
            sw = (c.x1 - c.x0) * scale / 8
            sh = (c.y1 - c.y0) * scale / 8
            for i in range(9):
                p.drawLine(QPointF(x0 + i * sw, y0), QPointF(x0 + i * sw, y0 + 8 * sh))
                p.drawLine(QPointF(x0, y0 + i * sh), QPointF(x0 + 8 * sw, y0 + i * sh))
        p.setPen(QColor("#e6edf3"))
        p.drawText(self.rect().adjusted(6, 4, -6, -4), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                   f"{iw}×{ih}  {self.caption}")  # fmt: skip
        p.end()


class EvalBar(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(16)
        self.white_share = 0.5

    def set_score(self, cp: int | None, mate: int | None) -> None:
        if mate is not None:
            self.white_share = 1.0 if mate > 0 else 0.0
        elif cp is not None:
            self.white_share = float(1 / (1 + np.exp(-cp / 250)))
        else:
            self.white_share = 0.5
        self.update()

    def paintEvent(self, _e: object) -> None:
        p = QPainter(self)
        h = self.height()
        wh = h * self.white_share
        p.fillRect(QRectF(0, 0, self.width(), h - wh), QColor("#2b2f36"))
        p.fillRect(QRectF(0, h - wh, self.width(), wh), QColor("#e9edf1"))
        p.end()


class EngineScore(QWidget):
    """Avaliação, melhor lance e linhas MultiPV (perspectiva das Brancas)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.bar = EvalBar()
        lay.addWidget(self.bar)
        col = QVBoxLayout()
        self.score = QLabel("—")
        self.score.setObjectName("BigScore")
        self.best = QLabel("Melhor lance: —")
        self.meta = QLabel("")
        self.meta.setObjectName("Muted")
        self.lines = QLabel("")
        self.lines.setObjectName("Mono")
        self.lines.setWordWrap(True)
        self.lines.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        for w in (self.score, self.best, self.meta, self.lines):
            col.addWidget(w)
        col.addStretch(1)
        lay.addLayout(col, 1)

    def clear(self, text: str = "—") -> None:
        self.score.setText(text)
        self.best.setText("Melhor lance: —")
        self.meta.setText("")
        self.lines.setText("")
        self.bar.set_score(None, None)

    def set_analysis(self, a: EngineAnalysis) -> None:
        first = a.lines[0] if a.lines else None
        self.score.setText(a.score_text())
        self.bar.set_score(first.score_cp if first else None, first.mate if first else None)
        best_san = first.san[0] if first and first.san else "—"
        state = "" if a.complete else "  (parcial)"
        self.best.setText(f"Melhor lance: <b>{best_san}</b> ({a.best_move_uci or '—'}){state}")
        self.meta.setText(
            f"prof. {a.depth} · {a.nodes:,} nós · {a.nps:,} nps · {a.time_ms:.0f} ms".replace(",", ".")
        )
        rows = []
        for line in a.lines:
            sc = f"#{line.mate}" if line.mate is not None else f"{(line.score_cp or 0) / 100:+.2f}"
            rows.append(f"{line.multipv}. {sc:>6}  {' '.join(line.san[:8])}")
        self.lines.setText("\n".join(rows))


class MoveList(QListWidget):
    def set_moves(self, sans: list[str], start_fullmove: int = 1, black_first: bool = False) -> None:
        self.clear()
        moves = list(sans)
        n = start_fullmove
        if black_first and moves:
            self.addItem(QListWidgetItem(f"{n}. …  {moves.pop(0)}"))
            n += 1
        for i in range(0, len(moves), 2):
            pair = moves[i : i + 2]
            self.addItem(QListWidgetItem(f"{n}. {pair[0]}  {pair[1] if len(pair) > 1 else ''}"))
            n += 1
        self.scrollToBottom()


class PerformanceTimeline(QWidget):
    """Sparkline leve (redesenhada só quando chega um ponto novo)."""

    def __init__(
        self, label: str, unit: str = "ms", maxlen: int = 120, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.label = label
        self.unit = unit
        self.values: collections.deque[float] = collections.deque(maxlen=maxlen)
        self.setMinimumHeight(48)

    def add(self, v: float) -> None:
        self.values.append(float(v))
        self.update()

    def paintEvent(self, _e: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect().adjusted(2, 16, -2, -2)
        p.setPen(QColor("#8b97a5"))
        last = self.values[-1] if self.values else 0.0
        p.drawText(self.rect().adjusted(4, 0, -4, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                   f"{self.label}: {last:.1f} {self.unit}")  # fmt: skip
        if len(self.values) >= 2:
            vmax = max(max(self.values), 1e-6)
            pts = QPolygonF()
            n = len(self.values)
            for i, v in enumerate(self.values):
                pts.append(QPointF(r.x() + r.width() * i / (n - 1), r.bottom() - r.height() * v / vmax))
            p.setPen(QPen(QColor("#2bd4c4"), 1.5))
            p.drawPolyline(pts)
        p.end()


class NotificationToast(QLabel):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWordWrap(True)
        self.setMaximumWidth(420)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text: str, level: str = "info", ms: int = 3500) -> None:
        color = {"error": "#f0564f", "warning": "#e6b450"}.get(level, "#2bd4c4")
        self.setStyleSheet(
            f"QLabel {{ background: #1d242d; color: #e6edf3; border-left: 4px solid {color};"
            f" border-radius: 6px; padding: 8px 12px; }}"
        )
        self.setText(text)
        self.adjustSize()
        parent = self.parentWidget()
        if parent is not None:
            self.move(parent.width() - self.width() - 20, parent.height() - self.height() - 20)
        self.show()
        self.raise_()
        self._timer.start(ms)
