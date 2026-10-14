"""Página Análise (offscreen): importar PGN, analisar com Stockfish em segundo plano, navegar nos
lances, criar o plano de treino, exportar o relatório, parar no meio e carregar o histórico."""

from __future__ import annotations

import time

import chess
import pytest

pytestmark = [pytest.mark.stockfish, pytest.mark.gui]

PGN = """[Event "Mate do pastor perdido"]
[White "Aluno"]
[Black "Bot"]
[Date "2026.01.02"]
[Result "*"]

1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qf3 *

[Event "Cavalo pendurado"]
[White "Bot"]
[Black "Aluno"]
[Date "2026.01.03"]
[Result "1-0"]

1. e4 Nf6 2. e5 Ng4 3. Qxg4 d6 1-0
"""


def _wait(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def analysis(qgui):
    from argus.bootstrap import Services
    from argus.ui.main_window import PAGES, MainWindow

    keys = [k for k, _, _ in PAGES]
    assert keys.index("analysis") == keys.index("play") + 1
    win = MainWindow(Services())
    win.resize(1400, 1000)
    win.show()
    win.goto("analysis")
    try:
        yield win, win.analysis
    finally:
        win.analysis.shutdown()
        win.close()


def test_import_analyze_navigate_plan_and_export(qgui, analysis, tmp_path):
    from argus.ui.main_window import PAGES

    win, page = analysis
    assert win.stack.currentIndex() == [k for k, _, _ in PAGES].index("analysis")
    (tmp_path / "jogos.pgn").write_text(PGN, encoding="utf-8")
    page.load_pgn_file(tmp_path / "jogos.pgn")
    assert "2 partidas" in page.games_info.text()
    assert page.player_combo.currentData() == "name:Aluno"  # aparece nas duas partidas
    assert page.player_choice() == ("Aluno", None)
    page.time_spin.setValue(0.05)
    page.maia_check.setChecked(False)
    page.start_analysis()
    assert page.running and not page.run_btn.isEnabled() and page.stop_btn.isEnabled()
    assert _wait(qgui, lambda: not page.running and page.report is not None, 180), page.status.text()
    rep = page.report
    assert rep is not None and len(rep.games) == 2 and not rep.cancelled
    assert page.status.text().startswith("Concluído: 2 partidas")
    assert page.card_games.value.text() == "2" and page.card_acc.value.text().endswith("%")
    assert int(page.card_blunders.value.text()) >= 2
    assert page.phase_table.rowCount() == 3 and page.cat_table.rowCount() >= 2
    cats = {page.cat_table.item(r, 0).text() for r in range(page.cat_table.rowCount())}
    assert {"mate perdido", "peça pendurada"} <= cats
    assert page.open_table.rowCount() == 2 and page.worst_list.count() >= 2
    assert page.games_list.count() == 2 and page.plan_btn.isEnabled() and page.export_btn.isEnabled()
    # 1ª partida: gráfico, lances coloridos e posição com a seta do melhor lance
    assert page.chart.points and page.chart.markers
    assert page.moves_table.rowCount() == 7
    page.select_move_ply(7)
    assert (
        page.board.board.fen()
        == chess.Board("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4").fen()
    )
    best = [a for a in page.board.arrows if a.label == "melhor"]
    assert best and (best[0].from_square, best[0].to_square) == (chess.H5, chess.F7)
    assert "mate perdido" in page.move_info.text() and "Qxf7#" in page.move_info.text()
    # pior momento -> abre a partida e o lance certos
    page.worst_list.setCurrentRow(0)
    page._open_moment(page.worst_list.item(0))
    assert page.tabs.currentIndex() == 1 and page.moves_table.selectionModel().selectedRows()
    # plano de treino (exercícios no banco local) e exportação
    page.create_plan()
    assert _wait(qgui, lambda: page.plan is not None, 60), page.status.text()
    assert "mate perdido" in page.plan_text.toPlainText() and page.tabs.currentIndex() == 2
    store = page._store()
    assert store is not None
    themes = {p.theme for p in store.puzzles(source="análise")}
    assert {"mate perdido", "peça pendurada"} <= themes
    html = page.export_to(tmp_path / "relatorio.html")
    md = page.export_to(tmp_path / "relatorio.md")
    assert html is not None and md is not None
    assert "Plano de treino" in md.read_text(encoding="utf-8")
    assert html.read_text(encoding="utf-8").count("<svg") == 2


def test_stop_and_history(qgui, analysis):
    import uuid

    from argus.storage.sqlite import SessionRecord

    _win, page = analysis
    page.set_pgn_text(PGN)
    assert page.select_player("color:white") and page.player_choice() == (None, chess.WHITE)
    page.time_spin.setValue(5.0)  # longo de propósito: só termina se o Parar funcionar
    page.start_analysis()
    assert _wait(qgui, lambda: "posição" in page.status.text(), 30)
    t0 = time.monotonic()
    page.stop_analysis()
    assert _wait(qgui, lambda: not page.running, 15)
    assert time.monotonic() - t0 < 10 and page.report is not None and page.report.cancelled
    assert page.status.text().startswith("Interrompido") and page.run_btn.isEnabled()
    # histórico local: sessões com PGN viram partidas para analisar
    store = page.sessions.store
    assert store is not None
    board = chess.Board()
    for s in ("d4", "d5", "c4"):
        board.push_san(s)
    from argus.chess.pgn import board_to_pgn

    rec_id = "teste-" + uuid.uuid4().hex[:6]
    store.save(SessionRecord(rec_id, time.time(), None, "observar", "teste", board_to_pgn(board), 3, {}, {}))
    records = page.history_records()
    assert any(r.id == rec_id for r in records)
    page.add_history_records([r for r in records if r.id == rec_id])
    assert "1. d4 d5 2. c4" in page.pgn_edit.toPlainText()
    assert page.select_player("color:black") and not page.select_player("name:?")
    assert "1 partida" in page.games_info.text()
