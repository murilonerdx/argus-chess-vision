"""Paridade do port Python com os goldens do fenshot (scoriiu/fenshot @204f4ae, MIT)."""

from __future__ import annotations

import json

import numpy as np

from argus.domain.types import BoardCorners
from argus.vision.board_locator import find_chessboard_corners, js_round
from argus.vision.grid import TILE_INPUT_SIZE, extract_tiles
from tests.conftest import FIXTURES

GOLD = FIXTURES / "fenshot_golden"


def _golden_gray():
    meta = json.loads((GOLD / "example-meta.json").read_text())
    data = np.fromfile(GOLD / "example-gray.u8.bin", dtype=np.uint8).astype(np.float32)
    return meta, data.reshape(meta["height"], meta["width"])


def test_detector_reproduces_reference_corners():
    meta, gray = _golden_gray()
    c = find_chessboard_corners(gray)
    assert c is not None
    for got, exp in zip(c.as_tuple(), meta["corners"], strict=True):
        assert abs(got - exp) <= 2


def test_tiles_match_pil_bilinear_goldens():
    meta, gray = _golden_gray()
    tiles = extract_tiles(gray, BoardCorners(*meta["corners"]))
    golden = np.fromfile(GOLD / "example-tiles.f32.bin", dtype=np.float32).reshape(64, TILE_INPUT_SIZE)
    diff = np.abs(tiles - golden)
    # mesmos limites do teste upstream (board-scan.test.ts)
    assert diff.mean() < 0.01
    assert diff.max() < 0.25


def test_golden_end_to_end(recognizer):
    from argus.domain.types import Orientation

    meta, gray = _golden_gray()
    obs = recognizer.observe(gray, orientation=Orientation.WHITE_BOTTOM)
    assert obs is not None
    assert obs.raw_piece_placement == meta["expectedFen"]
    assert obs.confidence > 0.7
    assert obs.mean_confidence > 0.9


def test_uniform_and_tiny_images_have_no_board():
    assert find_chessboard_corners(np.full((400, 400), 90, np.float32)) is None
    assert find_chessboard_corners(np.zeros((16, 16), np.float32)) is None


def test_js_round_semantics():
    assert js_round(2.5) == 3
    assert js_round(-2.5) == -2
    assert js_round(0.49) == 0


def test_extract_tiles_shape_and_range_out_of_bounds():
    img = np.full((100, 100), 128, np.float32)
    tiles = extract_tiles(img, BoardCorners(-10, -10, 110, 110))
    assert tiles.shape == (64, TILE_INPUT_SIZE)
    assert tiles.min() >= 0 and tiles.max() <= 1
