"""GUI (offscreen) da página Repertório: sessão de treino com cliques no tabuleiro, notas 5/3/1,
"você ainda não preparou isto" com sugestão do motor, PGN, buracos, geração e registro na janela.

Motor e modelo humano são FALSOS (instantâneos); o banco é um SQLite temporário e o relógio é
injetado, então "o dia seguinte" é só somar 24 h.
"""

from __future__ import annotations

import datetime as dt
import time

import chess
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from argus.chess.srs import DAY
from argus.storage.repertoire_store import RepertoireStore
from tests.unit.repertoire_fakes import FakeEngine, FakeHuman, board_after, ucis

pytestmark = pytest.mark.gui

START = chess.STARTING_FEN
T0 = dt.datetime(2026, 1, 5, 10, 0).timestamp()
LEFT = Qt.MouseButton.LeftButton
NOMOD = Qt.KeyboardModifier.NoModifier


def _wait(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def _click(page, uci: str) -> None:
    """Faz o lance com dois cliques do mouse no tabuleiro da página (origem e destino)."""
    mv = chess.Move.from_uci(uci)
    for sq in (mv.from_square, mv.to_square):
        QTest.mouseClick(page.board, LEFT, NOMOD, page.board.square_center(sq).toPoint())


@pytest.fixture
def page(qgui, tmp_path):
    from argus.bootstrap import Services
    from argus.ui.pages.repertoire_page import RepertoirePage
    from argus.ui.session_manager import SessionManager

    clock = {"t": T0}
    services = Services()
    engine = FakeEngine()
    services.make_engine = lambda: engine  # type: ignore[method-assign]
    store = RepertoireStore(tmp_path / "rep.sqlite3", clock=lambda: clock["t"])
    p = RepertoirePage(SessionManager(services), store=store, clock=lambda: clock["t"])
    p.opponent_delay_ms = 0
    p.resize(1280, 820)
    p.show()
    p.clock_box = clock  # type: ignore[attr-defined]
    p.fake_engine = engine  # type: ignore[attr-defined]
    try:
        yield p
    finally:
        p.shutdown()
        p.close()


def _model_e5() -> FakeHuman:
    m = FakeHuman()
    m.set(board_after("e4"), {"e7e5": 0.9, "d7d5": 0.1})  # d5 não está no repertório: nunca sai
    return m


def test_training_session_with_board_clicks(qgui, page):
    assert page.rep is not None and page.rep.color == chess.WHITE  # Brancas e Pretas criados
    assert page.rep_cb.count() == 2 and "Pretas" in page.rep_cb.itemText(1)
    page.add_line(START, ucis("e4 e5 Nf3 Nc6 Bb5"), chess.WHITE)
    assert "5 lance(s) novo(s)" in page.msg.text()
    page.add_line(START, ucis("e4 c5 Nf3"), chess.WHITE)
    assert page.tree.topLevelItemCount() == 1 and page.tree.topLevelItem(0).text(0) == "1.e4"
    assert page.train_btn.text() == "Treinar (4 vencidos)" and "4 cartões" in page.stats_lbl.text()
    page.set_human_model(_model_e5())
    assert page.start_training()
    assert _wait(qgui, lambda: page.session is not None, 10)
    s = page.session
    assert s.moves == ucis("e4 e5 Nf3 Nc6 Bb5")
    # lance novo: o ARGUS mostra antes (seta) e o acerto vale 3
    assert "jogue e4" in page.train_head.text() and page.board.arrow == (chess.E2, chess.E4)
    assert not page.add_line_btn.isEnabled()  # edição travada durante o treino
    _click(page, "e2e4")
    assert "Correto: e4 (com dica)" in page.train_detail.text() and "nota 3" in page.train_detail.text()
    assert _wait(qgui, lambda: s.ply == 2, 5)  # o adversário respondeu (QTimer, sem travar a UI)
    assert page.game.board.peek().uci() == "e7e5"
    _click(page, "g1f3")
    assert _wait(qgui, lambda: s.ply == 4, 5)
    _click(page, "f1b5")
    assert _wait(qgui, lambda: "Linha concluída" in page.train_head.text(), 5)
    assert "3 lance(s) seus: 0 de primeira, 3 com dica" in page.train_detail.text()
    assert [r.grade for r in page.store.reviews(page.rep.id)] == [3, 3, 3]
    assert page.train_btn.text() == "Próxima linha (1 vencidos)"  # resta o Nf3 contra 1...c5

    # dia seguinte: revisão de verdade (sem mostrar o lance), com erro, dica e acerto de primeira
    page.clock_box["t"] = T0 + DAY
    page.refresh()
    assert page.train_btn.text().endswith("(4 vencidos)")
    assert page.start_training()
    assert _wait(qgui, lambda: page.session is not s and page.session is not None, 10)
    s = page.session
    assert s.mode.value == "revisão" and page.train_head.text() == "Sua vez: jogue o seu lance preparado"
    assert page.board.arrows == []
    _click(page, "d2d4")  # errado: volta a posição e mostra o preparado
    assert (
        page.train_head.text() == "Não é o lance preparado" and "o preparado é e4" in page.train_detail.text()
    )
    assert page.game.board.move_stack == [] and page.board.arrow == (chess.E2, chess.E4)
    _click(page, "e2e4")
    assert "Na próxima, de primeira" in page.train_detail.text()
    assert _wait(qgui, lambda: s.ply == 2, 5)
    page.hint_btn.click()  # a dica já seleciona a peça: basta clicar no destino
    assert page.model.selected == chess.G1 and "g1" in page.train_head.text()
    QTest.mouseClick(page.board, LEFT, NOMOD, page.board.square_center(chess.F3).toPoint())
    assert _wait(qgui, lambda: s.ply == 4, 5)
    _click(page, "f1b5")
    assert _wait(qgui, lambda: s.finished, 5)
    assert [r.grade for r in page.store.reviews(page.rep.id)][3:] == [1, 3, 5]
    assert "1 de primeira, 1 com dica, 1 com erro" in page.train_detail.text()
    assert "vencidos hoje" in page.stats_lbl.text() and "retenção 67%" in page.stats_lbl.text()
    page.stop_training()
    assert page.session is None and page.add_line_btn.isEnabled()


def test_unprepared_reply_offers_engine_suggestion(qgui, page):
    page.add_line(START, ucis("e4 e5 Nf3"), chess.WHITE)
    page.add_line(START, ucis("e4 d5"), chess.WHITE)  # resposta conhecida, sem lance seu
    m = FakeHuman()
    m.set(board_after("e4"), {"d7d5": 1.0})
    page.set_human_model(m)
    assert page.start_training()
    assert _wait(qgui, lambda: page.session is not None, 10)
    _click(page, "e2e4")
    assert _wait(qgui, lambda: page.train_head.text() == "Você ainda não preparou isto", 5)
    assert _wait(qgui, lambda: page.add_sugg_btn.isVisible(), 10), "sugestão do motor não chegou"
    assert page.fake_engine.calls >= 1 and page.fake_engine.closed  # motor fechado depois do uso
    _root, moves, sug = page.suggestion
    assert moves == tuple(ucis("e4 d5")) and sug.san in page.add_sugg_btn.text()
    page.add_sugg_btn.click()
    assert page.rep.prepared_move(board_after("e4 d5")) == sug.uci
    assert "entrou no repertório" in page.msg.text() and not page.add_sugg_btn.isVisible()
    assert any(k == board_after("e4 d5").epd() for k, _ in page.rep.cards())


def test_pgn_holes_generate_remove_and_other_color(qgui, page):
    page.import_pgn_text("1. e4 e5 2. Nf3 Nc6 3. Bb5 (3. Bc4 Bc5) *")
    assert "1 partida(s)" in page.msg.text() and "1 alternativa(s)" in page.msg.text()
    assert page.rep.prepared_move(board_after("e4 e5 Nf3 Nc6")) == "f1b5"
    m = FakeHuman()
    m.set(board_after("e4"), {"c7c5": 0.5, "e7e5": 0.5})
    page.set_human_model(m)
    assert page.find_holes()
    assert _wait(qgui, lambda: not page.busy, 10)
    assert page.holes_list.count() == 1 and "c5" in page.holes_list.item(0).text()
    assert "sugestão" in page.holes_list.item(0).text()  # o motor sugeriu um lance
    page.holes_list.setCurrentRow(0)
    assert page.game.board.fen() == board_after("e4 c5").fen() and page.add_sugg_btn.isVisible()
    page.add_suggestion()
    assert page.rep.prepared_move(board_after("e4 c5")) is not None
    # gerar a partir de abertura num repertório novo (livro real, motor e modelo falsos)
    assert page.create_repertoire("Italiana", chess.WHITE) is not None
    assert page.rep.name == "Italiana" and page.rep_cb.currentText() == "Brancas — Italiana"
    assert page.generate("Italian Game", depth=1, min_prob=0.3)
    assert _wait(qgui, lambda: not page.busy, 60), "geração não terminou"
    res = page.last_generation
    assert res is not None and res.opening.name == "Italian Game"
    assert (res.my_moves, res.fallback_replies) == (1, 1)  # o modelo falso não conhece a posição
    assert "Italian Game (C50)" in page.msg.text() and len(page.rep.cards()) == 4
    assert page.store.load(page.rep.id).nodes.keys() == page.rep.nodes.keys()  # gravado
    # remover a última jogada de uma linha pela árvore
    assert page.select_line(ucis("e4 e5 Nf3 Nc6 Bc4"))
    assert page.remove_selected(confirm=False) >= 1
    assert page.rep.prepared_move(board_after("e4 e5 Nf3 Nc6")) is None
    # o Planejador (integrador) acrescenta uma linha de Pretas: a página troca de repertório
    res = page.add_line(START, ucis("d4 Nf6 c4 e6"), chess.BLACK)
    assert res.added_moves == 4 and page.rep.color == chess.BLACK
    assert page.rep_cb.currentText() == "Pretas — Meu repertório"
    assert page.model.orientation.name == "BLACK_BOTTOM"


def test_page_registered_after_play_with_ctrl_shortcut(qgui):
    from argus.bootstrap import Services
    from argus.ui.main_window import PAGES, MainWindow
    from argus.ui.pages.repertoire_page import RepertoirePage

    keys = [k for k, _, _ in PAGES]
    idx = keys.index("repertoire")
    assert keys.index("play") < idx < 9  # depois de Jogar & Treinar, com atalho Ctrl+N
    win = MainWindow(Services())
    try:
        win.show()
        win.activateWindow()
        QTest.qWaitForWindowActive(win, 2000)
        assert isinstance(win.repertoire, RepertoirePage)
        win.goto("home")
        QTest.keyClick(win, getattr(Qt.Key, f"Key_{idx + 1}"), Qt.KeyboardModifier.ControlModifier)
        assert win.nav.currentRow() == idx and win.stack.currentIndex() == idx
        cmd = next(c for c in win.palette_commands() if c.id == "page:repertoire")
        assert cmd.shortcut == f"Ctrl+{idx + 1}" and "Repertório" in cmd.label
    finally:
        win.close()
