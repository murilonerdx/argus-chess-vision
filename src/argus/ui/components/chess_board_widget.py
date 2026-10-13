"""``ChessBoardWidget``: tabuleiro desenhado com QPainter + SVG.

Modos:
* interativo (``set_model``): tabuleiro do laboratório; cliques do usuário ou sintéticos
  do executor passam pela MESMA lógica (``SandboxBoardModel.click``);
* exibição (``set_position``): posição reconstruída, com sobreposição opcional de
  confiança por casa (``BoardCellConfidence``) e edição por clique.
"""

from __future__ import annotations

import chess
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from argus.domain.types import Orientation
from argus.sandbox.game import ClickOutcome, SandboxBoardModel
from argus.sandbox.render import THEMES, _piece_renderers, paint_board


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
        self.arrow: tuple[int, int] | None = None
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
        self.board = board.copy(stack=False)
        if orientation is not None:
            self.orientation = orientation
        self.confidences = confidences
        self.highlights = (last_move.from_square, last_move.to_square) if last_move else ()
        self.update()

    def set_arrow(self, move: chess.Move | None) -> None:
        self.arrow = (move.from_square, move.to_square) if move else None
        self.update()

    # ------------------------------------------------------------- geometria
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
            paint_board(p, rect, self.board, self.orientation, theme, highlights=self.highlights,
                        coordinates=self.coordinates)  # fmt: skip
            if self.show_confidence and self.confidences is not None:
                self._paint_confidence(p, rect)
        if self.arrow is not None:
            self._paint_arrow(p, rect)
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

    def _paint_arrow(self, p: QPainter, rect: QRectF) -> None:
        assert self.arrow is not None
        a = self.square_center(self.arrow[0])
        b = self.square_center(self.arrow[1])
        sq = rect.width() / 8
        pen = QPen(QColor(43, 212, 196, 200), sq * 0.16, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(pen)
        p.drawLine(a, b)
        p.setBrush(QColor(43, 212, 196, 200))
        p.drawEllipse(b, sq * 0.14, sq * 0.14)
