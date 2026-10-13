"""Baseline de template matching calibrado a partir de UMA posição conhecida.

Uso pretendido: tabuleiros 2D bem alinhados cujo tema/peças/escala não mudam (ex.: o
tabuleiro do laboratório local). O usuário confirma uma posição conhecida (normalmente
a inicial) e o backend aprende um template médio por (classe, cor da casa). Classes que
não aparecem sobre uma das cores de casa (ex.: rei branco só em casa escura na posição
inicial) são sintetizadas transplantando os pixels da peça (máscara por diferença do
fundo) para o fundo da outra cor.

Não generaliza para outros temas — é justamente o que o benchmark compara contra a CNN.
"""

from __future__ import annotations

import numpy as np

from argus.domain.types import NUM_CLASSES, PIECE_LABELS, BoardCorners
from argus.vision.grid import TILE_PX, extract_tiles


def _square_is_light_image_order(k: int) -> bool:
    """Paridade de cor por posição VISUAL (independe da orientação: a casa inferior-esquerda é escura)."""
    rank, file = divmod(k, 8)
    return (rank + file) % 2 == 1


def _background(tile: np.ndarray) -> float:
    t = tile.reshape(TILE_PX, TILE_PX)
    border = np.concatenate([t[:2].ravel(), t[-2:].ravel(), t[:, :2].ravel(), t[:, -2:].ravel()])
    return float(np.median(border))


class TemplateMatchClassifier:
    name = "templates"

    def __init__(self, temperature: float = 0.004) -> None:
        self.temperature = temperature
        self._templates: np.ndarray | None = None  # [2, 13, 1024]

    @property
    def calibrated(self) -> bool:
        return self._templates is not None

    def calibrate(self, gray: np.ndarray, corners: BoardCorners, image_order_labels: str) -> None:
        """``image_order_labels``: 64 rótulos (``PIECE_LABELS``) na ordem da IMAGEM (a1 visual = índice 0)."""
        if len(image_order_labels) != 64:
            raise ValueError("São necessários 64 rótulos")
        tiles = extract_tiles(gray, corners)
        sums = np.zeros((2, NUM_CLASSES, tiles.shape[1]), dtype=np.float64)
        counts = np.zeros((2, NUM_CLASSES), dtype=np.int64)
        for k, label in enumerate(image_order_labels):
            c = PIECE_LABELS.index(label)
            light = int(_square_is_light_image_order(k))
            sums[light, c] += tiles[k]
            counts[light, c] += 1
        if np.min(counts[:, 0]) == 0:
            raise ValueError("Calibração requer casas vazias claras e escuras")
        templates = np.zeros_like(sums)
        bg = np.zeros(2)
        for light in (0, 1):
            empty = sums[light, 0] / counts[light, 0]
            templates[light, 0] = empty
            bg[light] = _background(empty)
        for c in range(1, NUM_CLASSES):
            for light in (0, 1):
                if counts[light, c]:
                    templates[light, c] = sums[light, c] / counts[light, c]
            for light in (0, 1):
                other = 1 - light
                if counts[light, c] == 0 and counts[other, c]:
                    src = templates[other, c]
                    mask = np.abs(src - bg[other]) > 0.04
                    synth = templates[light, 0].copy()
                    synth[mask] = src[mask]
                    templates[light, c] = synth
                elif counts[light, c] == 0:
                    templates[light, c] = np.nan  # classe nunca vista: nunca será escolhida
        self._templates = templates.astype(np.float32)

    def classify(self, gray: np.ndarray, corners: object) -> np.ndarray:
        if self._templates is None:
            raise RuntimeError("TemplateMatchClassifier não calibrado")
        assert isinstance(corners, BoardCorners)
        tiles = extract_tiles(gray, corners)
        light = np.array([_square_is_light_image_order(k) for k in range(64)], dtype=np.int64)
        tmpl = self._templates[light]  # [64, 13, 1024]
        mse = np.nanmean((tmpl - tiles[:, None, :]) ** 2, axis=2)
        mse = np.where(np.isnan(self._templates[light, :, 0]), np.inf, mse)
        logits = -mse / self.temperature
        logits -= logits.max(axis=1, keepdims=True)
        e = np.exp(logits)
        return np.asarray(e / e.sum(axis=1, keepdims=True), dtype=np.float32)
