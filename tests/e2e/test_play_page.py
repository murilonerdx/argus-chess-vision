"""Jogar & Treinar: torneio entre personalidades, rating/conquistas e Táticas & Finais."""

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
        time.sleep(0.02)
    return False


@pytest.fixture
def play(qgui):
    from argus.bootstrap import Services
    from argus.ui.main_window import MainWindow

    win = MainWindow(Services())
    win.resize(1300, 900)
    win.show()
    win.goto("play")
    try:
        yield win, win.play
    finally:
        win.play.shutdown()
        win.close()


def test_tournament_between_personalities(qgui, play):
    _win, page = play
    for key, cb in page.tour_checks.items():
        cb.setChecked(key in ("atacante", "muralha", "caotico"))
    for cb in page.tour_maia.values():
        cb.setChecked(False)
    page.tour_games.setValue(1)
    page.tour_time.setValue(0.02)
    page.tour_strength.setValue(40)
    assert [b.name for b in page.tournament_bots()] == ["Atacante 40", "Muralha 40", "Caótico 40"]
    page.start_tournament()
    assert _wait(qgui, lambda: page.tour_start.isEnabled(), 240), "torneio não terminou"
    res = page.last_tournament
    assert not res.cancelled and len(res.games) == 3
    assert sum(s.points for s in res.standings) == pytest.approx(3.0)
    assert page.tour_table.rowCount() == 3 and "Campeão" in page.tour_msg.text()
    assert "tournament" in page.progress.achievements()
    names = {n for n, _, _ in page.progress.leaderboard()}
    assert {"Atacante 40", "Muralha 40", "Caótico 40"} <= names


def test_puzzle_from_your_mistake(qgui, play):
    _win, page = play
    assert page.tabs.tabText(2) == "Táticas & Finais"
    pz_tab = page.tactics
    b = chess.Board()
    for s in ("f3", "e5"):
        b.push_san(s)
    page.progress.add_puzzle(b.fen(), "e2e4", ["e2e4", "e2e3"], "g4", 900, "teste")
    pz_tab._pz_queue = [p for p in page.progress.puzzles() if p.fen == b.fen()]
    pz_tab.next_puzzle()
    assert pz_tab._pz is not None and "Brancas" in pz_tab.pz_head.text() and "g4" in pz_tab.pz_detail.text()
    # lance errado: volta à posição
    assert pz_tab.pz_game.push(chess.Move.from_uci("d2d4"), by_agent=False)
    pz_tab._pz_moved()
    assert "não resolve" in pz_tab.pz_head.text()
    assert _wait(qgui, lambda: not pz_tab.pz_game.board.move_stack, 3)
    # lance aceito (alternativa a até 0,5 peão)
    assert pz_tab.pz_game.push(chess.Move.from_uci("e2e3"), by_agent=False)
    pz_tab._pz_moved()
    assert (
        pz_tab.pz_head.text().startswith("Correto!") and "O melhor do motor era e4" in pz_tab.pz_detail.text()
    )
    pz_tab.show_solution()
    assert pz_tab.pz_board.arrows and "Solução: <b>e4</b>" in pz_tab.pz_detail.text()
    page.refresh()
    assert page.ach_list.count() >= 10 and "Você" in page.you_lbl.text()
    assert "Você (táticas)" in pz_tab.pz_rating.text()
    # sub-aba de finais presente, com o catálogo
    assert page.tactics_page.tabs.tabText(1) == "Finais" and page.endgames.eg_list.count() >= 7
