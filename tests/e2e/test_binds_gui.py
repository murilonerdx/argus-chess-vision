"""GUI (offscreen): paleta de comandos, rebind ao vivo, conflitos, achar tabuleiro e modo vigia.

A tela é sempre FALSA (captura injetada com ``set_scan_fn``); a observação real é trocada por um
registro de chamadas, de modo que nenhum teste captura a tela de verdade.
"""

from __future__ import annotations

import random
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest

from argus.capture.board_finder import find_on_screen
from argus.capture.monitors import MonitorInfo
from argus.domain.types import Region
from tests.binds_screens import background, iou, paste_board

pytestmark = pytest.mark.gui

CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
# monitor falso longe da janela do ARGUS (coordenadas físicas): nada fica "sob" a janela
FAR = MonitorInfo("fake:1", 5000, 0, 1920, 1080)


def _row(key: str) -> int:
    from argus.ui.main_window import PAGES

    return [k for k, _, _ in PAGES].index(key)


def _wait(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def win(qgui):
    from argus.bootstrap import Services
    from argus.ui.main_window import MainWindow

    w = MainWindow(Services())
    w.resize(1300, 860)
    w.show()
    w.activateWindow()
    QTest.qWaitForWindowActive(w, 2000)
    starts: list[Region | None] = []
    w.start_observation = lambda: starts.append(w.monitor.region)  # type: ignore[method-assign]
    w.starts = starts  # type: ignore[attr-defined]
    try:
        yield w
    finally:
        w.set_watch_mode(False)
        w.close()


def _fake_screen(seed: int, with_board: bool = True):
    rng = random.Random(seed)
    screen = background(rng)
    placed = paste_board(screen, rng, 900, 300, 420, "green", plies=14) if with_board else None
    return screen, placed


def test_palette_opens_with_ctrl_k_and_runs_action(qgui, win):
    QTest.keyClick(win, Qt.Key.Key_K, CTRL)
    assert _wait(qgui, win.command_palette.isVisible, 2)
    ids = win.command_palette.visible_ids()
    assert ids[0] == "select_region" and "page:settings" in ids and "command_palette" not in ids
    QTest.keyClicks(win.command_palette.edit, "nova part")
    assert win.command_palette.visible_ids()[0] == "new_lab_game"
    QTest.keyClick(win.command_palette.edit, Qt.Key.Key_Return)
    assert not win.command_palette.isVisible()
    assert win.nav.currentRow() == _row("sandbox")  # Laboratório, com partida nova
    # páginas também: setas + Enter, e Esc fecha sem executar
    win.open_palette()
    QTest.keyClicks(win.command_palette.edit, "configuracoes")
    QTest.keyClick(win.command_palette.edit, Qt.Key.Key_Return)
    assert win.nav.currentRow() == _row("settings")
    win.open_palette()
    QTest.keyClicks(win.command_palette.edit, "monitor")
    QTest.keyClick(win.command_palette.edit, Qt.Key.Key_Escape)
    assert not win.command_palette.isVisible() and win.nav.currentRow() == _row("settings")


def test_rebind_live_and_conflict_in_settings(qgui, win):
    page = win.settings_page
    win.goto("settings")
    page.key_edits["command_palette"].setKeySequence(QKeySequence("Ctrl+J"))
    assert page.keys_warn.text() == ""
    page.apply_keys()
    assert win.services.settings.extra["bindings"]["command_palette"]["seq"] == "Ctrl+J"
    assert win.shortcuts.sequence("command_palette") == "Ctrl+J"
    QTest.keyClick(win, Qt.Key.Key_K, CTRL)
    qgui.processEvents()
    assert not win.command_palette.isVisible()  # o atalho antigo deixou de valer na hora
    QTest.keyClick(win, Qt.Key.Key_J, CTRL)
    assert _wait(qgui, win.command_palette.isVisible, 2)
    win.command_palette.close()
    # conflito: Exportar PGN em Ctrl+R (já é de Selecionar região) e uma tecla fixa (F12)
    page.key_edits["export_pgn"].setKeySequence(QKeySequence("Ctrl+R"))
    page.key_edits["pause_resume"].setKeySequence(QKeySequence("F12"))
    warn = page.keys_warn.text()
    assert "Selecionar região" in warn and "F12" in warn and "PARAR" in warn
    assert "#f0564f" in page.key_edits["export_pgn"].styleSheet()
    msgs: list[str] = []
    win.shortcuts.warning.connect(msgs.append)
    page.apply_keys()
    assert {p.action_id for p in win.shortcuts.last_problems} == {"export_pgn", "pause_resume"}
    assert win.shortcuts.sequence("export_pgn") == "" and win.shortcuts.sequence("select_region") == "Ctrl+R"
    assert len(msgs) == 2 and "Ctrl+R" in win.top_msg.text() + "".join(msgs)
    # restaurar padrões
    page.restore_default_keys()
    assert win.shortcuts.last_problems == [] and win.shortcuts.sequence("command_palette") == "Ctrl+K"
    assert win.services.settings.extra["bindings"] == {}


def test_find_board_shortcut_on_fake_screen_uses_the_confirm_path(qgui, win):
    screen, placed = _fake_screen(1)
    win.set_scan_fn(lambda: find_on_screen(lambda _m: screen, [FAR]))
    QTest.keyClick(win, Qt.Key.Key_F, CTRL | SHIFT)
    assert not win.monitor.find_btn.isEnabled()  # botão mostra "Procurando…"
    assert _wait(qgui, lambda: win.last_scan is not None, 30), "varredura não terminou"
    assert win.monitor.find_btn.isEnabled()
    region = win.monitor.region
    assert region is not None and region.monitor_id == "fake:1"
    board = win.last_scan.boards[0].board
    assert iou((board.left - 5000, board.top, board.width, board.height), placed.box()) >= 0.9
    assert region.left < board.left and region.right > board.right  # região com margem
    assert win.starts == [region]  # começou a observar como em "Confirmar e iniciar"
    assert (
        win.services.settings.last_region is not None
        and win.services.settings.last_region.left == region.left
    )
    assert "Tabuleiro achado" in win.top_msg.text()
    assert win.nav.currentRow() == _row("monitor")


def test_find_board_button_reports_nothing_found(qgui, win):
    screen, _ = _fake_screen(2, with_board=False)
    win.set_scan_fn(lambda: find_on_screen(lambda _m: screen, [FAR]))
    before = win.monitor.region  # a última região salva continua (testes anteriores podem tê-la gravado)
    win.monitor.find_btn.click()
    assert _wait(qgui, lambda: win.last_scan is not None, 30)
    assert win.monitor.region == before and win.starts == []
    assert "Nenhum tabuleiro achado" in win.top_msg.text()


def test_boards_under_argus_window_are_ignored(qgui, win):
    mine = win._window_region(win)
    if mine is None:
        pytest.skip("plataforma sem geometria de janela")
    mon = MonitorInfo("fake:own", mine.left, mine.top, 1920, 1080)
    rng = random.Random(4)
    screen = background(rng)
    paste_board(screen, rng, 40, 60, 300, "brown", plies=6)  # dentro da área da janela
    win.set_scan_fn(lambda: find_on_screen(lambda _m: screen, [mon]))
    win.find_board()
    assert _wait(qgui, lambda: win.last_scan is not None, 30)
    assert win.last_scan.dropped_own == 1 and win.last_scan.boards == []
    assert "sob a janela do ARGUS" in win.top_msg.text() and win.starts == []


def test_watch_mode_selects_after_two_scans_and_resumes(qgui, win):
    screen, placed = _fake_screen(3)
    state = {"board": True, "running": False}
    empty, _ = _fake_screen(5, with_board=False)
    win.set_scan_fn(lambda: find_on_screen(lambda _m: screen if state["board"] else empty, [FAR]))
    win.watch.is_busy = lambda: state["running"]  # type: ignore[method-assign]

    def started() -> None:
        win.starts.append(win.monitor.region)
        state["running"] = True

    win.start_observation = started  # type: ignore[method-assign]
    win.watch.set_interval(0.5)
    win.monitor.watch_cb.setChecked(True)  # opt-in pelo Monitor
    assert win.watch.enabled and win.services.settings.extra["watch_mode"] is True
    assert "Vigiando a tela" in win.monitor.watch_lbl.text()
    assert _wait(qgui, lambda: len(win.starts) == 1, 40), "vigia não selecionou o tabuleiro"
    assert win.watch.scans >= 2  # duas varreduras seguidas no mesmo lugar
    region = win.starts[0]
    assert region is not None and region.left - 5000 < placed.x
    # sessão rodando: o vigia não varre
    scans = win.watch.scans
    win.watch.tick()
    qgui.processEvents()
    assert win.watch.scans == scans and "observando" in win.monitor.watch_lbl.text()
    # o usuário para: o vigia volta, mas ignora o mesmo tabuleiro até ele sair do lugar
    state["running"] = False
    win._note_manual_stop()
    assert _wait(qgui, lambda: win.watch.scans >= scans + 3, 40)
    assert len(win.starts) == 1
    state["board"] = False  # o tabuleiro sumiu...
    n = win.watch.scans
    assert _wait(qgui, lambda: win.watch.scans >= n + 1, 20)
    state["board"] = True  # ...e voltou: nova partida, nova observação
    assert _wait(qgui, lambda: len(win.starts) == 2, 40)
    # PARAR desliga o vigia (toda automação para)
    state["running"] = False
    win.emergency_stop()
    assert not win.watch.enabled and not win.monitor.watch_cb.isChecked()
    assert win.services.settings.extra["watch_mode"] is False


def test_toggle_watch_shortcut(qgui, win):
    win.set_scan_fn(lambda: [])
    QTest.keyClick(win, Qt.Key.Key_V, CTRL | SHIFT)
    assert win.watch.enabled and win.monitor.watch_cb.isChecked()
    QTest.keyClick(win, Qt.Key.Key_V, CTRL | SHIFT)
    assert not win.watch.enabled
