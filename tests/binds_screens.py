"""Telas sintéticas inteiras (fundo, painéis, texto, planilha) com tabuleiros colados em posição conhecida.

Usado pelos testes do localizador de tabuleiros (``test_binds_*``). Requer uma ``QGuiApplication``
(fixture ``qgui``) porque texto e tabuleiros são pintados com o Qt.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

import chess
import numpy as np

from argus.domain.types import Orientation

THEMES = ("brown", "green", "blue", "slate")
WORDS = (
    "Análise",
    "Jogadores",
    "Torneio",
    "Configurações",
    "partida",
    "relógio",
    "Brancas",
    "Pretas",
    "1. e4 e5 2. Cf3 Cc6",
    "Total",
    "Relatório trimestral",
    "=SOMA(B2:B9)",
)


@dataclass(frozen=True)
class PlacedBoard:
    x: int
    y: int
    size: int
    theme: str
    orientation: Orientation
    fen: str

    def box(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.size, self.size)


def iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """IoU entre caixas (x, y, w, h)."""
    ax1, ay1 = a[0] + a[2], a[1] + a[3]
    bx1, by1 = b[0] + b[2], b[1] + b[3]
    iw = max(0.0, min(ax1, bx1) - max(a[0], b[0]))
    ih = max(0.0, min(ay1, by1) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def _random_position(rng: random.Random, plies: int) -> chess.Board:
    b = chess.Board()
    for _ in range(plies):
        moves = list(b.legal_moves)
        if not moves or b.is_game_over():
            break
        b.push(rng.choice(moves))
    return b


def _paint_text(img: np.ndarray, items: list[tuple[int, int, str, int, tuple[int, int, int]]]) -> None:
    """Pinta textos (x, y, texto, px, cor) sobre ``img`` (RGB uint8) com o Qt, in-place."""
    from PySide6.QtGui import QColor, QFont, QImage, QPainter

    h, w = img.shape[:2]
    buf = np.ascontiguousarray(img)
    qimg = QImage(buf.data, w, h, 3 * w, QImage.Format.Format_RGB888)
    p = QPainter(qimg)
    try:
        for x, y, text, px, color in items:
            f = QFont()
            f.setPixelSize(px)
            p.setFont(f)
            p.setPen(QColor(*color))
            p.drawText(x, y, text)
    finally:
        p.end()
    img[:] = buf


def spreadsheet(w: int, h: int, cell_w: int, cell_h: int, zebra: bool, rng: random.Random) -> np.ndarray:
    """Planilha: células com linhas de grade finas, cabeçalho e (opcional) linhas zebradas."""
    img = np.full((h, w, 3), 255, np.uint8)
    for r in range(0, h // cell_h + 1):
        if zebra and r % 2 == 1:
            img[r * cell_h : (r + 1) * cell_h] = (242, 245, 250)
    img[:cell_h] = (230, 233, 238)
    img[:, :cell_w] = (230, 233, 238)
    img[::cell_h, :] = (200, 204, 210)
    img[:, ::cell_w] = (200, 204, 210)
    texts = []
    for r in range(1, h // cell_h):
        for c in range(1, w // cell_w):
            if rng.random() < 0.6:
                value = str(rng.randrange(10, 99999))
                texts.append(
                    (c * cell_w + 4, r * cell_h + cell_h - 6, value, max(9, cell_h // 2), (30, 30, 30))
                )
    _paint_text(img, texts)
    return img


def background(rng: random.Random, w: int = 1920, h: int = 1080, distractors: bool = True) -> np.ndarray:
    """Área de trabalho: gradiente + ruído, painéis, botões, texto e uma planilha (distrator)."""
    top = np.array([rng.randrange(10, 60), rng.randrange(10, 60), rng.randrange(20, 80)], np.float32)
    bottom = np.array([rng.randrange(20, 120), rng.randrange(20, 120), rng.randrange(30, 140)], np.float32)
    t = np.linspace(0, 1, h, dtype=np.float32)[:, None, None]
    img = top * (1 - t) + bottom * t + np.zeros((h, w, 3), np.float32)
    nprng = np.random.default_rng(rng.randrange(1 << 30))
    img += nprng.normal(0, 5, size=(h, w, 1)).astype(np.float32)
    out = np.clip(img, 0, 255).astype(np.uint8)
    if not distractors:
        return out
    texts = []
    for _ in range(14):  # painéis e botões
        pw, ph = rng.randrange(80, 700), rng.randrange(24, 420)
        px, py = rng.randrange(0, w - pw), rng.randrange(0, h - ph)
        out[py : py + ph, px : px + pw] = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        for k in range(rng.randrange(1, 6)):
            texts.append((px + 8, py + 18 + 20 * k, rng.choice(WORDS), 14, (235, 235, 235)))
    _paint_text(out, texts)
    sw, sh = rng.randrange(500, 900), rng.randrange(300, 520)
    sx, sy = rng.randrange(0, w - sw), rng.randrange(0, h - sh)
    cw, ch = rng.choice((64, 80, 96)), rng.choice((20, 24, 40))
    zebra = rng.random() < 0.5
    out[sy : sy + sh, sx : sx + sw] = spreadsheet(sw, sh, cw, ch, zebra, rng)
    gw = rng.randrange(260, 400)  # grade de células QUADRADAS sem alternância (ex.: calendário)
    gx, gy = rng.randrange(0, w - gw), rng.randrange(0, h - gw)
    out[gy : gy + gw, gx : gx + gw] = spreadsheet(gw, gw, gw // 8, gw // 8, False, rng)
    return out


def paste_board(
    screen: np.ndarray,
    rng: random.Random,
    x: int,
    y: int,
    size: int,
    theme: str,
    orientation: Orientation = Orientation.WHITE_BOTTOM,
    coordinates: bool = False,
    plies: int | None = None,
    frame: int = 0,
) -> PlacedBoard:
    """Cola um tabuleiro (posição aleatória, destaque do último lance) em ``screen``.

    ``frame`` > 0 desenha moldura dessa espessura com letras/números de coordenada FORA do
    tabuleiro (como em muitos sites); a caixa devolvida é sempre a das 8x8 casas.
    """
    from argus.sandbox.render import render_board_rgb

    board = _random_position(rng, rng.randrange(0, 40) if plies is None else plies)
    hl: tuple[int, ...] = ()
    if board.move_stack:
        last = board.peek()
        hl = (last.from_square, last.to_square)
    rgb = render_board_rgb(board, size, orientation, theme, highlights=hl, coordinates=coordinates)
    if frame > 0:
        color = (rng.randrange(20, 90), rng.randrange(20, 90), rng.randrange(20, 90))
        screen[y - frame : y + size + frame, x - frame : x + size + frame] = color
        cell = size / 8
        px = max(8, min(frame - 2, int(cell * 0.3)))
        labels = [
            (round(x + (i + 0.4) * cell), y + size + frame - 2, "abcdefgh"[i], px, (220, 220, 220))
            for i in range(8)
        ]
        labels += [
            (x - frame + 2, round(y + (i + 0.6) * cell), "87654321"[i], px, (220, 220, 220)) for i in range(8)
        ]
        _paint_text(screen, labels)
    screen[y : y + size, x : x + size] = rgb
    return PlacedBoard(x, y, size, theme, orientation, board.board_fen())


def screen_with_boards(
    seed: int, sizes: list[int], w: int = 1920, h: int = 1080, distractors: bool = True
) -> tuple[np.ndarray, list[PlacedBoard]]:
    """Tela com um tabuleiro por tamanho em ``sizes`` (sem sobreposição), temas variados."""
    rng = random.Random(seed)
    screen = background(rng, w, h, distractors)
    placed: list[PlacedBoard] = []
    for size in sizes:
        frame = rng.choice((0, 0, 8, 16))
        for _ in range(200):
            x, y = rng.randrange(frame, w - size - frame), rng.randrange(frame, h - size - frame)
            pad = 24 + frame
            if all(
                x + size + pad <= p.x
                or p.x + p.size + pad <= x
                or y + size + pad <= p.y
                or p.y + p.size + pad <= y
                for p in placed
            ):
                break
        else:
            raise RuntimeError("sem espaço para o tabuleiro")
        theme = rng.choice(THEMES)
        orient = rng.choice(list(Orientation))
        coords = rng.random() < 0.5
        placed.append(paste_board(screen, rng, x, y, size, theme, orient, coordinates=coords, frame=frame))
    return screen, placed
