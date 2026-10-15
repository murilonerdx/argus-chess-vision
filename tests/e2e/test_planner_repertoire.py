"""Planejador → "Adicionar ao repertório" → página Repertório com a linha (GUI offscreen)."""

from __future__ import annotations

import chess
import pytest

pytestmark = pytest.mark.gui


def test_planner_line_goes_to_the_repertoire(qgui) -> None:
    from argus.bootstrap import Services
    from argus.ui.main_window import PAGES, MainWindow

    win = MainWindow(Services())
    try:
        win.goto("planner")
        planner = win.planner
        planner.add_to_repertoire()
        assert "pelo menos um lance" in planner.plan_msg.text()
        for uci in ["e2e4", "c7c5", "g1f3", "d7d6"]:
            planner._play_uci(uci)
        planner.add_to_repertoire()
        assert win.nav.currentRow() == [k for k, _, _ in PAGES].index("repertoire")
        rep = win.repertoire.rep
        assert rep is not None and rep.color == chess.WHITE
        assert rep.prepared_move(chess.Board()) == "e2e4"
        after = chess.Board()
        for uci in ["e2e4", "c7c5"]:
            after.push_uci(uci)
        assert rep.prepared_move(after) == "g1f3"
    finally:
        win.close()
