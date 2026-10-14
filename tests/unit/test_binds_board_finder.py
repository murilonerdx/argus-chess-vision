"""Localizador de tabuleiros em tela inteira: temas, tamanhos, distratores, imagens reais e tempo."""

from __future__ import annotations

import json
import random
import statistics
import time

import chess
import cv2
import numpy as np
import pytest

from argus.capture.board_finder import BoardCandidate, board_region, find_boards, find_on_screen
from argus.capture.monitors import MonitorInfo
from argus.domain.types import Orientation
from tests.binds_screens import THEMES, background, iou, paste_board, screen_with_boards
from tests.conftest import FIXTURES

pytestmark = pytest.mark.gui  # pinta telas sintéticas com o Qt (offscreen)

SCREENS = [
    (1, [480]),
    (2, [140, 600]),
    (3, [320, 220, 760]),
    (4, [1000]),
    (5, [124, 400]),
    (6, [256, 256, 256]),
    (7, [900, 160]),
    (8, [560, 130]),
    (9, [130, 180, 350]),
    (10, [700, 300]),
    (11, [120, 136, 150, 200]),
    (12, [333, 640]),
]


def _assert_found_exactly(res: list[BoardCandidate], boxes: list[tuple[int, int, int, int]]) -> None:
    for box in boxes:
        best = max((iou(box, r.as_tuple()[:4]) for r in res), default=0.0)
        assert best >= 0.9, f"tabuleiro {box} não achado (melhor IoU {best:.2f}); achados {res}"
    extra = [r for r in res if max((iou(b, r.as_tuple()[:4]) for b in boxes), default=0.0) < 0.5]
    assert not extra, f"falsos positivos: {extra}"


@pytest.mark.parametrize(("seed", "sizes"), SCREENS)
def test_synthetic_screens_iou(qgui, seed, sizes):
    screen, placed = screen_with_boards(seed, sizes)
    res = find_boards(screen)
    _assert_found_exactly(res, [p.box() for p in placed])
    assert all(0 < r.score <= 1 for r in res)


def test_every_theme_and_orientation(qgui):
    rng = random.Random(42)
    screen = background(rng)
    boxes = []
    for i, theme in enumerate(THEMES):
        for j, orient in enumerate(Orientation):
            size = 150 + 70 * i + 30 * j
            x, y = 20 + 470 * i, 40 + 520 * j
            boxes.append(
                paste_board(screen, rng, x, y, size, theme, orient, coordinates=(i + j) % 2 == 0).box()
            )
    _assert_found_exactly(find_boards(screen), boxes)


@pytest.mark.parametrize("seed", range(20, 32))
def test_no_false_positive_without_board(qgui, seed):
    assert find_boards(background(random.Random(seed))) == []


