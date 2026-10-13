"""Configuração global: Qt offscreen, diretório de dados isolado e marcadores condicionais."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ARGUS_DATA_DIR", tempfile.mkdtemp(prefix="argus-test-"))

import chess
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def _stockfish_available() -> bool:
    from argus.chess.stockfish_client import find_stockfish

    return find_stockfish() is not None


HAS_STOCKFISH = _stockfish_available()


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip_sf = pytest.mark.skip(reason="Stockfish não encontrado (defina ARGUS_STOCKFISH)")
    skip_win = pytest.mark.skip(reason="requer desktop Windows real")
    for item in items:
        if "stockfish" in item.keywords and not HAS_STOCKFISH:
            item.add_marker(skip_sf)
        if "windows" in item.keywords and sys.platform != "win32":
            item.add_marker(skip_win)


@pytest.fixture(scope="session")
def qgui():
    """QApplication única (renderização SVG e widgets)."""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(scope="session")
def classifier():
    from argus.vision.onnx_classifier import OnnxTileClassifier

    return OnnxTileClassifier()


@pytest.fixture(scope="session")
def recognizer(classifier):
    from argus.vision.recognizer import BoardRecognizer

    return BoardRecognizer(classifier)


def probs_for_board(
    board: chess.Board, p: float = 0.97, overrides: dict[int, dict[str, float]] | None = None
):
    """Probabilidades [64,13] (ordem a1..h8) concentradas na colocação de ``board``."""
    from argus.domain.types import NUM_CLASSES, PIECE_LABELS

    probs = np.full((64, NUM_CLASSES), (1 - p) / (NUM_CLASSES - 1), dtype=np.float32)
    for sq in range(64):
        piece = board.piece_at(sq)
        label = piece.symbol() if piece else "1"
        probs[sq, PIECE_LABELS.index(label)] = p
    for sq, dist in (overrides or {}).items():
        probs[sq, :] = 1e-4
        for label, v in dist.items():
            probs[sq, PIECE_LABELS.index(label)] = v
        probs[sq] /= probs[sq].sum()
    return probs
