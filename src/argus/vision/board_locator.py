"""Localização do tabuleiro em uma imagem em escala de cinza.

Port em NumPy de ``packages/fenshot/src/detect.ts`` (scoriiu/fenshot, MIT, commit
204f4ae), que por sua vez é port de ``chessboard_finder.py`` de
Elucidation/tensorflow_chessbot (MIT). A semântica (incluindo arredondamento estilo
``Math.round`` do JavaScript e as peculiaridades do non-max suppression) é preservada
para que os goldens do fenshot sejam reproduzidos — ver ``tests/unit/test_fenshot_parity.py``.

Algoritmo: gradientes +/- somados por linha/coluna ("hough" 1D); as 7 linhas internas
de um tabuleiro 8x8 formam sequências aritméticas de picos; a correlação com um
kernel xadrez ideal arbitra entre candidatos e corrige paridade.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from argus.domain.types import BoardCorners

PEAK_KEEP_RATIO = 0.2
MIN_SEQ_LEN = 7
ERR_PX = 5
MAX_CANDIDATE_SEQS = 5


def js_round(x: float) -> int:
    """``Math.round`` do JavaScript (meio arredonda para +inf), diferente do ``round`` bancário."""
    return math.floor(x + 0.5)


def _median(values: list[float]) -> float:
    s = sorted(values)
    mid = len(s) // 2
    return float(s[mid]) if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def _hough(grad: np.ndarray, axis: int) -> np.ndarray:
    """hough[i] = soma(parte positiva) * soma(parte negativa) ao longo do eixo oposto."""
    g = grad.astype(np.float64, copy=False)
    pos = np.where(g > 0, g, 0.0).sum(axis=axis)
    neg = np.where(g < 0, -g, 0.0).sum(axis=axis)
    return np.asarray(pos * neg, dtype=np.float64)


def _nonmax_suppress(arr: np.ndarray, winsize: int = 5) -> np.ndarray:
    """Port fiel de nonmax_suppress_1d (< estrito à esquerda, <= à direita)."""
    out = arr.copy()
    n = arr.shape[0]
    for i in range(n):
        if i == 0:
            left = 0.0
        else:
            lo = max(0, i - winsize)
            left = float(arr[lo:i].max()) if i > lo else -math.inf
        if i >= n - 2:
            right = 0.0
        else:
            hi = min(n - 1, i + winsize)
            right = float(arr[i + 1 : hi].max()) if hi > i + 1 else -math.inf
        if arr[i] < left or arr[i] <= right:
            out[i] = 0.0
    return out


def _get_all_sequences(seq: list[int]) -> list[list[int]]:
    if len(seq) < MIN_SEQ_LEN:
        return []
    seqs: list[list[int]] = []
    seq_arr = np.asarray(seq, dtype=np.float64)
    for i in range(len(seq) - 1):
        for j in range(i + 1, len(seq)):
            duplicate = False
            for prev in seqs:
                for k in range(len(prev) - 1):
                    if seq[i] == prev[k] and seq[j] == prev[k + 1]:
                        duplicate = True
            if duplicate:
                continue
            d = seq[j] - seq[i]
            if d < ERR_PX:
                continue
            s = [seq[i], seq[j]]
            n = s[-1] + d
            while True:
                dists = np.abs(seq_arr - n)
                best_idx = int(np.argmin(dists))  # primeiro mínimo, como no laço JS
                if dists[best_idx] >= ERR_PX:
                    break
                n = seq[best_idx]
                s.append(n)
                n = s[-1] + d  # termina: n cresce ao menos d - ERR_PX + 1 > 0 por iteração
            if len(s) >= MIN_SEQ_LEN:
                seqs.append(s)
    return seqs


def _trim_sequence(seq: list[int], vals: list[float]) -> tuple[list[int], list[float]]:
    s = list(seq)
    v = list(vals)
    if len(s) > 9:
        while len(s) > 7:
            if v[0] > v[-1]:
                s = s[:-1]
                v = v[:-1]
            else:
                s = s[1:]
                v = v[1:]
    return s, v


@dataclass(frozen=True)
class _Candidate:
    trimmed: list[int]
    full: list[int]


def _ranked_peak_sequences(hough: np.ndarray) -> list[_Candidate]:
    suppressed = _nonmax_suppress(hough)
    if suppressed.size == 0:
        return []
    peak = float(suppressed.max())
    if peak <= 0:
        return []
    norm = suppressed / peak
    positions = [int(i) for i in np.nonzero(norm >= PEAK_KEEP_RATIO)[0]]
    values = [float(norm[i]) for i in positions]
    seqs = _get_all_sequences(positions)
    if not seqs:
        return []
    value_at = dict(zip(positions, values, strict=True))
    scored: list[tuple[_Candidate, float]] = []
    for seq in seqs:
        vals = [value_at.get(p, 0.0) for p in seq]
        tseq, tvals = _trim_sequence(seq, vals)
        scored.append((_Candidate(trimmed=tseq, full=seq), sum(tvals) / len(tvals)))
    scored.sort(key=lambda t: -t[1])  # sort estável, como Array.prototype.sort moderno
    unique: list[_Candidate] = []
    for cand, _ in scored:
        if not any(u.full == cand.full for u in unique):
            unique.append(cand)
        if len(unique) >= MAX_CANDIDATE_SEQS:
            break
    return unique


_TY = np.arange(64)
_PARITY = np.where(((_TY[:, None] // 8) + (_TY[None, :] // 8)) % 2 == 0, 1.0, -1.0)


def checkerboard_score(img: np.ndarray, x0: int, y0: int, x1: int, y1: int) -> float:
    """Correlação ASSINADA do recorte (vizinho mais próximo 64x64, zero fora) com kernel xadrez."""
    w = x1 - x0
    h = y1 - y0
    if w <= 0 or h <= 0:
        return 0.0
    height, width = img.shape
    sy = y0 + (_TY * h) // 64
    sx = x0 + (_TY * w) // 64
    vy = (sy >= 0) & (sy < height)
    vx = (sx >= 0) & (sx < width)
    patch = img[np.clip(sy, 0, height - 1)][:, np.clip(sx, 0, width - 1)].astype(np.float64)
    patch = patch * (vy[:, None] & vx[None, :])
    return float((patch * _PARITY).sum() / 64.0)


def snap_corners(img: np.ndarray, box: BoardCorners) -> BoardCorners:
    """Candidato de refinamento por correlação xadrez (o classificador arbitra depois)."""
    tile = (box.x1 - box.x0) / 8
    radius = max(2, js_round(tile / 3))
    bx0, by0, bx1, by1 = int(box.x0), int(box.y0), int(box.x1), int(box.y1)
    best = (0, 0)
    best_score = -math.inf

    def eval_at(dx: int, dy: int) -> None:
        nonlocal best, best_score
        score = checkerboard_score(img, bx0 + dx, by0 + dy, bx1 + dx, by1 + dy)
        if score > best_score:
            best_score = score
            best = (dx, dy)

    for dy in range(-radius, radius + 1, 2):
        for dx in range(-radius, radius + 1, 2):
            eval_at(dx, dy)
    cx, cy = best
    for dy in range(cy - 2, cy + 3):
        for dx in range(cx - 2, cx + 3):
            eval_at(dx, dy)
    dx, dy = best
    return BoardCorners(box.x0 + dx, box.y0 + dy, box.x1 + dx, box.y1 + dy)


def _reconstruct_square_board(
    img: np.ndarray, good: list[int], axis: str
) -> tuple[BoardCorners, float] | None:
    diffs = [float(good[i + 1] - good[i]) for i in range(len(good) - 1)]
    tile = _median(diffs)
    if not tile > 0:
        return None
    g_a = js_round(good[0])
    g_b = js_round(good[-1])
    if g_b - g_a <= 0:
        return None
    pad = js_round(tile)
    extents: list[tuple[int, int]] = [(g_a, g_b)]
    for k in range(len(good) - 6):
        e = (js_round(good[k]) - pad, js_round(good[k + 6]) + pad)
        if not any(abs(a - e[0]) <= 2 and abs(b - e[1]) <= 2 for a, b in extents):
            extents.append(e)
    height, width = img.shape
    limit = height if axis == "x" else width
    best: BoardCorners | None = None
    best_score = -math.inf
    for e_a, e_b in extents:
        span = e_b - e_a
        step = max(2, js_round(tile / 8))
        for start in range(-span, limit + 1, step):
            w_a, w_b = start, start + span
            if axis == "x":
                coords = (e_a, w_a, e_b, w_b)
            else:
                coords = (w_a, e_a, w_b, e_b)
            score = checkerboard_score(img, *coords)
            if score > best_score:
                best_score = score
                best = BoardCorners(*coords)
    return (best, best_score) if best is not None else None


def _reconstruct_from_candidates(img: np.ndarray, cands: list[_Candidate], axis: str) -> BoardCorners | None:
    best: BoardCorners | None = None
    best_score = -math.inf
    for cand in cands:
        r = _reconstruct_square_board(img, cand.full, axis)
        if r is not None and r[1] > best_score:
            best, best_score = r
    return best


def _repair_parity(img: np.ndarray, box: BoardCorners) -> BoardCorners:
    x0, y0, x1, y1 = (int(v) for v in box.as_tuple())
    score = checkerboard_score(img, x0, y0, x1, y1)
    if score >= 0:
        return box
    tile = js_round((x1 - x0) / 8)
    best = box
    best_score = score
    for sx, sy in ((tile, 0), (-tile, 0), (0, tile), (0, -tile)):
        s = checkerboard_score(img, x0 + sx, y0 + sy, x1 + sx, y1 + sy)
        if s > best_score:
            best_score = s
            best = BoardCorners(x0 + sx, y0 + sy, x1 + sx, y1 + sy)
    return best


def find_chessboard_corners(gray: np.ndarray) -> BoardCorners | None:
    """Encontra a caixa do tabuleiro em ``gray`` (HxW, valores 0..255). ``None`` se não houver grade."""
    img = np.asarray(gray, dtype=np.float32)
    if img.ndim != 2 or img.shape[0] < 3 or img.shape[1] < 3:
        return None
    grad_y = np.gradient(img, axis=0)
    grad_x = np.gradient(img, axis=1)
    hough_rows = _hough(grad_y, axis=1)  # um valor por linha (y)
    hough_cols = _hough(grad_x, axis=0)  # um valor por coluna (x)
    cands_y = _ranked_peak_sequences(hough_rows)
    cands_x = _ranked_peak_sequences(hough_cols)
    lines_y = cands_y[0].trimmed if cands_y else None
    lines_x = cands_x[0].trimmed if cands_x else None

    if lines_x and not lines_y:
        r = _reconstruct_from_candidates(img, cands_x, "x")
        return _repair_parity(img, r) if r else None
    if lines_y and not lines_x:
        r = _reconstruct_from_candidates(img, cands_y, "y")
        return _repair_parity(img, r) if r else None
    if not lines_x or not lines_y:
        return None

    dx = _median([float(lines_x[i + 1] - lines_x[i]) for i in range(len(lines_x) - 1)])
    dy = _median([float(lines_y[i + 1] - lines_y[i]) for i in range(len(lines_y) - 1)])
    sub_x = [lines_x[k : k + 7] for k in range(len(lines_x) - 6)]
    sub_y = [lines_y[k : k + 7] for k in range(len(lines_y) - 6)]
    best: BoardCorners | None = None
    best_score = -math.inf
    for sx in sub_x:
        for sy in sub_y:
            x0 = js_round(sx[0] - dx)
            x1 = js_round(sx[6] + dx)
            y0 = js_round(sy[0] - dy)
            y1 = js_round(sy[6] + dy)
            score = checkerboard_score(img, x0, y0, x1, y1)
            if score > best_score:
                best_score = score
                best = BoardCorners(x0, y0, x1, y1)
    return _repair_parity(img, best) if best else None


def mask_region(gray: np.ndarray, box: BoardCorners) -> np.ndarray:
    """Achata uma região (valor 128) para que o detector não a encontre de novo."""
    out = np.array(gray, dtype=np.float32, copy=True)
    h, w = out.shape
    x0 = max(0, math.floor(box.x0))
    y0 = max(0, math.floor(box.y0))
    x1 = min(w, math.ceil(box.x1))
    y1 = min(h, math.ceil(box.y1))
    if x1 > x0 and y1 > y0:
        out[y0:y1, x0:x1] = 128.0
    return out
