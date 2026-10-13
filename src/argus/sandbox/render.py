"""Renderização do tabuleiro do laboratório local (peças cburnett SVG, licença multi GPL/BSD/GFDL).

Usado pelo ``ChessBoardWidget`` (pintura na tela) e por testes/benchmarks (imagens
sintéticas idênticas ao que aparece na janela). Requer apenas QtGui + QtSvg.
"""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import chess
import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

from argus.domain.types import Orientation


def assets_dir() -> Path:
    here = Path(__file__).resolve()
    candidates = [here.parents[3] / "assets", here.parents[1] / "_assets"]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.insert(0, Path(meipass) / "assets")
    for c in candidates:
        if (c / "pieces").is_dir():
            return c
    return candidates[0]


@dataclass(frozen=True)
class BoardTheme:
    name: str
    light: str
    dark: str
    highlight: str = "#cdd26a"
    selected: str = "#829769"


THEMES: dict[str, BoardTheme] = {
    "brown": BoardTheme("brown", "#f0d9b5", "#b58863", "#cdd26a99", "#829769"),
    "green": BoardTheme("green", "#eeeed2", "#769656", "#f6f66999", "#baca44"),
    "blue": BoardTheme("blue", "#dee3e6", "#8ca2ad", "#9bc70099", "#7aa0b0"),
    "slate": BoardTheme("slate", "#c8ccd4", "#5c6878", "#4fd1c599", "#3fb8aa"),
}


_tls = threading.local()


def _piece_renderers(piece_set: str) -> dict[str, QSvgRenderer]:
    """Renderizadores SVG por thread (QSvgRenderer é reentrante, não thread-safe)."""
    cache: dict[str, dict[str, QSvgRenderer]] = getattr(_tls, "cache", None) or {}
    _tls.cache = cache
    if piece_set in cache:
        return cache[piece_set]
    folder = assets_dir() / "pieces" / piece_set
    out: dict[str, QSvgRenderer] = {}
    for sym in "KQRBNPkqrbnp":
        name = ("w" if sym.isupper() else "b") + sym.upper()
        path = folder / f"{name}.svg"
        r = QSvgRenderer(str(path))
        if not r.isValid():
            raise FileNotFoundError(f"SVG de peça inválido/ausente: {path}")
        out[sym] = r
    cache[piece_set] = out
    return out


def paint_board(
    painter: QPainter,
    rect: QRectF,
    board: chess.Board,
    orientation: Orientation = Orientation.WHITE_BOTTOM,
    theme: BoardTheme = THEMES["brown"],
    piece_set: str = "cburnett",
    highlights: tuple[int, ...] = (),
    selected: int | None = None,
    hidden_square: int | None = None,
    coordinates: bool = False,
) -> None:
    """Pinta o tabuleiro em ``rect`` (quadrado). Índices de casa no padrão python-chess (a1=0)."""
    size = min(rect.width(), rect.height())
    sq = size / 8
    x0, y0 = rect.x(), rect.y()
    renderers = _piece_renderers(piece_set)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.setPen(Qt.PenStyle.NoPen)
    for s in range(64):
        f, r = chess.square_file(s), chess.square_rank(s)
        col, row = (f, 7 - r) if orientation == Orientation.WHITE_BOTTOM else (7 - f, r)
        cell = QRectF(x0 + col * sq, y0 + row * sq, sq, sq)
        light = (f + r) % 2 == 1
        painter.fillRect(cell, QColor(theme.light if light else theme.dark))
        if s in highlights:
            painter.fillRect(cell, QColor(theme.highlight))
        if selected == s:
            painter.fillRect(cell, QColor(theme.selected))
        piece = board.piece_at(s)
        if piece is not None and s != hidden_square:
            renderers[piece.symbol()].render(painter, cell)
    if coordinates:
        font = QFont()
        font.setPixelSize(max(8, int(sq * 0.18)))
        font.setBold(True)
        painter.setFont(font)
        for i in range(8):
            f = i if orientation == Orientation.WHITE_BOTTOM else 7 - i
            r = 7 - i if orientation == Orientation.WHITE_BOTTOM else i
            painter.setPen(QColor(theme.dark if (f + 0) % 2 == 1 else theme.light))
            painter.drawText(
                QRectF(x0 + i * sq, y0 + 7 * sq, sq - 2, sq - 1),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                "abcdefgh"[f],
            )
            painter.setPen(QColor(theme.dark if (0 + r) % 2 == 0 else theme.light))
            painter.drawText(
                QRectF(x0 + 2, y0 + i * sq + 1, sq, sq),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                str(r + 1),
            )
    painter.restore()


def qimage_to_rgb(img: QImage) -> np.ndarray:
    """QImage -> ndarray HxWx3 uint8 RGB (cópia)."""
    img = img.convertToFormat(QImage.Format.Format_RGB888)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=h * bpl).reshape(h, bpl)
    return buf[:, : w * 3].reshape(h, w, 3).copy()


def render_board_rgb(
    board: chess.Board,
    size: int = 512,
    orientation: Orientation = Orientation.WHITE_BOTTOM,
    theme: str = "brown",
    margin: int = 0,
    background: str = "#1b1f24",
    highlights: tuple[int, ...] = (),
    coordinates: bool = False,
) -> np.ndarray:
    """Renderiza para ndarray RGB. ``margin`` adiciona moldura (simula região maior que o tabuleiro)."""
    total = size + 2 * margin
    img = QImage(total, total, QImage.Format.Format_RGB888)
    img.fill(QColor(background))
    p = QPainter(img)
    try:
        paint_board(
            p,
            QRectF(margin, margin, size, size),
            board,
            orientation,
            THEMES[theme],
            highlights=highlights,
            coordinates=coordinates,
        )
    finally:
        p.end()
    return qimage_to_rgb(img)
