"""Gráfico de avaliação por lance (sua perspectiva) com marcações de plano e de desvio."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

CLIP_CP = 500  # o gráfico satura em ±5 peões (mates aparecem no limite)
MIN_SCALE_CP = 150  # escala mínima: ±1,5 peão (diferenças pequenas continuam visíveis)


@dataclass(frozen=True)
class ChartMarker:
    ply: int
    color: str
    label: str


class EvalChart(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(140)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.points: list[tuple[int, int]] = []  # (ply, cp) na sua perspectiva
        self.promised: tuple[int, int] | None = None  # (ply inicial, cp prometido)
        self.markers: list[ChartMarker] = []
        self.caption = ""

    def set_data(
        self,
        points: list[tuple[int, int]],
        promised: tuple[int, int] | None = None,
        markers: list[ChartMarker] | None = None,
        caption: str = "",
    ) -> None:
        self.points = sorted(points)
        self.promised = promised
        self.markers = markers or []
        self.caption = caption
        self.update()

    def paintEvent(self, _e: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(28, 8, -8, -18)
        p.fillRect(QRectF(self.rect()), QColor("#11161c"))
        font = QFont()
        font.setPixelSize(10)
        p.setFont(font)
        last_ply = max([pl for pl, _ in self.points] + [m.ply for m in self.markers] + [1])
        first_ply = min([pl for pl, _ in self.points] + [m.ply for m in self.markers] + [0])
        if self.promised is not None:
            first_ply = min(first_ply, self.promised[0])
        span = max(1, last_ply - first_ply)

        def x(ply: float) -> float:
            return r.left() + (ply - first_ply) / span * r.width()

        values = [abs(cp) for _, cp in self.points] + ([abs(self.promised[1])] if self.promised else [])
        scale = max(MIN_SCALE_CP, min(CLIP_CP, max(values, default=0) * 1.15))

        def y(cp: float) -> float:
            v = max(-scale, min(scale, cp))
            return r.center().y() - v / scale * r.height() / 2

        def fmt(v: float) -> str:
            sign = "+" if v > 0 else "−" if v < 0 else ""
            return sign + f"{abs(v) / 100:.1f}".replace(".", ",")

        # grade: 0, ±metade e ±escala (escala automática entre ±1,5 e ±5 peões)
        for v in (scale, scale / 2, 0.0, -scale / 2, -scale):
            lab = fmt(v)
            p.setPen(QPen(QColor("#2a333e" if v else "#56616e"), 1))
            p.drawLine(QPointF(r.left(), y(v)), QPointF(r.right(), y(v)))
            p.setPen(QColor("#8b97a5"))
            p.drawText(
                QRectF(0, y(v) - 7, 26, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, lab
            )
        if self.promised is not None:
            pen = QPen(QColor("#f0883e"), 1.5, Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawLine(
                QPointF(x(self.promised[0]), y(self.promised[1])), QPointF(r.right(), y(self.promised[1]))
            )
        for m in self.markers:
            p.setPen(QPen(QColor(m.color), 1.5))
            p.drawLine(QPointF(x(m.ply), r.top()), QPointF(x(m.ply), r.bottom()))
            p.drawText(QPointF(x(m.ply) + 3, r.top() + 10), m.label)
        if self.points:
            path = QPainterPath()
            for i, (pl, cp) in enumerate(self.points):
                pt = QPointF(x(pl), y(cp))
                if i == 0:
                    path.moveTo(pt)
                else:
                    path.lineTo(pt)
            p.setPen(QPen(QColor("#2bd4c4"), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            p.setBrush(QColor("#2bd4c4"))
            for pl, cp in self.points:
                p.drawEllipse(QPointF(x(pl), y(cp)), 2.2, 2.2)
        p.setPen(QColor("#8b97a5"))
        text = self.caption or ("sem avaliações ainda" if not self.points else "")
        p.drawText(QRectF(r.left(), r.bottom() + 2, r.width(), 16), Qt.AlignmentFlag.AlignLeft, text)
        p.end()
