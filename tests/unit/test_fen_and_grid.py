from __future__ import annotations

import chess
import numpy as np
import pytest

from argus.chess.fen import (
    START_PLACEMENT,
    FenMetadata,
    compose_fen,
    flip_placement,
    guess_orientation,
    labels_to_placement,
    placement_problems,
    placement_to_labels,
    plausible_castling,
)
from argus.domain.types import BoardCorners, Orientation, square_index, square_name
from argus.vision.grid import BoardGeometry, board_to_tiles, reorder_image_to_canonical


def test_labels_roundtrip():
    for fen in (START_PLACEMENT, "8/8/8/8/8/8/8/8", "r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R"):
        assert labels_to_placement(placement_to_labels(fen)) == fen


def test_placement_errors():
    with pytest.raises(ValueError):
        placement_to_labels("8/8/8")
    with pytest.raises(ValueError):
        placement_to_labels("9/8/8/8/8/8/8/8")


def test_flip_is_involution_and_matches_upstream():
    assert flip_placement(flip_placement(START_PLACEMENT)) == START_PLACEMENT
    assert flip_placement(START_PLACEMENT) == "RNBKQBNR/PPPPPPPP/8/8/8/8/pppppppp/rnbkqbnr"


def test_orientation_guess():
    g = guess_orientation(placement_to_labels(START_PLACEMENT))
    assert g.orientation == Orientation.WHITE_BOTTOM and g.confidence > 0.9
    black_pov = placement_to_labels("2K2R2/1P5P/1bPr2P1/4p3/8/7N/pp6/1k6")
    assert guess_orientation(black_pov).orientation == Orientation.BLACK_BOTTOM
    # sem sinal: nunca afirma com confiança
    assert guess_orientation(placement_to_labels("8/8/8/8/8/8/8/8")).confidence == 0.5


def test_problems_flag_but_never_fix():
    assert placement_problems(START_PLACEMENT) == []
    probs = placement_problems("8/8/8/8/8/8/8/8")
    assert "0 reis brancos" in probs and "0 reis pretos" in probs
    assert "peão na primeira/última fileira" in placement_problems("P3k3/8/8/8/8/8/8/4K3")
    assert "reis adjacentes" in placement_problems("8/8/8/8/8/8/3k4/4K3")


def test_castling_is_upper_bound_only():
    assert plausible_castling(START_PLACEMENT) == "KQkq"
    assert plausible_castling("4k3/8/8/8/8/8/8/4K2R") == "K"
    assert plausible_castling("8/8/8/8/8/8/8/K6k") == "-"


def test_compose_fen():
    fen = compose_fen(START_PLACEMENT, FenMetadata(chess.BLACK, "KQ", "-", 3, 10))
    assert fen == f"{START_PLACEMENT} b KQ - 3 10"


def test_square_index_names():
    assert square_name(0) == "a1" and square_name(63) == "h8"
    assert square_index("e4") == chess.E4


@pytest.mark.parametrize("orientation", list(Orientation))
def test_geometry_roundtrip(orientation):
    g = BoardGeometry(BoardCorners(10, 20, 410, 420), orientation)
    for sq in range(64):
        x, y = g.square_center(sq)
        assert g.square_at(x, y) == sq
    a1 = g.square_center(chess.A1)
    if orientation == Orientation.WHITE_BOTTOM:
        assert a1[0] < 60 and a1[1] > 380
    else:
        assert a1[0] > 360 and a1[1] < 80
    assert g.square_at(0, 0) is None


def test_board_to_tiles_order_a1_bottom_left():
    board = np.zeros((256, 256), np.float32)
    board[224:256, 0:32] = 1.0  # canto inferior esquerdo = tile 0 (a1 visual)
    board[0:32, 224:256] = 0.5  # canto superior direito = tile 63
    t = board_to_tiles(board)
    assert t[0].mean() == 1.0 and t[63].mean() == 0.5 and t[7].mean() == 0


def test_reorder_canonical():
    arr = np.arange(64)
    assert reorder_image_to_canonical(arr, Orientation.WHITE_BOTTOM)[0] == 0
    assert reorder_image_to_canonical(arr, Orientation.BLACK_BOTTOM)[0] == 63
