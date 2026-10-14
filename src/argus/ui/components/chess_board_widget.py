"""``ChessBoardWidget``: tabuleiro desenhado com QPainter + SVG.

Modos:
* interativo (``set_model``): tabuleiro do laboratório; cliques do usuário ou sintéticos
  do executor passam pela MESMA lógica (``SandboxBoardModel.click``);
* exibição (``set_position``): posição reconstruída, com sobreposição opcional de
  confiança por casa (``BoardCellConfidence``) e edição por clique.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

import chess
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from argus.domain.types import Orientation
from argus.sandbox.game import ClickOutcome, SandboxBoardModel
from argus.sandbox.render import THEMES, _piece_renderers, paint_board

ACCENT = "#2bd4c4"


@dataclass(frozen=True)
class BoardArrow:
    from_square: int
    to_square: int
    color: str = ACCENT
    label: str = ""  # ex.: "62%" desenhado perto da ponta
    emphasis: bool = True  # False = seta fina/translúcida (opções secundárias)


class ChessBoardWidget(QWidget):
    squareClicked = Signal(int)
    moveMade = Signal()

    def __init__(self, parent: QWidget | None = None, theme: str = "brown") -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(240, 240)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.theme = theme
        self.model: SandboxBoardModel | None = None
        self.board = chess.Board()
        self.orientation = Orientation.WHITE_BOTTOM
        self.confidences: list[float] | None = None  # 64, ordem a1..h8
        self.highlights: tuple[int, ...] = ()
        self.arrows: list[BoardArrow] = []
        # animação do último lance (somente no modo exibição; o tabuleiro do laboratório não anima
        # porque é observado pela visão)
        self.animate = False
        self.anim_ms = 180
        self._anim: tuple[chess.Piece, int, int, float] | None = None
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._anim_tick)
        self.show_confidence = False
        self.coordinates = False
        self.last_click_outcome: ClickOutcome | None = None
        self.agent_click_in_progress = False  # definido pelo QtSandboxTarget durante cliques sintéticos
        self._focus_square = chess.E2

    def sizeHint(self) -> QSize:
        return QSize(480, 480)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        return w

    # ------------------------------------------------------------------ dados
    def set_model(self, model: SandboxBoardModel | None) -> None:
        self.model = model
        if model is not None:
            self.orientation = model.orientation
        self.update()

    def set_position(
        self,
        board: chess.Board,
        orientation: Orientation | None = None,
        confidences: list[float] | None = None,
        last_move: chess.Move | None = None,
    ) -> None:
        prev = self.board
        self.board = board.copy(stack=False)
        if orientation is not None:
            self.orientation = orientation
        if self.animate and last_move is not None:
            piece = self.board.piece_at(last_move.to_square)
            moved = prev.piece_at(last_move.from_square)
            if piece is not None and moved is not None and prev.board_fen() != self.board.board_fen():
                self._anim = (piece, last_move.from_square, last_move.to_square, time.monotonic())
                self._anim_timer.start()
        self.confidences = confidences
        self.highlights = (last_move.from_square, last_move.to_square) if last_move else ()
        self.update()

    @property
    def arrow(self) -> tuple[int, int] | None:
        """Seta principal (a destacada; senão a primeira)."""
        if not self.arrows:
            return None
        main = next((a for a in self.arrows if a.emphasis), self.arrows[0])
        return (main.from_square, main.to_square)

    def set_arrow(self, move: chess.Move | None) -> None:
        self.set_arrows([BoardArrow(move.from_square, move.to_square)] if move else [])

    def set_arrows(self, arrows: list[BoardArrow]) -> None:
        self.arrows = list(arrows)
        self.update()

    # ------------------------------------------------------------- geometria
    def _anim_tick(self) -> None:
        if self._anim is None or (time.monotonic() - self._anim[3]) * 1000 >= self.anim_ms:
            self._anim = None
            self._anim_timer.stop()
        self.update()

    def board_rect(self) -> QRectF:
        side = float(min(self.width(), self.height()))
        return QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)

    def square_center(self, square: int) -> QPointF:
        r = self.board_rect()
        sq = r.width() / 8
        f, rank = chess.square_file(square), chess.square_rank(square)
        col, row = (f, 7 - rank) if self.orientation == Orientation.WHITE_BOTTOM else (7 - f, rank)
        return QPointF(r.x() + (col + 0.5) * sq, r.y() + (row + 0.5) * sq)

    def square_at(self, pos: QPointF) -> int | None:
        r = self.board_rect()
        if not r.contains(pos):
            return None
        sq = r.width() / 8
        col = min(7, int((pos.x() - r.x()) // sq))
        row = min(7, int((pos.y() - r.y()) // sq))
        if self.orientation == Orientation.WHITE_BOTTOM:
            return chess.square(col, 7 - row)
        return chess.square(7 - col, row)

    # ---------------------------------------------------------------- eventos
    def mousePressEvent(self, e: QMouseEvent) -> None:
        if e.button() != Qt.MouseButton.LeftButton:
            return
        sq = self.square_at(e.position())
        if sq is None:
            return
        self._focus_square = sq
        self._handle_square(sq, synthetic=self.agent_click_in_progress)

    def _handle_square(self, sq: int, synthetic: bool) -> None:
        if self.model is not None:
            outcome = self.model.click(sq, by_agent=synthetic)
            self.last_click_outcome = outcome
            if outcome == ClickOutcome.MOVED:
                self.moveMade.emit()
            self.update()
        else:
            self.squareClicked.emit(sq)

    def keyPressEvent(self, e: QKeyEvent) -> None:
        """Navegação por teclado: setas movem o foco, Enter/Espaço clica a casa focada."""
        f, r = chess.square_file(self._focus_square), chess.square_rank(self._focus_square)
        sign = 1 if self.orientation == Orientation.WHITE_BOTTOM else -1
        key = e.key()
        if key == Qt.Key.Key_Left:
            f = max(0, min(7, f - sign))
        elif key == Qt.Key.Key_Right:
            f = max(0, min(7, f + sign))
        elif key == Qt.Key.Key_Up:
            r = max(0, min(7, r + sign))
        elif key == Qt.Key.Key_Down:
            r = max(0, min(7, r - sign))
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._handle_square(self._focus_square, synthetic=False)
            return
        else:
            super().keyPressEvent(e)
            return
        self._focus_square = chess.square(f, r)
        self.update()

    # ---------------------------------------------------------------- pintura
    def paintEvent(self, _e: object) -> None:
        p = QPainter(self)
        rect = self.board_rect()
        theme = THEMES.get(self.theme, THEMES["brown"])
        if self.model is not None:
            board, last, _ = self.model.game.snapshot()
            hl = (last.from_square, last.to_square) if last else ()
            hidden = self.model.promotion[0] if self.model.promotion else None
            paint_board(p, rect, board, self.orientation, theme, highlights=hl, selected=self.model.selected,
                        hidden_square=hidden, coordinates=self.coordinates)  # fmt: skip
            if self.model.promotion is not None:
                self._paint_promotion(p, rect, board.turn)
        else:
            anim = self._anim
            paint_board(p, rect, self.board, self.orientation, theme, highlights=self.highlights,
                        coordinates=self.coordinates, hidden_square=anim[2] if anim else None)  # fmt: skip
            if anim is not None:
                piece, frm, to, t0 = anim
                k = min(1.0, (time.monotonic() - t0) * 1000 / self.anim_ms)
                k = 1 - (1 - k) ** 3  # desacelera no fim
                a, b = self.square_center(frm), self.square_center(to)
                c = QPointF(a.x() + (b.x() - a.x()) * k, a.y() + (b.y() - a.y()) * k)
                sq = rect.width() / 8
                _piece_renderers("cburnett")[piece.symbol()].render(
                    p, QRectF(c.x() - sq / 2, c.y() - sq / 2, sq, sq)
                )
            if self.show_confidence and self.confidences is not None:
                self._paint_confidence(p, rect)
        if self.arrows:
            # secundárias primeiro; a destacada fica por cima
            for arrow in sorted(self.arrows, key=lambda a: a.emphasis):
                self._paint_arrow(p, rect, arrow)
        if self.hasFocus():
            sq = rect.width() / 8
            c = self.square_center(self._focus_square)
            p.setPen(QPen(QColor("#2bd4c4"), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(c.x() - sq / 2 + 1, c.y() - sq / 2 + 1, sq - 2, sq - 2))
        p.end()

    def _paint_promotion(self, p: QPainter, rect: QRectF, color: chess.Color) -> None:
        assert self.model is not None
        sq = rect.width() / 8
        renderers = _piece_renderers("cburnett")
        for square, pt in self.model.promotion_squares():
            c = self.square_center(square)
            cell = QRectF(c.x() - sq / 2, c.y() - sq / 2, sq, sq)
            p.fillRect(cell, QColor(250, 250, 250, 235))
            p.setPen(QPen(QColor("#2bd4c4"), 2))
            p.drawRect(cell.adjusted(1, 1, -1, -1))
            renderers[chess.Piece(pt, color).symbol()].render(p, cell.adjusted(4, 4, -4, -4))

    def _paint_confidence(self, p: QPainter, rect: QRectF) -> None:
        assert self.confidences is not None
        sq = rect.width() / 8
        font = QFont()
        font.setPixelSize(max(8, int(sq * 0.2)))
        p.setFont(font)
        for s, conf in enumerate(self.confidences):
            c = self.square_center(s)
            cell = QRectF(c.x() - sq / 2, c.y() - sq / 2, sq, sq)
            if conf < 0.7:
                p.fillRect(cell, QColor(240, 86, 79, 110))
            bar = QRectF(cell.x() + 2, cell.bottom() - 5, (sq - 4) * conf, 3)
            color = (
                QColor("#3fb950") if conf >= 0.9 else QColor("#e6b450") if conf >= 0.7 else QColor("#f0564f")
            )
            p.fillRect(bar, color)
            if conf < 0.9:
                p.setPen(QColor(0, 0, 0, 200))
                p.drawText(cell.adjusted(2, 1, -2, -6), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop,
                           f"{conf * 100:.0f}")  # fmt: skip

    def _paint_arrow(self, p: QPainter, rect: QRectF, arrow: BoardArrow) -> None:
        a = self.square_center(arrow.from_square)
        b = self.square_center(arrow.to_square)
        sq = rect.width() / 8
        color = QColor(arrow.color)
        color.setAlpha(215 if arrow.emphasis else 150)
        width = sq * (0.17 if arrow.emphasis else 0.1)
        dx, dy = b.x() - a.x(), b.y() - a.y()
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        head = sq * (0.42 if arrow.emphasis else 0.32)
        base = QPointF(b.x() - ux * head, b.y() - uy * head)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(a, base)
        nx, ny = -uy, ux
        half = head * 0.6
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPolygon(
            QPolygonF(
                [
                    b,
                    QPointF(base.x() + nx * half, base.y() + ny * half),
                    QPointF(base.x() - nx * half, base.y() - ny * half),
                ]
            )
        )
        if arrow.label:
            font = QFont()
            font.setPixelSize(max(9, int(sq * 0.2)))
            font.setBold(True)
            p.setFont(font)
            w = p.fontMetrics().horizontalAdvance(arrow.label) + 8
            h = p.fontMetrics().height() + 2
            mid = QPointF(base.x() - ux * sq * 0.25, base.y() - uy * sq * 0.25)
            box = QRectF(mid.x() - w / 2, mid.y() - h / 2, w, h)
            bg = QColor(arrow.color)
            bg.setAlpha(235)
            p.setBrush(bg)
            p.drawRoundedRect(box, 4, 4)
            p.setPen(QColor("#0b0f14"))
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, arrow.label)
