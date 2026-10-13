from __future__ import annotations

import chess

from argus.domain.types import Region


def test_all_pages_open_and_stop_without_session(qgui):
    from argus.bootstrap import Services
    from argus.ui.main_window import PAGES, MainWindow

    win = MainWindow(Services())
    win.show()
    for key, _, _ in PAGES:
        win.goto(key)
        qgui.processEvents()
    win.emergency_stop()  # idempotente sem sessão
    win.monitor.set_region(Region("m", -100, 10, 300, 300))
    assert "300×300" in win.monitor.region_lbl.text()
    # Monitor não oferece autoplay: nenhum controle de execução existe na página
    assert not hasattr(win.monitor, "agent_controls")
    win.close()


def test_metadata_dialog_requires_side_to_move(qgui):
    from argus.ui.dialogs.metadata_dialog import MetadataDialog

    d = MetadataDialog("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R")
    d._accept()
    assert d.result_meta is None and "lado" in d.error.text()
    d.black.setChecked(True)
    d.castle["K"].setChecked(True)
    d._accept()
    assert d.result_meta is not None and d.result_meta.turn == chess.BLACK
    assert not d.result_meta.verified  # sem confirmação explícita
    assert d.result_meta.castling == "K"


def test_vision_page_recognizes_and_corrects(qgui):
    from argus.bootstrap import Services
    from argus.sandbox.render import render_board_rgb
    from argus.ui.pages.vision_page import VisionPage

    page = VisionPage(Services())
    page.set_image(render_board_rgb(chess.Board(), 320, margin=12))
    assert page.obs is not None and page.obs.raw_piece_placement == chess.STARTING_BOARD_FEN
    page.labels[chess.E2] = "1"
    page._render()
    assert "(corrigido)" in page.summary.text()
    page._calibrate_templates()
    assert page.templates.calibrated


def test_region_overlay_builds_regions(qgui):
    from PySide6.QtCore import QRectF

    from argus.ui.components.region_overlay import RegionSelectionOverlay

    results = []
    ov = RegionSelectionOverlay(results.append)
    assert ov._overlays
    o = ov._overlays[0]
    o.sel = QRectF(10, 20, 200, 150)
    o._confirm()
    assert results and isinstance(results[0], Region)
    assert results[0].width >= 200 and results[0].height >= 150
