"""Laboratório: vantagem, Chess960, Maia, personalidade, nivelamento e progresso (GUI offscreen)."""

from __future__ import annotations

import time

import chess
import pytest

pytestmark = [pytest.mark.stockfish, pytest.mark.slow]


def _wait(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def lab(qgui):
    win, page = _window(qgui)
    try:
        yield win, page
    finally:
        win.sessions.stop()
        win.close()


def _window(qgui):
    from argus.bootstrap import Services
    from argus.ui.main_window import MainWindow

    services = Services()
    services.settings.stable_frames = 2
    win = MainWindow(services)
    win.resize(1300, 900)
    win.show()
    win.goto("sandbox")
    page = win.sandbox
    page.source.setCurrentIndex(1)  # renderização interna
    page.opp_time.setValue(0.02)
    page.color.setCurrentIndex(0)
    return win, page


@pytest.mark.parametrize("start", ["Vantagem: sem dama", "Chess960 (sem roque)"])
def test_agent_plays_from_special_starts(qgui, lab, start):
    win, page = lab
    page.start_kind.setCurrentText(start)
    page.agent_level.setCurrentIndex(page.agent_level.findData("custom"))
    page.agent_strength.setValue(60)
    page.agent_pers.setCurrentIndex(page.agent_pers.findData("atacante"))
    page.start_agent()
    ctrl = win.sessions.controller
    assert ctrl is not None and page.agent_running
    start_board = page.game.start_board
    if start.startswith("Vantagem"):
        assert start_board.piece_at(chess.D1) is None  # o agente (Brancas) joga sem dama
    assert _wait(qgui, lambda: ctrl.verified_moves >= 2, 60), [m for m in page.agent_msg.text()]
    assert ctrl.config.move_policy is not None and ctrl.config.move_policy.label == "Força 60 · Atacante"
    assert page.game.stats.rejected_actions == 0
    assert page.narration.text()  # narração do último lance
    win.sessions.stop()
    win.close()


def test_maia_agent_and_clock(qgui, lab):
    from argus.chess.maia import available_ratings

    if 1500 not in available_ratings():
        pytest.skip("Maia não instalado (lc0 + pesos)")
    win, page = lab
    page.agent_level.setCurrentIndex(page.agent_level.findData("maia-1500"))
    page.time_ctrl.setCurrentText("3 + 2 (blitz)")
    msgs: list[str] = []
    win.sessions.bridge.message.connect(lambda _l, t: msgs.append(t))
    page.start_agent()
    ctrl = win.sessions.controller
    assert ctrl is not None
    assert _wait(qgui, lambda: ctrl.verified_moves >= 2, 60)
    assert any(m.startswith("Agente (Maia 1500 (humano))") for m in msgs)
    assert page.game.clock is not None and "Brancas" in page.clock_lbl.text()
    left = page.game.remaining(chess.WHITE)
    moves = len(page.game.board.move_stack)
    assert left is not None and 0 < left <= 180 + 2 * moves  # 3 min + 2 s de incremento por lance
    win.sessions.stop()
    win.close()


def test_finished_human_game_updates_rating_achievements_and_adapts(qgui, lab):
    from argus.storage.progress import YOU

    win, page = lab
    page.opp_kind.setCurrentIndex(1)  # você joga contra o agente
    page.agent_level.setCurrentIndex(page.agent_level.findData("custom"))
    page.agent_strength.setValue(50)
    page.adaptive.setChecked(True)
    before, _ = page.progress.rating(YOU)
    page.start_agent()
    ctrl = win.sessions.controller
    assert ctrl is not None
    # Fim de partida em que VOCÊ (Pretas) dá mate: o agente perde -> fica mais forte no nivelamento
    mate = chess.Board()
    for san in ("f3", "e5", "g4", "Qh4#"):
        mate.push_san(san)
    page._finished.append((mate, chess.WHITE, "0-1"))
    assert _wait(qgui, lambda: "Resumo da partida" in page.summary_lbl.text(), 5)
    after, _ = page.progress.rating(YOU)
    assert after > before
    assert "Primeira vitória" in page.summary_lbl.text() or "first_win" in page.progress.achievements()
    assert page.agent_strength.value() > 50 and "Nivelamento" in page.agent_msg.text()
    assert ctrl.config.move_policy.strength.key == f"forca-{page.agent_strength.value()}"
    win.sessions.stop()
    win.close()
