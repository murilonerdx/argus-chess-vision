"""Portão de mudança + debounce: só dispara reconhecimento quando a imagem ESTABILIZA após mudar.

Captura contínua não implica inferência contínua. Cada frame é reduzido a uma
miniatura 64x64 em cinza (sub-amostragem por área); a diferença média por célula 8x8
detecta mudança. Após uma mudança, exige ``stable_frames`` frames consecutivos sem
mudança (ignora animações, peça arrastada, cursor passando) antes de liberar.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

import cv2
import numpy as np

from argus.domain.types import BoardCorners


class GateDecision(enum.StrEnum):
    IDLE = "idle"  # nada mudou desde o último reconhecimento
    CHANGING = "changing"  # em movimento; aguardar
    STABLE = "stable"  # estabilizou em um conteúdo novo -> reconhecer


@dataclass(frozen=True)
class GateResult:
    decision: GateDecision
    max_cell_diff: float
    stable_count: int


def thumbnail(rgb: np.ndarray, corners: BoardCorners | None = None, size: int = 64) -> np.ndarray:
    img = rgb
    if corners is not None:
        h, w = rgb.shape[:2]
        x0 = int(max(0, min(w - 1, corners.x0)))
        y0 = int(max(0, min(h - 1, corners.y0)))
        x1 = int(max(x0 + 1, min(w, corners.x1)))
        y1 = int(max(y0 + 1, min(h, corners.y1)))
        img = rgb[y0:y1, x0:x1]
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY) if img.ndim == 3 else img
    return cv2.resize(gray, (size, size), interpolation=cv2.INTER_AREA).astype(np.float32)


def cell_diffs(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Diferença absoluta média por célula 8x8 entre duas miniaturas 64x64."""
    d = np.abs(a - b)
    n = a.shape[0] // 8
    return np.asarray(d.reshape(8, n, 8, n).mean(axis=(1, 3)))


class StabilityGate:
    def __init__(self, stable_frames: int = 3, change_threshold: float = 6.0) -> None:
        self.stable_frames = max(1, stable_frames)
        self.change_threshold = change_threshold
        self.corners: BoardCorners | None = None
        self._prev: np.ndarray | None = None
        self._reference: np.ndarray | None = None  # miniatura do último reconhecimento
        self._stable = 0

    def reset(self) -> None:
        self._prev = None
        self._reference = None
        self._stable = 0

    def force_recognition(self) -> None:
        """Faz o próximo frame estável disparar reconhecimento (ex.: após retomar)."""
        self._reference = None

    def feed(self, rgb: np.ndarray) -> GateResult:
        thumb = thumbnail(rgb, self.corners)
        if self._prev is None:
            self._prev = thumb
            self._stable = 1
            if self.stable_frames <= 1:
                self._reference = thumb
                return GateResult(GateDecision.STABLE, 0.0, 1)
            return GateResult(GateDecision.CHANGING, 0.0, 1)
        frame_diff = float(cell_diffs(thumb, self._prev).max())
        self._prev = thumb
        if frame_diff > self.change_threshold:
            self._stable = 1
            return GateResult(GateDecision.CHANGING, frame_diff, 1)
        self._stable += 1
        if self._stable < self.stable_frames:
            return GateResult(GateDecision.CHANGING, frame_diff, self._stable)
        ref_diff = float(cell_diffs(thumb, self._reference).max()) if self._reference is not None else np.inf
        if ref_diff <= self.change_threshold:
            return GateResult(GateDecision.IDLE, ref_diff, self._stable)
        self._reference = thumb
        return GateResult(GateDecision.STABLE, ref_diff, self._stable)
