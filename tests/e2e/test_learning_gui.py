"""GUI (offscreen): página Aprendizado, estudo em segundo plano com o Stockfish e espelho no Laboratório."""

from __future__ import annotations

import time
import uuid

import chess
import pytest

from argus.chess.observation import MirrorPolicy, mirror_key
from argus.storage.observation_store import ObservationStore, refit
from argus.storage.settings import Settings
from tests.unit.test_observation_core import _synthetic

pytestmark = pytest.mark.gui

GAMES_PGN = """[White "Fulano"]
[Black "Beltrano"]

1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5 4. c3 Nf6 5. d4 exd4 6. cxd4 Bb4+ 7. Bd2 Bxd2+ 8. Nbxd2 d5
9. exd5 Nxd5 10. Qb3 Na5 11. Qa4+ Nc6 12. Bxd5 Qxd5 13. O-O O-O 14. Rfe1 Bg4 *

[White "Beltrano"]
[Black "Fulano"]

1. d4 Nf6 2. c4 e6 3. Nc3 Bb4 4. e3 O-O 5. Bd3 d5 6. Nf3 c5 7. O-O Nc6 8. a3 Bxc3
9. bxc3 dxc4 10. Bxc4 Qc7 11. Bd3 e5 12. Qc2 Re8 13. Nxe5 Nxe5 14. dxe5 Qxe5 *
"""


def _wait(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def _store_with_profile(store: ObservationStore, player: str) -> None:
    board = chess.Board()
    for san in ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Ba4", "Nf6"]:
        board.push_san(san)
    gid = store.add_game(board, chess.WHITE, player, "teste")
    assert gid is not None
    store.save_decisions(gid, _synthetic(300, 55, {}, seed=9))
    assert refit(store, player) is not None


def test_learning_page_shows_profile_and_sends_mirror_to_lab(qgui) -> None:
    from argus.bootstrap import Services
    from argus.ui.main_window import PAGES, MainWindow

    player = f"Teste {uuid.uuid4().hex[:6]}"
    _store_with_profile(ObservationStore(), player)
    win = MainWindow(Services())
    try:
        win.goto("learning")
        page = win.learning
        rows = [page.players.item(i).data(0x0100) for i in range(page.players.count())]
        assert player in rows
        page.players.setCurrentRow(rows.index(player))
        assert "Força" in page.fields["level"].text()
        assert "Perda média" in page.fields["errors"].text()
        assert "1º palpite" in page.fields["fit"].text()
        assert page.play_btn.isEnabled()
        page.play_btn.click()
        assert win.nav.currentRow() == [k for k, _, _ in PAGES].index("sandbox")
        assert win.sandbox.agent_pers.currentData() == mirror_key(player)
        assert win.sandbox.opp_kind.currentIndex() == 1  # você joga o outro lado
        assert "Ativar agente" in win.sandbox.agent_msg.text()
        from argus.sandbox.bots import bot_name, make_policy

        pol = make_policy("custom", 50, mirror_key(player), seed=1)
        assert isinstance(pol, MirrorPolicy) and player in pol.label
        assert bot_name("custom", 50, mirror_key(player)) == f"Espelho: {player}"
    finally:
        win.close()


@pytest.mark.stockfish
def test_import_and_background_study_builds_a_profile(qgui, tmp_path) -> None:
    from argus.ui.pages.learning_page import LearningPage
    from argus.ui.study_service import StudyService

    store = ObservationStore(tmp_path / "obs.sqlite3")
    settings = Settings()
    settings.extra["observe_auto_study"] = True
    service = StudyService(settings, store)
    page = LearningPage(settings, store, service)
    added, skipped = page.import_pgn_text(GAMES_PGN, "Fulano")
    assert (added, skipped) == (2, 0)
    assert service.running or store.pending("Fulano") == []
    assert _wait(qgui, lambda: not service.running and not store.pending("Fulano"), 120), (
        "estudo não terminou"
    )
    qgui.processEvents()
    decisions = store.decisions("Fulano")
    assert len(decisions) >= 24
    assert {d.phase for d in decisions} >= {"abertura"}
    prof = store.profile("Fulano")
    assert prof is not None and prof.games == 2
    page.refresh()
    names = [page.players.item(i).data(0x0100) for i in range(page.players.count())]
    page.players.setCurrentRow(names.index("Fulano"))
    assert "Força" in page.fields["level"].text()
    assert "e4" in page.fields["repertoire"].text() or "d4" in page.fields["repertoire"].text()
    service.wait()
