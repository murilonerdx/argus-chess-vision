"""Reconhecimento ponta a ponta em imagens com FEN conhecido (sintéticas e capturas reais)."""

from __future__ import annotations

import json
import random

import chess
import cv2
import numpy as np
import pytest

from argus.chess.fen import placement_to_labels
from argus.domain.types import BoardCorners, Orientation
from argus.observability.benchmarks import random_position
from tests.conftest import FIXTURES

MARGIN = 20


def _render(qgui, board, size=400, orientation=Orientation.WHITE_BOTTOM, theme="brown", **kw):
    from argus.sandbox.render import render_board_rgb

    return render_board_rgb(board, size, orientation, theme, margin=MARGIN, **kw)


@pytest.mark.parametrize("theme", ["brown", "green", "blue", "slate"])
def test_synthetic_boards_exact_with_auto_detection(qgui, recognizer, theme):
    rng = random.Random(theme)
    for i in range(6):
        b = random_position(rng)
        orient = Orientation.WHITE_BOTTOM if i % 2 == 0 else Orientation.BLACK_BOTTOM
        img = _render(
            qgui, b, 360 + 40 * i, orient, theme, highlights=(rng.randrange(64),), coordinates=i % 3 == 0
        )
        obs = recognizer.observe(img, orientation=orient)  # sem caixa: detecção automática da grade
        assert obs is not None, "grade não encontrada"
        assert obs.raw_piece_placement == b.board_fen()
        assert obs.reliable


def test_orientation_detected_from_start_positions(qgui, recognizer):
    for orient in Orientation:
        obs = recognizer.observe(_render(qgui, chess.Board(), orientation=orient))
        assert obs is not None and obs.orientation == orient and obs.orientation_confidence > 0.9


@pytest.mark.parametrize("distortion", ["jpeg60", "blur", "jitter3", "downscale"])
def test_distortions(qgui, recognizer, distortion):
    rng = random.Random(distortion)
    size = 400
    for _ in range(5):
        b = random_position(rng)
        img = _render(qgui, b, size)
        corners = BoardCorners(MARGIN, MARGIN, MARGIN + size, MARGIN + size)
        if distortion == "jpeg60":
            _ok, enc = cv2.imencode(".jpg", img[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 60])
            img = cv2.imdecode(enc, cv2.IMREAD_COLOR)[:, :, ::-1].copy()
        elif distortion == "blur":
            img = cv2.GaussianBlur(img, (3, 3), 1.0)
        elif distortion == "jitter3":
            corners = BoardCorners(MARGIN + 3, MARGIN - 3, MARGIN + size + 3, MARGIN + size - 3)
        elif distortion == "downscale":
            img = cv2.resize(img, None, fx=0.55, fy=0.55, interpolation=cv2.INTER_AREA)
            corners = BoardCorners(*(v * 0.55 for v in corners.as_tuple()))
        obs = recognizer.observe(img, corners=corners, orientation=Orientation.WHITE_BOTTOM)
        assert obs is not None and obs.raw_piece_placement == b.board_fen()


def test_occlusion_is_flagged_not_hallucinated(qgui, recognizer):
    """Uma casa ocluída (ex.: cursor/peça arrastada) nunca produz leitura 'confiável' errada."""
    rng = random.Random(5)
    size = 400
    sq = size // 8
    bad_reliable = 0
    for _ in range(10):
        b = random_position(rng)
        img = _render(qgui, b, size).copy()
        x, y = MARGIN + rng.randrange(8) * sq, MARGIN + rng.randrange(8) * sq
        cv2.circle(img, (x + sq // 2, y + sq // 2), sq // 2, (128, 128, 128), -1)
        obs = recognizer.observe(img, corners=BoardCorners(MARGIN, MARGIN, MARGIN + size, MARGIN + size),
                                 orientation=Orientation.WHITE_BOTTOM)  # fmt: skip
        assert obs is not None
        if obs.raw_piece_placement != b.board_fen() and obs.reliable:
            bad_reliable += 1
    assert bad_reliable == 0


def test_template_baseline_same_theme_and_cross_theme(qgui):
    from argus.vision.grid import rgb_to_gray
    from argus.vision.recognizer import BoardRecognizer
    from argus.vision.templates import TemplateMatchClassifier

    size = 320
    corners = BoardCorners(MARGIN, MARGIN, MARGIN + size, MARGIN + size)
    tm = TemplateMatchClassifier()
    start = _render(qgui, chess.Board(), size)
    tm.calibrate(rgb_to_gray(start), corners, "".join(placement_to_labels(chess.STARTING_BOARD_FEN)))
    rec = BoardRecognizer(tm)
    rng = random.Random(1)
    exact = 0
    for _ in range(8):
        b = random_position(rng)
        obs = rec.observe(_render(qgui, b, size), corners=corners, orientation=Orientation.WHITE_BOTTOM)
        exact += obs is not None and obs.raw_piece_placement == b.board_fen()
    assert exact >= 7  # mesmo tema: baseline funciona
    other = rec.observe(_render(qgui, chess.Board(), size, theme="slate"), corners=corners,
                        orientation=Orientation.WHITE_BOTTOM)  # fmt: skip
    assert other is not None  # generalização entre temas é medida no benchmark, não assumida aqui


EXT = FIXTURES / "external" / "fenshot"


@pytest.mark.skipif(not (EXT / "testset-manifest.json").is_file(), reason="rode scripts/fetch_fixtures.py")
def test_real_screenshots_from_fenshot(recognizer):
    manifest = json.loads((EXT / "testset-manifest.json").read_text())
    for name, spec in manifest.items():
        rgb = cv2.imread(str(EXT / name))[:, :, ::-1].copy()
        obs = recognizer.observe(rgb)
        assert obs is not None, name
        if spec["expect"] == "match":
            assert obs.raw_piece_placement == spec["fen"], name
            assert obs.confidence > 0.7, name
            assert str(obs.orientation) == spec["orientation"], name
        else:
            assert not obs.reliable, name
    no_board = cv2.imread(str(EXT / "reddit-chrome-no-board.png"))[:, :, ::-1].copy()
    assert recognizer.observe(no_board) is None


def test_inference_is_batched_64(classifier):
    probs = classifier.predict_tiles(np.zeros((64, 1024), np.float32))
    assert probs.shape == (64, 13)
    assert np.allclose(probs.sum(axis=1), 1, atol=1e-3)
