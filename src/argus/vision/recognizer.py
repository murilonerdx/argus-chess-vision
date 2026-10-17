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


ANOMALY_RGB_DISTANCE = 40.0


def empty_square_anomalies(rgb: np.ndarray, corners: BoardCorners, image_probs: np.ndarray) -> np.ndarray:
    """[64] (ordem da imagem): casas previstas vazias cujo centro difere da cor das bordas.

    Casas vazias — inclusive com destaque de último lance — têm cor uniforme. Um objeto
    sobreposto ao centro (cursor, seta, disco de oclusão) o diferencia dos quatro cantos.
    """
    h, w = rgb.shape[:2]
    x0, y0 = max(0, round(corners.x0)), max(0, round(corners.y0))
    x1, y1 = min(w, round(corners.x1)), min(h, round(corners.y1))
    out = np.zeros(64, dtype=bool)
    if x1 - x0 < 16 or y1 - y0 < 16:
        return out
    small = cv2.resize(rgb[y0:y1, x0:x1], (80, 80), interpolation=cv2.INTER_AREA).astype(np.float32)
    cells = small.reshape(8, 10, 8, 10, 3).transpose(0, 2, 1, 3, 4)  # [row, col, y, x, c]
    center = cells[:, :, 3:7, 3:7].mean(axis=(2, 3))  # [8, 8, 3]
    border = [cells[:, :, 0:2, 0:2], cells[:, :, 0:2, 8:10], cells[:, :, 8:10, 0:2], cells[:, :, 8:10, 8:10]]
    # Distância MÍNIMA do centro aos quatro cantos: rótulos de coordenada contaminam no máximo
    # dois cantos e um destaque pinta a casa inteira; um objeto sobre o centro (até um disco
    # inscrito) deixa os quatro cantos com a cor do fundo.
    dist = np.min(
        np.stack([np.linalg.norm(center - p.mean(axis=(2, 3)), axis=2) for p in border]), axis=0
    )  # [row, col], row 0 = topo da imagem
    dist_k = dist[::-1].reshape(64)  # tile k = rank*8 + file, rank 0 = base da imagem
    empty = image_probs.argmax(axis=1) == 0
    return np.asarray(empty & (dist_k > ANOMALY_RGB_DISTANCE))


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

    def _arbitrate(
        self, gray: np.ndarray, small: np.ndarray, corners: BoardCorners, scale: float
    ) -> Detection:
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
        suspect = empty_square_anomalies(image, corners, probs) if image.ndim == 3 else None
        if suspect is not None and suspect.any():
            # Casa "vazia" com conteúdo no centro diferente das bordas: provável oclusão
            # (cursor, seta, peça arrastada). A distribuição é achatada: a reconciliação legal
            # passa a depender das demais casas e a observação deixa de ser confiável.
            uniform = np.full(probs.shape[1], 1.0 / probs.shape[1], dtype=probs.dtype)
            probs = probs.copy()
            probs[suspect] = 0.3 * probs[suspect] + 0.7 * uniform
        obs = self.build_observation(probs, frame_id, corners, orientation)
        if suspect is not None and suspect.any():
            obs = dataclasses.replace(
                obs,
                is_occluded=True,
                warnings=(*obs.warnings, f"possível oclusão em {int(suspect.sum())} casa(s)"),
            )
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
        guess = guess_orientation(image_labels)  # sempre: o controlador confere a orientação travada
        if orientation is None:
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
            screen_orientation=guess.orientation,
            screen_orientation_confidence=guess.confidence,
        )
