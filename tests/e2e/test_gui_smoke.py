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


def _drag(widget, a, b):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    QTest.mousePress(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, a)
    QTest.mouseMove(widget, b)
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, b)


def test_region_overlay_confirm_button_only_mouse(qgui):
    """Confirmação sem teclado: arrastar + clicar no botão ✔ Confirmar e iniciar."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from argus.ui.components.region_overlay import RegionSelectionOverlay

    results = []
    ov = RegionSelectionOverlay(results.append)
    ov.show()
    o = ov._overlays[0]
    assert not o.toolbar.isVisible()  # sem seleção ainda
    _drag(o, QPoint(40, 60), QPoint(340, 330))
    assert o.toolbar.isVisible() and o.confirm_btn.isVisible()
    # a barra fica junto da seleção, dentro da tela
    assert o.rect().contains(o.toolbar.geometry())
    QTest.mouseClick(o.confirm_btn, Qt.MouseButton.LeftButton)
    assert results and isinstance(results[0], Region)
    assert results[0].width >= 300 and results[0].height >= 270


def test_region_overlay_cancel_button_and_enter(qgui):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    from argus.ui.components.region_overlay import RegionSelectionOverlay

    results = []
    ov = RegionSelectionOverlay(results.append)
    ov.show()
    o = ov._overlays[0]
    _drag(o, QPoint(10, 10), QPoint(200, 200))
    QTest.mouseClick(o.cancel_btn, Qt.MouseButton.LeftButton)
    assert results == [None]

    results2 = []
    ov2 = RegionSelectionOverlay(results2.append)
    ov2.show()
    o2 = ov2._overlays[0]
    _drag(o2, QPoint(10, 10), QPoint(200, 200))
    QTest.keyClick(o2, Qt.Key.Key_Return)
    assert results2 and results2[0] is not None


def test_region_overlay_selection_stays_clickable(qgui):
    """Interior da seleção com alfa > 0: no Windows, alfa 0 deixaria o clique atravessar."""
    from PySide6.QtCore import QPoint

    from argus.ui.components.region_overlay import RegionSelectionOverlay

    ov = RegionSelectionOverlay(lambda r: None)
    ov.show()
    o = ov._overlays[0]
    _drag(o, QPoint(50, 80), QPoint(250, 280))
    img = o.grab().toImage()
    dpr = img.devicePixelRatio()
    inside = img.pixelColor(int(150 * dpr), int(180 * dpr))
    assert inside.alpha() >= 1  # clicável
    assert inside.alpha() <= 3  # e visualmente transparente
    o.close()


def test_monitor_lists_candidates_and_follows_choice(qgui):
    """Monitor: candidatos com V/E/D e opções por estilo; clicar numa opção troca a seta e o plano."""
    from argus.bootstrap import Services
    from argus.chess.candidates import Option
    from argus.domain.types import ChessPosition, EngineAnalysis, EngineLine
    from argus.ui.main_window import MainWindow

    win = MainWindow(Services())
    win.show()
    mon = win.monitor
    mon.my_color_cb.setCurrentIndex(0)  # Brancas
    fen = "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 2 3"
    board = chess.Board(fen)
    lines = []
    for i, (uci, cp, wdl) in enumerate(
        [("d2d4", 40, (200, 700, 100)), ("c2c3", 35, (150, 820, 30)), ("c4f7", -30, (150, 400, 450))]
    ):
        lines.append(EngineLine(i + 1, (uci,), (board.san(chess.Move.from_uci(uci)),), cp, None, 14, wdl))
    mon._on_position(ChessPosition("pos1", fen, True, 1))
    mon._on_analysis(EngineAnalysis("pos1", fen, tuple(lines), 14, 1, 1, 1.0, "d2d4", True))
    panel = mon.candidates
    assert [c.san for c in panel.candidates] == ["d4", "c3", "Bxf7+"]
    assert panel.list.count() == 3
    assert "SUA VEZ" in mon.coach_head.text() and "d4" in mon.coach_head.text()
    assert mon.board.arrow == (chess.D2, chess.D4)
    assert len(mon.board.arrows) == 3 and len({x.color for x in mon.board.arrows}) == 3
    mon.arrows_cb.setCurrentIndex(1)  # só a escolhida
    assert len(mon.board.arrows) == 1
    mon.arrows_cb.setCurrentIndex(0)
    panel.option_buttons[Option.AGGRESSIVE].click()
    assert panel.chosen == "c4f7"
    assert mon.board.arrow == (chess.C4, chess.F7)
    assert "Bxf7+" in mon.coach_head.text() and "sacrifício" not in mon.coach_head.text()
    assert "V 15%" in mon.coach_detail.text()
    # Nova posição: escolha e lista são descartadas até chegar a análise dela
    board.push_san("d4")
    mon._on_position(ChessPosition("pos2", board.fen(), True, 2, "d2d4"))
    assert panel.candidates == () and panel.chosen is None
    win.close()