def test_grids_that_do_not_alternate_or_do_not_end_are_rejected(qgui):
    rng = random.Random(7)
    screen = background(rng, distractors=False)
    # planilha com células quadradas do tamanho de casas (grade sem alternância de cor)
    from tests.binds_screens import spreadsheet

    screen[100:420, 100:420] = spreadsheet(320, 320, 40, 40, False, rng)
    # fundo de "transparência" de editor de imagem: xadrez de 16 px muito maior que 8x8
    yy, xx = np.mgrid[0:400, 0:640]
    checker = np.where(((yy // 16 + xx // 16) % 2 == 0)[..., None], 204, 255).astype(np.uint8)
    screen[100:500, 600:1240] = np.repeat(checker, 3, axis=2)
    # tabuleiro 10x10 de damas (o padrão continua além de 8 casas)
    yy, xx = np.mgrid[0:500, 0:500]
    dama = np.where(((yy // 50 + xx // 50) % 2 == 0)[..., None], (240, 217, 181), (181, 136, 99))
    screen[540:1040, 1300:1800] = dama.astype(np.uint8)
    assert find_boards(screen) == []


def test_board_cut_by_screen_edge_is_not_reported(qgui):
    rng = random.Random(3)
    screen = background(rng)
    full = background(rng, 1920, 1300)
    paste_board(full, rng, 700, 0, 640, "brown", plies=10)
    shown = full[40:1120].copy()  # a primeira fileira fica pela metade, acima da tela
    placed = paste_board(screen, rng, 80, 300, 320, "green", plies=12)
    shown[300:620, 80:400] = screen[300:620, 80:400]
    res = find_boards(shown)
    _assert_found_exactly(res, [placed.box()])


@pytest.mark.parametrize("distortion", ["jpeg70", "downscale0.8"])
def test_distorted_screens(qgui, distortion):
    screen, placed = screen_with_boards(77, [480, 200])
    boxes = [p.box() for p in placed]
    if distortion == "jpeg70":
        _ok, enc = cv2.imencode(".jpg", screen[:, :, ::-1], [cv2.IMWRITE_JPEG_QUALITY, 70])
        screen = cv2.imdecode(enc, cv2.IMREAD_COLOR)[:, :, ::-1].copy()
    else:  # tela com escala de exibição: casas fracionárias e bordas suavizadas
        screen = cv2.resize(screen, None, fx=0.8, fy=0.8, interpolation=cv2.INTER_AREA)
        boxes = [(round(b[0] * 0.8), round(b[1] * 0.8), round(b[2] * 0.8), round(b[3] * 0.8)) for b in boxes]
    _assert_found_exactly(find_boards(screen), boxes)


def test_grayscale_input_and_small_images(qgui):
    rng = random.Random(1)
    screen = background(rng, 900, 700, distractors=False)
    p = paste_board(screen, rng, 300, 200, 300, "slate", plies=6)
    gray = cv2.cvtColor(screen, cv2.COLOR_RGB2GRAY)
    _assert_found_exactly(find_boards(gray), [p.box()])
    assert find_boards(np.zeros((60, 60, 3), np.uint8)) == []


def test_full_hd_scan_is_fast(qgui):
    """Meta do recurso: < 1,5 s numa tela 1920x1080 em CPU (mediana de 3 varreduras)."""
    screen, placed = screen_with_boards(5, [124, 400])
    times = []
    for _ in range(3):
        t0 = time.perf_counter()
        res = find_boards(screen)
        times.append(time.perf_counter() - t0)
    _assert_found_exactly(res, [p.box() for p in placed])
    assert statistics.median(times) < 1.5, times


def test_find_on_screen_maps_to_physical_regions_with_margin(qgui):
    rng = random.Random(11)
    left = background(rng)
    right = background(rng)
    pl = paste_board(left, rng, 1500, 600, 400, "blue", plies=8)
    pr = paste_board(right, rng, 2, 300, 256, "brown", plies=8)  # encostado na borda esquerda
    mons = [MonitorInfo("fake:1", -1920, 0, 1920, 1080), MonitorInfo("fake:2", 0, 0, 1920, 1080, True)]
    shots = {"fake:1": left, "fake:2": right}
    found = find_on_screen(lambda m: shots[m.monitor_id], mons)
    assert len(found) == 2
    by_mon = {f.region.monitor_id: f for f in found}
    a, b = by_mon["fake:1"], by_mon["fake:2"]
    assert iou((a.board.left + 1920, a.board.top, a.board.width, a.board.height), pl.box()) >= 0.9
    assert a.region.left < a.board.left and a.region.right > a.board.right  # margem
    assert a.region.left >= -1920 and a.region.bottom <= 1080
    assert b.region.left == 0  # margem presa ao monitor
    assert iou((b.board.left, b.board.top, b.board.width, b.board.height), pr.box()) >= 0.9


def test_find_on_screen_survives_capture_failure(qgui):
    def boom(_m: MonitorInfo) -> np.ndarray:
        raise OSError("sem acesso à tela")

    assert find_on_screen(boom, [MonitorInfo("x", 0, 0, 800, 600)]) == []


def test_board_region_clips_to_monitor():
    mon = MonitorInfo("m", 100, 50, 800, 600)
    r = board_region(mon, BoardCandidate(780 - 400, 0, 400, 400, 1.0))
    assert r.monitor_id == "m" and r.top == 50 and r.left == 100 + 380 - 16
    assert r.right <= 900 and r.bottom == 50 + 416


EXT = FIXTURES / "external" / "fenshot"
REAL_TRUTH = {
    "chesscom-italian-white.png": [(222, 66, 768, 768)],
    "lichess-italian-black.png": [(378, 65, 696, 696)],
    "lichess-italian-horsey.png": [(378, 65, 696, 696)],
    "lichess-queens-only-board-marble.png": [(378, 65, 696, 696)],
    "pale-blue-tds-board.png": [(320, 136, 562, 562)],
    "reddit-page-board.png": [(304, 253, 981, 981)],
    # o tabuleiro da direita está cortado pela borda de cima: não deve ser oferecido
    "whole-screen-two-boards.png": [(17, 128, 340, 340)],
    "reddit-chrome-no-board.png": [],
}


@pytest.mark.skipif(not (EXT / "testset-manifest.json").is_file(), reason="rode scripts/fetch_fixtures.py")
def test_real_screenshots():
    manifest = json.loads((EXT / "testset-manifest.json").read_text())
    assert set(REAL_TRUTH) - {"reddit-chrome-no-board.png"} <= set(manifest)
    for name, boxes in REAL_TRUTH.items():
        rgb = cv2.imread(str(EXT / name), cv2.IMREAD_COLOR)[:, :, ::-1].copy()
        _assert_found_exactly(find_boards(rgb), boxes)


@pytest.mark.skipif(not (EXT / "testset-manifest.json").is_file(), reason="rode scripts/fetch_fixtures.py")
def test_real_screenshot_inside_a_bigger_desktop(qgui):
    rng = random.Random(9)
    desk = background(rng)
    shot = cv2.imread(str(EXT / "lichess-italian-black.png"), cv2.IMREAD_COLOR)[:, :, ::-1]
    desk[100 : 100 + 900, 400 : 400 + 1440] = shot
    _assert_found_exactly(find_boards(desk), [(778, 165, 696, 696)])


def test_start_position_renders_found_in_both_orientations(qgui):
    from argus.sandbox.render import render_board_rgb

    for orient in Orientation:
        rgb = render_board_rgb(chess.Board(), 360, orient, "green", margin=50, background="#ffffff")
        _assert_found_exactly(find_boards(rgb), [(50, 50, 360, 360)])
