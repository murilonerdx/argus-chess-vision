"""Geometria da grade 8x8 e extração de tiles.

O pré-processamento é um port exato de ``packages/fenshot/src/tiles.ts`` (MIT): luma
ITU-R 601, recorte com clamp de borda, reamostragem bilinear para 256x256, valores em
[0,1] e 64 tiles 32x32 na ordem a1, b1, ..., h8 com a1 no canto inferior-esquerdo da
IMAGEM. Usar o ONNX do fenshot com qualquer outro pré-processamento seria uma
integração incorreta; a paridade é verificada contra goldens em
``tests/unit/test_fenshot_parity.py``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from argus.domain.types import BoardCorners, Orientation

BOARD_PX = 256
TILE_PX = 32
TILE_INPUT_SIZE = TILE_PX * TILE_PX


def rgb_to_gray(rgb: np.ndarray) -> np.ndarray:
    """RGB uint8 (HxWx3 ou HxWx4) -> cinza float32 0..255 (ITU-R 601)."""
    a = rgb.astype(np.float32, copy=False)
    return np.asarray(0.299 * a[..., 0] + 0.587 * a[..., 1] + 0.114 * a[..., 2], dtype=np.float32)


def _bilinear_axis(
    start: float, extent: float, n: int, limit: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    t = np.arange(n, dtype=np.float64)
    s = start + ((t + 0.5) * extent) / n - 0.5
    f = np.floor(s)
    w = s - f
    i0 = np.clip(f.astype(np.int64), 0, limit - 1)
    i1 = np.clip(f.astype(np.int64) + 1, 0, limit - 1)
    return i0, i1, w


def extract_board_image(gray: np.ndarray, corners: BoardCorners, size: int = BOARD_PX) -> np.ndarray:
    """Recorte bilinear (clamp de borda) da caixa ``corners`` para ``size``x``size``, valores 0..1."""
    h, w = gray.shape
    y0i, y1i, wy = _bilinear_axis(corners.y0, corners.y1 - corners.y0, size, h)
    x0i, x1i, wx = _bilinear_axis(corners.x0, corners.x1 - corners.x0, size, w)
    g = gray.astype(np.float64, copy=False)
    a = g[y0i][:, x0i]
    b = g[y0i][:, x1i]
    c = g[y1i][:, x0i]
    d = g[y1i][:, x1i]
    wx2 = wx[None, :]
    wy2 = wy[:, None]
    v = a * (1 - wx2) * (1 - wy2) + b * wx2 * (1 - wy2) + c * (1 - wx2) * wy2 + d * wx2 * wy2
    return (v / 255.0).astype(np.float32)


def board_to_tiles(board: np.ndarray) -> np.ndarray:
    """256x256 -> [64, 1024]; tile k = rank*8 + file, rank 0 = linha de BAIXO da imagem."""
    t = board.reshape(8, TILE_PX, 8, TILE_PX).transpose(0, 2, 1, 3)  # [row, col, y, x]
    t = t[::-1]  # row 7 (base da imagem) vira rank 0
    return np.ascontiguousarray(t.reshape(64, TILE_INPUT_SIZE))


def extract_tiles(gray: np.ndarray, corners: BoardCorners) -> np.ndarray:
    return board_to_tiles(extract_board_image(gray, corners))


def image_index_to_square_index(k: int, orientation: Orientation) -> int:
    """Índice de tile na imagem (a1 visual no canto inferior-esquerdo) -> índice canônico a1..h8."""
    return k if orientation == Orientation.WHITE_BOTTOM else 63 - k


def reorder_image_to_canonical(arr: np.ndarray, orientation: Orientation) -> np.ndarray:
    """Reordena um array [64, ...] da ordem da imagem para a ordem canônica a1..h8."""
    return arr if orientation == Orientation.WHITE_BOTTOM else arr[::-1].copy()


@dataclass(frozen=True)
class BoardGeometry:
    """Transformação explícita entre pixels da imagem e casas canônicas do tabuleiro."""

    corners: BoardCorners
    orientation: Orientation

    @property
    def square_size(self) -> tuple[float, float]:
        return (self.corners.width / 8, self.corners.height / 8)

    def square_center(self, square_index: int) -> tuple[float, float]:
        """Centro da casa canônica (0=a1) em pixels da imagem."""
        file = square_index % 8
        rank = square_index // 8
        if self.orientation == Orientation.BLACK_BOTTOM:
            file = 7 - file
            rank = 7 - rank
        sw, sh = self.square_size
        x = self.corners.x0 + (file + 0.5) * sw
        y = self.corners.y1 - (rank + 0.5) * sh
        return (x, y)

    def square_at(self, x: float, y: float) -> int | None:
        """Casa canônica sob o pixel (x, y) da imagem, ou None se fora do tabuleiro."""
        c = self.corners
        if not (c.x0 <= x < c.x1 and c.y0 <= y < c.y1):
            return None
        sw, sh = self.square_size
        file = int((x - c.x0) // sw)
        rank = int((c.y1 - y) // sh)
        file = min(max(file, 0), 7)
        rank = min(max(rank, 0), 7)
        if self.orientation == Orientation.BLACK_BOTTOM:
            file = 7 - file
            rank = 7 - rank
        return rank * 8 + file
