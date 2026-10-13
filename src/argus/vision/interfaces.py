"""Interfaces dos backends de reconhecimento."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

import numpy as np


@runtime_checkable
class TileClassifier(Protocol):
    """Classifica 64 tiles (ordem da imagem: a1 visual no canto inferior-esquerdo).

    ``classify`` recebe a imagem em cinza (0..255) e a caixa do tabuleiro e devolve
    probabilidades [64, 13] na ordem de classes ``PIECE_LABELS``.
    """

    name: str

    def classify(self, gray: np.ndarray, corners: object) -> np.ndarray: ...


class ModelUnavailableError(RuntimeError):
    """Modelo ausente, corrompido (hash divergente) ou runtime indisponível."""
