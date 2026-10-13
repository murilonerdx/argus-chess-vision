"""Pipeline de reconhecimento: imagem -> (localização) -> 64 tiles -> CNN -> ``BoardObservation``.

A arbitragem de alinhamento (caixa detectada vs. caixa ajustada por correlação xadrez,
vencendo a de maior confiança média) e o re-scan com mascaramento de leituras
implausíveis seguem ``recognize.ts`` do fenshot.
"""

from __future__ import annotations

import dataclasses
import time
from dataclasses import dataclass

import cv2
import numpy as np

from argus.chess.fen import guess_orientation, labels_to_placement, placement_problems
from argus.domain.types import (
    PIECE_LABELS,
    SQUARE_NAMES,
    BoardCorners,
    BoardObservation,
    ObservedSquare,
    Orientation,
    label_to_piece,
)
from argus.vision.board_locator import find_chessboard_corners, mask_region, snap_corners
from argus.vision.grid import reorder_image_to_canonical, rgb_to_gray
from argus.vision.interfaces import TileClassifier

CONFIDENCE_FLOOR = 0.7
OCCLUSION_FLOOR = 0.45
MAX_DETECT_DIM = 1600
MAX_SCAN_PASSES = 3


@dataclass(frozen=True)
class Detection:
    corners: BoardCorners
    probs: np.ndarray  # [64,13] ordem da imagem
    mean_confidence: float
    min_confidence: float
    plausible: bool


def _summary(probs: np.ndarray) -> tuple[str, float, float]:
    idx = probs.argmax(axis=1)
    conf = probs.max(axis=1)
    labels = [PIECE_LABELS[i] for i in idx]
    return labels_to_placement(labels), float(conf.mean()), float(conf.min())


def _plausible(placement: str) -> bool:
    return placement.count("K") == 1 and placement.count("k") == 1


class BoardRecognizer:
    """Thread-safe desde que o classificador seja (o ``OnnxTileClassifier`` é)."""

    def __init__(self, classifier: TileClassifier) -> None:
        self.classifier = classifier

    # ------------------------------------------------------------------ detecção
    def detect(self, gray: np.ndarray) -> Detection | None:
        """Localiza o tabuleiro na imagem inteira (calibração / perda de grade)."""
        h, w = gray.shape
        scale = min(1.0, MAX_DETECT_DIM / max(h, w))
        small = gray
        if scale < 1.0:
            small = cv2.resize(gray, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
        working = small
        fallback: Detection | None = None
        for _ in range(MAX_SCAN_PASSES):
            corners = find_chessboard_corners(working)
            if corners is None:
                break
            best = self._arbitrate(gray, small, corners, scale)
            if best.plausible:
                return best
            if fallback is None or (_summary(fallback.probs)[0] == "8/8/8/8/8/8/8/8"):
                fallback = best
            working = mask_region(working, corners)
        return fallback

    def _arbitrate(self, gray: np.ndarray, small: np.ndarray, corners: BoardCorners, scale: float) -> Detection:
        candidates = [corners]
        snapped = snap_corners(small, corners)
        if snapped != corners:
            candidates.append(snapped)
        best: Detection | None = None
        for c in candidates:
            full = BoardCorners(c.x0 / scale, c.y0 / scale, c.x1 / scale, c.y1 / scale)
            probs = self.classifier.classify(gray, full)
            placement, mean, mn = _summary(probs)
            det = Detection(full, probs, mean, mn, _plausible(placement))
            if best is None or det.mean_confidence > best.mean_confidence:
                best = det
        assert best is not None
        return best

    # -------------------------------------------------------------- observação
    def observe(
        self,
        image: np.ndarray,
        frame_id: int = 0,
        corners: BoardCorners | None = None,
        orientation: Orientation | None = None,
    ) -> BoardObservation | None:
        """Reconhece um frame RGB (HxWx3) ou cinza (HxW).

        ``corners`` = caixa calibrada (pula detecção); ``orientation`` = orientação travada
        pelo usuário (``None`` = automática com confiança).
        """
        timings: list[tuple[str, float]] = []
        t0 = time.perf_counter()
        gray = rgb_to_gray(image) if image.ndim == 3 else image.astype(np.float32, copy=False)
        t1 = time.perf_counter()
        timings.append(("preprocess_ms", (t1 - t0) * 1000))
        if corners is None:
            det = self.detect(gray)
            t2 = time.perf_counter()
            timings.append(("locate_ms", (t2 - t1) * 1000))
            if det is None:
                return None
            corners, probs = det.corners, det.probs
            timings.append(("inference_ms", 0.0))
        else:
            t2 = time.perf_counter()
            probs = self.classifier.classify(gray, corners)
            timings.append(("inference_ms", (time.perf_counter() - t2) * 1000))
        t3 = time.perf_counter()
        obs = self.build_observation(probs, frame_id, corners, orientation)
        timings.append(("postprocess_ms", (time.perf_counter() - t3) * 1000))
        timings.append(("total_ms", (time.perf_counter() - t0) * 1000))
        return dataclasses.replace(
            obs, timings_ms=tuple(timings), backend=getattr(self.classifier, "name", "")
        )

    @staticmethod
    def build_observation(
        image_probs: np.ndarray,
        frame_id: int,
        corners: BoardCorners | None,
        orientation: Orientation | None,
    ) -> BoardObservation:
        image_labels = [PIECE_LABELS[i] for i in image_probs.argmax(axis=1)]
        if orientation is None:
            guess = guess_orientation(image_labels)
            orient, orient_conf = guess.orientation, guess.confidence
        else:
            orient, orient_conf = orientation, 1.0
        probs = reorder_image_to_canonical(image_probs, orient)
        order = np.argsort(-probs, axis=1)
        squares: list[ObservedSquare] = []
        labels: list[str] = []
        for i in range(64):
            top = tuple((label_to_piece(PIECE_LABELS[int(c)]), float(probs[i, c])) for c in order[i, :2])
            labels.append(PIECE_LABELS[int(order[i, 0])])
            squares.append(ObservedSquare(SQUARE_NAMES[i], top[0][0], top[0][1], top))
        conf = probs.max(axis=1)
        placement = labels_to_placement(labels)
        warnings = list(placement_problems(placement))
        if orient_conf < 0.75:
            warnings.append("orientação incerta")
        min_conf = float(conf.min())
        return BoardObservation(
            frame_id=frame_id,
            squares=tuple(squares),
            orientation=orient,
            orientation_confidence=orient_conf,
            confidence=min_conf,
            mean_confidence=float(conf.mean()),
            is_stable=True,
            is_occluded=min_conf < OCCLUSION_FLOOR,
            raw_piece_placement=placement,
            corners=corners,
            probs=probs,
            warnings=tuple(warnings),
        )
