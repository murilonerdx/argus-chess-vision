"""Acha tabuleiros 8x8 alinhados aos eixos numa captura de tela INTEIRA (vários temas e tamanhos).

Algoritmo próprio, em quatro etapas, todas em NumPy/OpenCV na CPU:

1. **Varredura grossa (filtro casado xadrez).** Para cada tamanho de casa ``s`` (progressão
   geométrica de 6% entre ~14 px e o lado da tela / 8), a tela em cinza é reduzida para que a
   casa vire exatamente 8 px. Com a imagem integral, a média de cada bloco 8x8 sai em O(1); a
   soma ALTERNADA de 8x8 blocos (sinal ``(-1)^(i+j)``) dá a diferença ``d`` entre a média das
   casas "pares" e "ímpares" de uma janela de tabuleiro em TODAS as posições de uma vez (passo
   de 1/4 de casa). ``z = |d| / (2·desvio das 64 médias de casa)`` vale 1 num tabuleiro ideal,
   ~0,8 com as peças da posição inicial (o desvio das MÉDIAS quase não sente as peças) e ~0 em
   texto, fotos, gradientes, listras (linhas zebradas se cancelam nas duas direções) e planilhas
   (células de mesma cor). Máximos locais acima do limiar viram candidatos.
2. **Refino.** Busca em resolução cheia de posição e lado que maximizam ``|d|`` (casas inteiras
   → sub-casa → 1 px; o pico é uma cúspide: deslocar a grade mistura casas de cores opostas).
   Como ``|d|`` pode preferir uma janela deslocada de uma casa (trocar uma coluna cheia de peças
   por uma de fundo), a escolha entre deslocamentos de casas inteiras usa a cor de cada casa
   (etapa 4), que não sofre com as peças.
3. **Ajuste às linhas.** Cada uma das 7+7 linhas internas é localizada, com precisão subpixel,
   pelo degrau de cor entre casas vizinhas (mediana de 40 pontos ao longo da linha, longe dos
   cantos), e a grade regular é ajustada por mínimos quadrados. Todas as linhas precisam ter
   degrau: uma grade comprimida (tabuleiro cortado pela borda da tela) é descartada. Se o ajuste
   falha, o localizador de linhas de ``vision/board_locator.py`` dá uma segunda proposta no
   recorte.
4. **Verificação estrita em RGB.** A cor de cada casa é a mediana do ANEL interno da casa
   (peças ficam no centro; rótulos de coordenada ocupam um canto). Exige dois grupos de cor
   bem separados, ≥ 58 das 64 casas no grupo da sua paridade, nenhuma borda do tabuleiro com
   5+ casas fora do padrão e que o padrão NÃO continue além das 8 casas (grades xadrez maiores,
   como o fundo de transparência de editores de imagem ou um tabuleiro de damas 10x10).

O resultado é uma lista de :class:`BoardCandidate` em pixels da imagem; ``find_on_screen``
varre cada monitor via MSS e devolve ``Region`` em coordenadas físicas, com margem. Os quadros
ficam só em memória.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass

import cv2
import numpy as np

from argus.capture.monitors import MonitorInfo
from argus.domain.types import Region

log = logging.getLogger(__name__)

MIN_SIDE = 120  # px do tabuleiro (casa de 15 px)
MAX_SIDE = 2200  # limitado também pelo menor lado da imagem
SCALE_STEP = 1.06  # razão entre tamanhos de casa consecutivos na varredura grossa
CELL = 8  # px por casa na imagem reduzida
STRIDE = 2  # passo da varredura grossa (px reduzidos = 1/4 de casa)
COARSE_MIN_Z = 0.40  # contraste alternado / (2·desvio das casas) mínimo para virar candidato
COARSE_MIN_D = 8.0  # contraste mínimo (níveis de cinza) entre casas pares e ímpares
MAX_CANDIDATES = 16
MIN_CONTRAST_RGB = 18.0
MAX_BAD_CELLS = 6
MAX_BAD_ON_EDGE = 4
MIN_LINE_STEP = 0.25  # degrau mínimo em cada linha interna (fração do contraste entre as cores)


@dataclass(frozen=True)
class BoardCandidate:
    """Tabuleiro achado: caixa (x, y, w, h) em pixels da imagem e pontuação 0..1."""

    x: int
    y: int
    w: int
    h: int
    score: float

    def as_tuple(self) -> tuple[int, int, int, int, float]:
        return (self.x, self.y, self.w, self.h, self.score)


@dataclass(frozen=True)
class _Coarse:
    x: float
    y: float
    side: float
    z: float


# ----------------------------------------------------------------- utilidades
def _gray(rgb: np.ndarray) -> np.ndarray:
    if rgb.ndim == 2:
        return rgb.astype(np.float32, copy=False)
    a = np.ascontiguousarray(rgb[..., :3])
    return cv2.cvtColor(a, cv2.COLOR_RGB2GRAY).astype(np.float32)


def _box(ii: np.ndarray, k: int) -> np.ndarray:
    """Soma de cada bloco k×k (canto superior-esquerdo em cada pixel válido) a partir da integral."""
    return np.asarray(ii[k:, k:] - ii[:-k, k:] - ii[k:, :-k] + ii[:-k, :-k])


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ax1, ay1, bx1, by1 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw = max(0.0, min(ax1, bx1) - max(a[0], b[0]))
    ih = max(0.0, min(ay1, by1) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


# ------------------------------------------------------------ varredura grossa
def _cell_sizes(min_side: int, max_side: int) -> list[float]:
    out = []
    s = min_side / 8 * 0.94
    while s <= max_side / 8 * 1.06:
        out.append(s)
        s *= SCALE_STEP
    return out


def _coarse_scan(gray: np.ndarray, min_side: int, max_side: int) -> list[_Coarse]:
    h, w = gray.shape
    pyramid = [gray]
    while min(pyramid[-1].shape) >= 64:
        pyramid.append(cv2.pyrDown(pyramid[-1]))
    found: list[_Coarse] = []
    span = 8 * CELL
    for s in _cell_sizes(min_side, min(max_side, h, w)):
        f = CELL / s
        # parte do nível da pirâmide que ainda tem >= 2x a resolução pedida (INTER_AREA barato)
        lvl = max(0, min(len(pyramid) - 1, math.floor(math.log2(1 / f)) - 1))
        src = pyramid[lvl]
        fw, fh = round(w * f), round(h * f)
        if fw < span or fh < span:
            continue
        small = cv2.resize(src, (fw, fh), interpolation=cv2.INTER_AREA)
        ii = cv2.integral(small, sdepth=cv2.CV_64F)
        cells = _box(ii, CELL)[::STRIDE, ::STRIDE] / (CELL * CELL)  # média de cada casa candidata
        step = CELL // STRIDE
        nx = cells.shape[1] - 7 * step
        ny = cells.shape[0] - 7 * step
        if nx <= 0 or ny <= 0:
            continue
        sq = cells * cells
        alt_x, sum_x, sq_x = (
            np.zeros((cells.shape[0], nx)),
            np.zeros((cells.shape[0], nx)),
            np.zeros((cells.shape[0], nx)),
        )
        for i in range(8):
            sl = cells[:, i * step : i * step + nx]
            alt_x += sl if i % 2 == 0 else -sl
            sum_x += sl
            sq_x += sq[:, i * step : i * step + nx]
        alt, tot, tot2 = np.zeros((ny, nx)), np.zeros((ny, nx)), np.zeros((ny, nx))
        for j in range(8):
            rows = slice(j * step, j * step + ny)
            alt += alt_x[rows] if j % 2 == 0 else -alt_x[rows]
            tot += sum_x[rows]
            tot2 += sq_x[rows]
        d = alt / 32.0  # média das casas pares - média das ímpares
        # normaliza pelo desvio das 64 MÉDIAS de casa (peças pesam pouco; num tabuleiro ideal z = 1)
        sd = np.sqrt(np.maximum(tot2 / 64.0 - (tot / 64.0) ** 2, 0.0))
        z = np.abs(d) / (2.0 * sd + 1.0)
        z[np.abs(d) < COARSE_MIN_D] = 0.0
        if float(np.max(z)) < COARSE_MIN_Z:
            continue
        zf = z.astype(np.float32)
        peaks = (zf >= cv2.dilate(zf, np.ones((5, 5), np.uint8))) & (zf >= COARSE_MIN_Z)
        ys, xs = np.nonzero(peaks)
        order = np.argsort(-zf[ys, xs])
        kept: list[tuple[int, int]] = []
        # supressão por escala: picos deslocados de 1–2 casas do mesmo tabuleiro não esgotam a cota
        for k in order[:400]:
            py, px = int(ys[k]), int(xs[k])
            if any(abs(px - qx) < 6 * step and abs(py - qy) < 6 * step for qx, qy in kept):
                continue
            kept.append((px, py))
            found.append(_Coarse(px * STRIDE / f, py * STRIDE / f, span / f, float(zf[py, px])))
            if len(kept) >= 12:
                break
    return found


def _nms(cands: list[_Coarse], limit: int) -> list[_Coarse]:
    kept: list[_Coarse] = []
    for c in sorted(cands, key=lambda c: -c.z):
        box = (c.x, c.y, c.side, c.side)
        if all(_iou(box, (k.x, k.y, k.side, k.side)) < 0.3 for k in kept):
            kept.append(c)
        if len(kept) >= limit:
            break
    return kept


# ---------------------------------------------------------------- refinamento
class _Integral:
    """Contraste alternado (pares - ímpares) de grades 8x8 arbitrárias via imagem integral."""

    def __init__(self, gray: np.ndarray) -> None:
        self.h, self.w = gray.shape
        self.ii = cv2.integral(gray, sdepth=cv2.CV_64F)
        par = (np.add.outer(np.arange(8), np.arange(8)) % 2 == 0).astype(np.float64)
        self.sign = 2 * par - 1

    def contrast(self, xs0: np.ndarray, ys0: np.ndarray, side: float) -> np.ndarray:
        """|média das casas pares − média das ímpares| para cada origem (xs0[i], ys0[i])."""
        edges = np.round(np.arange(9) * side / 8).astype(np.int64)
        gx = np.clip(xs0[:, None] + edges[None, :], 0, self.w)  # (n, 9)
        gy = np.clip(ys0[:, None] + edges[None, :], 0, self.h)
        corner = self.ii[gy[:, :, None], gx[:, None, :]]  # (n, 9, 9)
        sums = corner[:, 1:, 1:] - corner[:, :-1, 1:] - corner[:, 1:, :-1] + corner[:, :-1, :-1]
        area = np.diff(gy, axis=1)[:, :, None] * np.diff(gx, axis=1)[:, None, :]
        means = sums / np.maximum(area, 1)
        inside = (xs0 >= 0) & (ys0 >= 0) & (xs0 + edges[-1] <= self.w) & (ys0 + edges[-1] <= self.h)
        return np.where(inside, np.abs((means * self.sign).sum(axis=(1, 2))) / 32.0, 0.0)


def _refine(integ: _Integral, x: float, y: float, side: float) -> tuple[int, int, int, float]:
    """Busca de (x, y, lado) que maximiza o contraste alternado: casas inteiras → sub-casa → 1 px."""
    cell = side / 8

    # 1) a varredura grossa pode cair 1–2 casas ao lado (janela com 6 colunas do tabuleiro)
    shifts = np.arange(-2, 3) * cell
    bx, by, bs, _ = _search(integ, x + shifts, y + shifts, side * (1 + np.arange(-2, 3) * 0.03))
    # 2) sub-casa: ±0,5 casa e ±5% de lado
    st = max(1.0, cell / 10)
    offs = np.arange(-0.5 * cell, 0.5 * cell + 0.01, st)
    bx, by, bs, _ = _search(
        integ, bx + offs, by + offs, bs * (1 + np.arange(-0.05, 0.0501, max(1.0, bs / 100) / bs))
    )
    # 3) pixel a pixel
    return _refine_px(integ, bx, by, bs, radius=max(2.0, float(np.ceil(st))))


def _search(
    integ: _Integral, xs: np.ndarray, ys: np.ndarray, sizes: np.ndarray
) -> tuple[int, int, int, float]:
    """Melhor (x, y, lado, contraste) na grade de origens xs×ys e lados ``sizes``."""
    gx, gy = np.meshgrid(np.round(xs), np.round(ys))
    xs0 = gx.ravel().astype(np.int64)
    ys0 = gy.ravel().astype(np.int64)
    best = (int(xs0[0]), int(ys0[0]), round(float(sizes[0])), -1.0)
    for s in np.unique(np.round(sizes)):
        if s < 16:
            continue
        c = integ.contrast(xs0, ys0, float(s))
        k = int(np.argmax(c))
        if c[k] > best[3]:
            best = (int(xs0[k]), int(ys0[k]), int(s), float(c[k]))
    return best


def _refine_px(
    integ: _Integral, x: int, y: int, side: int, radius: float = 2.0
) -> tuple[int, int, int, float]:
    offs = np.arange(-radius, radius + 0.5)
    sr = max(2.0, float(np.ceil(side / 100)))
    return _search(integ, x + offs, y + offs, side + np.arange(-sr, sr + 0.5))


def _locator_proposal(gray: np.ndarray, x: int, y: int, side: int) -> tuple[int, int, int] | None:
    """Proposta do localizador de linhas (board_locator) num recorte ao redor do candidato."""
    from argus.vision.board_locator import find_chessboard_corners

    h, w = gray.shape
    pad = max(4, side // 12)
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(w, x + side + pad), min(h, y + side + pad)
    crop = gray[y0:y1, x0:x1]
    scale = 1.0
    if max(crop.shape) > 640:  # o localizador é O(n²) em picos; reduz recortes grandes
        scale = 640 / max(crop.shape)
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    try:
        box = find_chessboard_corners(crop)
    except Exception:
        log.debug("board_locator falhou no recorte", exc_info=True)
        return None
    if box is None or box.width <= 0:
        return None
    bw, bh = box.width / scale, box.height / scale
    if abs(bw - bh) > 0.04 * max(bw, bh) or abs(bw - side) > 0.12 * side:
        return None
    s = round((bw + bh) / 2)
    return (round(x0 + box.x0 / scale), round(y0 + box.y0 / scale), s)


# ---------------------------------------------------------------- verificação
def _ring_points() -> np.ndarray:
    """Pontos (u, v) do anel interno de uma casa (entre 6% e 18% da borda), coordenadas 0..1."""
    a, b = 0.06, 0.18
    t = np.linspace(a, 1 - a, 7)
    band = np.linspace(a, b, 3)
    return np.concatenate(
        [
            np.stack(np.meshgrid(t, band), -1).reshape(-1, 2),  # topo
            np.stack(np.meshgrid(t, 1 - band), -1).reshape(-1, 2),  # base
            np.stack(np.meshgrid(band, t), -1).reshape(-1, 2),  # esquerda
            np.stack(np.meshgrid(1 - band, t), -1).reshape(-1, 2),  # direita
        ]
    )


_RING = _ring_points()


def _ring_colors(
    rgb: np.ndarray, x: float, y: float, side: float, r0: int, c0: int, n: int, height: float | None = None
) -> np.ndarray:
    """Mediana RGB do anel de cada casa de uma grade n×n que começa na casa (r0, c0).

    Peças ficam no centro e rótulos de coordenada num canto: a mediana do anel é a cor da casa.
    Casas com mais de 10% do anel fora da imagem viram NaN.
    """
    cw = side / 8
    ch = (height if height is not None else side) / 8
    h, w = rgb.shape[:2]
    idx = np.arange(n)
    px = np.floor(x + (c0 + idx[None, :, None] + _RING[None, None, :, 0]) * cw).astype(np.int64)
    py = np.floor(y + (r0 + idx[:, None, None] + _RING[None, None, :, 1]) * ch).astype(np.int64)
    px, py = np.broadcast_arrays(px, py)  # (n, n, P)
    ok = (px >= 0) & (px < w) & (py >= 0) & (py < h)
    vals = rgb[np.clip(py, 0, h - 1), np.clip(px, 0, w - 1), :3].astype(np.float32)
    out = np.median(vals, axis=2).astype(np.float64)
    out[ok.mean(axis=2) < 0.9] = np.nan
    return out


_PAR = np.add.outer(np.arange(8), np.arange(8)) % 2


@dataclass(frozen=True)
class _Pattern:
    """Aderência de 8x8 cores de casa ao padrão alternado."""

    good: np.ndarray  # (8, 8) bool
    contrast: float
    tight: float  # mediana da distância das casas boas ao centro do grupo / contraste
    c0: np.ndarray
    c1: np.ndarray

    @property
    def n_bad(self) -> int:
        return int((~self.good).sum())

    @property
    def edge_bad(self) -> int:
        bad = ~self.good
        return max(int(bad[0].sum()), int(bad[7].sum()), int(bad[:, 0].sum()), int(bad[:, 7].sum()))


def _pattern(colors: np.ndarray) -> _Pattern | None:
    if np.isnan(colors).any():
        return None
    c0 = np.median(colors[_PAR == 0], axis=0)
    c1 = np.median(colors[_PAR == 1], axis=0)
    contrast = float(np.linalg.norm(c0 - c1))
    if contrast < 1e-6:
        return _Pattern(np.zeros((8, 8), bool), 0.0, 1.0, c0, c1)
    even = _PAR[..., None] == 0
    own = np.linalg.norm(np.where(even, colors - c0, colors - c1), axis=2)
    other = np.linalg.norm(np.where(even, colors - c1, colors - c0), axis=2)
    good = (own < 0.4 * contrast) & (own < other)
    tight = float(np.median(own[good])) / contrast if good.any() else 1.0
    return _Pattern(good, contrast, tight, c0, c1)


def _snap_cells(rgb: np.ndarray, x: int, y: int, side: int) -> tuple[int, int]:
    """Corrige deslocamentos de 1–2 casas inteiras: escolhe a janela 8x8 mais aderente ao padrão.

    O contraste por médias pode preferir uma janela deslocada (trocar uma coluna cheia de peças
    por uma de fundo); a cor do anel das casas não sofre com as peças.
    """
    cell = side / 8
    grid = _ring_colors(rgb, x, y, side, -2, -2, 12)
    best = (x, y)
    best_key = (-1, -1.0)
    for i in range(5):
        for j in range(5):
            pat = _pattern(grid[i : i + 8, j : j + 8])
            if pat is None or pat.contrast < MIN_CONTRAST_RGB:
                continue
            key = (64 - pat.n_bad - (pat.edge_bad > MAX_BAD_ON_EDGE) * 64, pat.contrast * (1 - pat.tight))
            if key > best_key:
                best_key = key
                best = (round(x + (j - 2) * cell), round(y + (i - 2) * cell))
    return best


@dataclass(frozen=True)
class _LineFit:
    """Grade ajustada às 7+7 linhas internas: origem e tamanho de casa por eixo (subpixel)."""

    x0: float
    y0: float
    cell_x: float
    cell_y: float
    weakest: float  # menor degrau (em fração do contraste) entre as 14 linhas internas
    residual: float  # maior desvio (px) de uma linha em relação à grade regular


def _line_fit(rgb: np.ndarray, x: float, y: float, side: float, contrast: float) -> _LineFit | None:
    """Localiza cada linha interna pelo degrau de cor entre casas vizinhas e ajusta a grade.

    Para cada uma das 7 linhas de cada eixo, mede o degrau ``|cor[p] - cor[p-1]|`` em 40 pontos
    ao longo da linha (30–70% de cada casa, longe dos cantos) e toma a mediana. O pico perto da
    posição prevista dá a linha com precisão subpixel; uma grade comprimida ou deslocada (tabuleiro
    cortado pela borda da tela, outra grade) não acha degrau em todas as linhas.
    """
    cell = side / 8
    h, w = rgb.shape[:2]
    win = max(2, round(0.06 * cell))
    offs = np.arange(-win, win + 1)
    along = (np.arange(8)[:, None] + np.array([0.3, 0.4, 0.5, 0.6, 0.7])[None, :]).ravel()
    ks = np.arange(1, 8)
    result: list[tuple[float, float, float, float]] = []
    for axis in (0, 1):  # 0: linhas verticais (posição em x); 1: horizontais (posição em y)
        origin, other = (x, y) if axis == 0 else (y, x)
        lim_a, lim_o = (w, h) if axis == 0 else (h, w)
        p = np.floor(origin + ks * cell + 0.5).astype(np.int64)[:, None] + offs[None, :]  # (7, O)
        q = np.round(other + along * cell).astype(np.int64)  # (40,)
        if np.min(p) < 1 or np.max(p) >= lim_a or np.min(q) < 0 or np.max(q) >= lim_o:
            return None
        if axis == 0:
            a = rgb[q[None, None, :], p[:, :, None], :3]
            b = rgb[q[None, None, :], p[:, :, None] - 1, :3]
        else:
            a = rgb[p[:, :, None], q[None, None, :], :3]
            b = rgb[p[:, :, None] - 1, q[None, None, :], :3]
        step = np.linalg.norm(a.astype(np.float32) - b.astype(np.float32), axis=3)  # (7, O, 40)
        prof = np.median(step, axis=2)  # (7, O)
        i = np.argmax(prof, axis=1)
        rows = np.arange(7)
        left = np.where(i > 0, prof[rows, np.maximum(i - 1, 0)], 0.0)
        right = np.where(i < len(offs) - 1, prof[rows, np.minimum(i + 1, len(offs) - 1)], 0.0)
        peak = prof[rows, i]
        strength = (peak + np.maximum(left, right)) / max(contrast, 1e-6)
        # centróide dos três valores em torno do pico (degrau antialiasado cai em 2 pixels)
        pos = (p[rows, i] * peak + (p[rows, i] - 1) * left + (p[rows, i] + 1) * right) / np.maximum(
            peak + left + right, 1e-6
        )
        b_fit, a_fit = np.polyfit(ks.astype(np.float64), pos, 1)
        resid = float(np.abs(pos - (a_fit + b_fit * ks)).max())
        result.append((float(a_fit), float(b_fit), float(np.min(strength)), resid))
    (x0, cx, sx, rx), (y0, cy, sy, ry) = result
    return _LineFit(x0, y0, cx, cy, min(sx, sy), max(rx, ry))


def _fit_box(rgb: np.ndarray, x: float, y: float, side: float) -> tuple[float, float, float, float] | None:
    """Caixa (x, y, w, h) da grade ajustada às linhas internas, ou None se elas não conferem."""
    pat = _pattern(_ring_colors(rgb, x, y, side, 0, 0, 8))
    if pat is None or pat.contrast < MIN_CONTRAST_RGB:
        return None
    lf = _line_fit(rgb, x, y, side, pat.contrast)
    if lf is None:
        return None
    mean_cell = (lf.cell_x + lf.cell_y) / 2
    if (
        lf.weakest < MIN_LINE_STEP
        or lf.residual > max(2.0, 0.04 * mean_cell)
        or abs(lf.cell_x - lf.cell_y) > 0.03 * mean_cell
    ):
        return None
    return (lf.x0, lf.y0, 8 * lf.cell_x, 8 * lf.cell_y)


@dataclass(frozen=True)
class _Verdict:
    ok: bool
    score: float
    reason: str


def _verify(rgb: np.ndarray, x: float, y: float, w: float, h: float) -> _Verdict:
    grid = _ring_colors(rgb, x, y, w, -1, -1, 10, h)  # inclui o anel externo (teste de continuação)
    pat = _pattern(grid[1:9, 1:9])
    if pat is None:
        return _Verdict(False, 0.0, "fora da imagem")
    if pat.contrast < MIN_CONTRAST_RGB:
        return _Verdict(False, 0.0, f"contraste baixo ({pat.contrast:.0f})")
    if pat.n_bad > MAX_BAD_CELLS:
        return _Verdict(False, 0.0, f"{pat.n_bad} casas fora do padrão")
    if pat.edge_bad > MAX_BAD_ON_EDGE:
        return _Verdict(False, 0.0, "borda fora do padrão (cortado?)")
    if pat.tight > 0.15:
        return _Verdict(False, 0.0, f"casas pouco uniformes ({pat.tight:.2f})")
    # O padrão não pode continuar além das 8 casas (grade xadrez maior não é tabuleiro).
    rr, cc = np.meshgrid(np.arange(-1, 9), np.arange(-1, 9), indexing="ij")
    expected = np.where(((rr + cc) % 2 == 0)[..., None], pat.c0, pat.c1)
    swapped = np.where(((rr + cc) % 2 == 0)[..., None], pat.c1, pat.c0)
    e_own = np.linalg.norm(grid - expected, axis=2)
    e_alt = np.linalg.norm(grid - swapped, axis=2)
    match = (e_own < 0.4 * pat.contrast) & (e_own < e_alt)
    for band in (match[0, 1:9], match[9, 1:9], match[1:9, 0], match[1:9, 9]):
        if int(band.sum()) >= 6:
            return _Verdict(False, 0.0, "padrão xadrez continua além de 8 casas")
    score = (64 - pat.n_bad) / 64 * min(1.0, pat.contrast / 60.0) * (1.0 - pat.tight)
    return _Verdict(True, float(score), "")


# ------------------------------------------------------------------------ API
def find_boards(
    rgb: np.ndarray,
    min_side: int = MIN_SIDE,
    max_side: int = MAX_SIDE,
    max_results: int = 8,
) -> list[BoardCandidate]:
    """Tabuleiros 8x8 alinhados aos eixos em ``rgb`` (HxWx3 ou cinza), melhores primeiro.

    Cada candidato é ``(x, y, w, h, score)`` em pixels da imagem; ``score`` ∈ (0, 1] combina
    fração de casas no padrão, contraste e uniformidade. Telas sem tabuleiro devolvem ``[]``.
    """
    img = np.asarray(rgb)
    if img.ndim not in (2, 3) or min(img.shape[:2]) < min_side:
        return []
    color = img if img.ndim == 3 else np.repeat(img[..., None], 3, axis=2)
    gray = _gray(img)
    coarse = _nms(_coarse_scan(gray, min_side, max_side), MAX_CANDIDATES)
    if not coarse:
        return []
    integ = _Integral(gray)
    out: list[BoardCandidate] = []
    for c in coarse:
        x, y, side, _contrast = _refine(integ, c.x, c.y, c.side)
        sx, sy = _snap_cells(color, x, y, side)
        if (sx, sy) != (x, y):
            x, y, side, _contrast = _refine_px(integ, sx, sy, side)
        box = _fit_box(color, x, y, side)
        if box is None:  # segunda opinião: localizador de linhas do reconhecimento, no recorte
            prop = _locator_proposal(gray, x, y, side)
            box = _fit_box(color, *prop) if prop is not None else None
        if box is None:
            log.debug("candidato %s rejeitado: linhas internas não conferem", (x, y, side))
            continue
        bx, by, bw, bh = box
        if not (min_side * 0.9 <= bw <= max_side * 1.1):
            continue
        if any(_iou(box, (o.x, o.y, o.w, o.h)) >= 0.3 for o in out):
            continue
        v = _verify(color, bx, by, bw, bh)
        if not v.ok:
            log.debug("candidato %s rejeitado: %s", box, v.reason)
            continue
        out.append(BoardCandidate(round(bx), round(by), round(bw), round(bh), v.score))
    out.sort(key=lambda b: -b.score)
    return out[:max_results]


@dataclass(frozen=True)
class ScreenBoard:
    """Tabuleiro achado na tela: região a capturar (com margem) e a caixa exata do tabuleiro."""

    region: Region
    board: Region
    score: float


def board_region(monitor: MonitorInfo, cand: BoardCandidate, margin_frac: float = 0.04) -> Region:
    """Caixa do candidato (pixels do monitor) -> ``Region`` física com margem, presa ao monitor."""
    m = max(6, round(cand.w * margin_frac))
    x0 = max(0, cand.x - m)
    y0 = max(0, cand.y - m)
    x1 = min(monitor.width, cand.x + cand.w + m)
    y1 = min(monitor.height, cand.y + cand.h + m)
    return Region(monitor.monitor_id, monitor.left + x0, monitor.top + y0, x1 - x0, y1 - y0)


def _mss_grab(monitor: MonitorInfo) -> np.ndarray:
    import mss

    from argus.capture.mss_provider import _mss_factory

    with _mss_factory(mss)() as sct:
        shot = sct.grab(
            {"left": monitor.left, "top": monitor.top, "width": monitor.width, "height": monitor.height}
        )
        bgra = np.asarray(shot)
    return np.ascontiguousarray(bgra[:, :, 2::-1])


def find_on_screen(
    grab: Callable[[MonitorInfo], np.ndarray] | None = None,
    monitors: list[MonitorInfo] | None = None,
    margin_frac: float = 0.04,
) -> list[ScreenBoard]:
    """Varre cada monitor (MSS por padrão) e devolve os tabuleiros achados, melhores primeiro.

    ``grab``/``monitors`` permitem injetar capturas (testes). Os quadros só existem em memória.
    """
    if monitors is None:
        from argus.capture.monitors import list_monitors

        monitors = list_monitors()
    grab = grab or _mss_grab
    found: list[ScreenBoard] = []
    for mon in monitors:
        t0 = time.perf_counter()
        try:
            rgb = grab(mon)
        except Exception:
            log.warning("Falha ao capturar o monitor %s", mon.monitor_id, exc_info=True)
            continue
        cands = find_boards(rgb)
        dt_ms = (time.perf_counter() - t0) * 1000
        log.debug("monitor %s: %d tabuleiro(s) em %.0f ms", mon.monitor_id, len(cands), dt_ms)
        for c in cands:
            exact = Region(mon.monitor_id, mon.left + c.x, mon.top + c.y, c.w, c.h)
            found.append(ScreenBoard(board_region(mon, c, margin_frac), exact, c.score))
    found.sort(key=lambda b: -b.score)
    return found
