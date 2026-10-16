"""Aba Táticas & Finais (offscreen): exercício de 2 lances com resposta automática, dica, erro,
revisão com tempo injetado, filtros, finais contra o Stockfish e colheita da fábrica."""

from __future__ import annotations

import time

import chess
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from argus.chess.puzzle_rating import DAY_S, TACTICS_NAME
from argus.storage.progress import ProgressStore

pytestmark = pytest.mark.gui

FORK = "r5k1/3q1p1p/6p1/3N4/8/8/5PPP/4R1K1 w - - 0 1"
FORK_LINE = ["d5f6", "g8g7", "f6d7"]
MISTAKE = "rnbqkbnr/pppp1ppp/8/4p3/8/5P2/PPPPP1PP/RNBQKBNR w KQkq - 0 2"
T0 = 1_800_000_000.0


def _wait(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def _click(board_widget, square: int) -> None:
    QTest.mouseClick(
        board_widget, Qt.MouseButton.LeftButton, pos=board_widget.square_center(square).toPoint()
    )


def _play(board_widget, uci: str) -> None:
    mv = chess.Move.from_uci(uci)
    _click(board_widget, mv.from_square)
    _click(board_widget, mv.to_square)


@pytest.fixture
def tab(qgui, tmp_path):
    from argus.ui.pages.tactics_tab import TacticsTab

    store = ProgressStore(tmp_path / "gui.sqlite3")
    store.add_puzzle(
        FORK, "d5f6", ["d5f6"], "g3", 920, "fábrica", "garfo,ganho de material,final", 1500, FORK_LINE
    )
    store.add_puzzle(MISTAKE, "e2e4", ["e2e4", "e2e3"], "g4", 900, "Monitor", "", 1500, [])
    clock = [T0]
    w = TacticsTab(store, lambda: None, clock=lambda: clock[0])
    w.resize(1100, 720)
    w.show()
    qgui.processEvents()
    try:
        yield w, store, clock
    finally:
        w.shutdown()
        w.close()


def _load_fork(w):
    w.pz_theme.setCurrentIndex(w.pz_theme.findData("garfo"))
    assert w._pz is not None and w._pz.fen == FORK


def test_solve_two_move_puzzle_with_automatic_reply(qgui, tab):
    w, store, _clock = tab
    w.refresh()
    assert w.pz_theme.findData("garfo") > 0 and w.pz_theme.findData("final") > 0
    _load_fork(w)
    assert "Brancas" in w.pz_head.text() and "2 lances seus" in w.pz_head.text()
    assert "Achado pela fábrica" in w.pz_detail.text() and "garfo" in w.pz_detail.text()
    _play(w.pz_board, "d5f6")
    assert "boa!" in w.pz_head.text() and w.pz_model.controls == set()
    assert len(w.pz_game.board.move_stack) == 1  # a resposta ainda não saiu (~400 ms)
    assert _wait(qgui, lambda: len(w.pz_game.board.move_stack) == 2, 3)
    assert w.pz_game.board.peek().uci() == "g8g7" and w.pz_model.controls == {chess.WHITE}
    assert "Resposta: Kg7" in w.pz_head.text()
    _play(w.pz_board, "f6d7")
    assert w.pz_head.text().startswith("Correto!") and "sequência completa" in w.pz_head.text()
    out = w.last_outcome
    assert out is not None and out.rated and out.delta > 0 and out.review is None
    assert "Seu rating de táticas" in w.pz_detail.text() and "1. Nf6+ Kg7 2. Nxd7" in w.pz_detail.text()
    assert TACTICS_NAME in w.pz_rating.text() and f"(+{out.delta:.0f})" in w.pz_rating.text()
    rating, rd, _vol, _upd, n = store.tactics_player(TACTICS_NAME)
    assert n == 1 and rating > 1500 and rd < 350
    (pz,) = store.puzzles(theme="garfo")
    assert pz.solved and pz.attempts == 1 and pz.rating < 1500


def test_wrong_move_hint_review_and_solution(qgui, tab):
    w, _store, clock = tab
    w.refresh()
    _load_fork(w)
    _play(w.pz_board, "d5f6")
    assert _wait(qgui, lambda: len(w.pz_game.board.move_stack) == 2, 3)
    _play(w.pz_board, "f6e8")  # errado: volta só este lance
    assert "não resolve" in w.pz_head.text() and w.last_outcome.rated and w.last_outcome.delta < 0
    assert _wait(qgui, lambda: len(w.pz_game.board.move_stack) == 2, 3)
    assert w.pz_model.controls == {chess.WHITE}
    w.hint()
    assert w.pz_model.selected == chess.F6 and "cavalo de f6" in w.pz_detail.text()
    _click(w.pz_board, chess.D7)  # a peça já está selecionada pela dica
    assert w.pz_head.text().startswith("Correto!") and "com dica" in w.pz_detail.text()
    assert "Volta para revisão em 1 dia" in w.pz_detail.text()
    fork_id = w._pz.id
    # tempo injetado: amanhã a revisão vencida vem antes do exercício novo
    w.pz_theme.setCurrentIndex(0)
    clock[0] = T0 + DAY_S + 5
    w._pz = None
    w.next_puzzle()
    assert w._pz.id == fork_id
    w.show_solution()
    assert len(w.pz_board.arrows) == 3 and "Solução: <b>1. Nf6+ Kg7 2. Nxd7</b>" in w.pz_detail.text()
    assert w.pz_model.controls == set() and not w.pz_game.board.move_stack
    w.retry_puzzle()
    assert w.pz_model.controls == {chess.WHITE} and not w.pz_board.arrows


def test_origin_filter_and_one_move_puzzle(qgui, tab):
    w, store, _clock = tab
    w.refresh()
    w.pz_origin.setCurrentIndex(w.pz_origin.findData("seus erros"))
    assert w._pz is not None and w._pz.fen == MISTAKE and "você jogou <b>g4</b>" in w.pz_detail.text()
    assert w.candidates() == [p for p in store.puzzles() if p.source == "Monitor"]
    _play(w.pz_board, "e2e3")  # alternativa aceita (a até 0,5 peão)
    assert w.pz_head.text().startswith("Correto!") and "O melhor do motor era e4" in w.pz_detail.text()
    w.pz_origin.setCurrentIndex(w.pz_origin.findData("análise"))
    assert w._pz is None and "Nada neste filtro" in w.pz_head.text()
    assert "1/2 resolvidos (1 fábrica, 1 seus erros)" in w.pz_stats.text()
    assert "sequência atual 1" in w.pz_stats.text()


@pytest.mark.stockfish
def test_endgames_against_engine(qgui):
    from argus.chess.endgames import CATALOG, EndgameGoal, EndgameSpec, catalog_spec
    from argus.chess.stockfish_client import EngineOptions, StockfishClient
    from argus.ui.pages.tactics_tab import EndgamesTab

    w = EndgamesTab(lambda: StockfishClient(options=EngineOptions(threads=1, hash_mb=16)))
    w.engine_time_s = 0.2
    w.resize(1000, 700)
    w.show()
    try:
        # catálogo: dama × rei, um lance seu e a resposta do motor
        w.eg_list.setCurrentRow([s.key for s in CATALOG].index("dama"))
        w.start_selected()
        assert w.spec == catalog_spec("dama") and w.eg_model.controls == {chess.WHITE}
        _play(w.eg_board, "d1g4")
        assert w.eg_model.controls == set()
        assert _wait(qgui, lambda: len(w.eg_game.board.move_stack) == 2, 20), w.eg_status.text()
        assert w.eg_model.controls == {chess.WHITE} and "Motor:" in w.eg_status.text()
        assert "Avaliação (você)" in w.eg_status.text() and w.run.user_moves == 1
        assert w.run.values[-1] >= 500 and w.run.result is None  # dama a mais: ganho
        # promoção com avaliação ≥ +5: sucesso
        w.start(
            EndgameSpec("t", "Promova", "8/4P3/8/8/8/2k5/8/4K3 w - - 0 1", chess.WHITE, EndgameGoal("vença"))
        )
        _click(w.eg_board, chess.E7)
        _click(w.eg_board, chess.E8)
        _click(w.eg_board, chess.E8)  # escolhe a dama no seletor de promoção
        assert _wait(qgui, lambda: w.run.result is not None, 20), w.eg_status.text()
        assert (
            w.run.result.status == "sucesso" and "Promoveu" in w.eg_status.text() and w.eg_bar.value() == 100
        )
        # aleatório: P × rei para empatar (você defende de Pretas)
        w.eg_sig.setCurrentIndex(w.eg_sig.findData("KPvK"))
        w.eg_want.setCurrentIndex(w.eg_want.findData("empate"))
        w.start_random()
        assert _wait(qgui, lambda: w.run is not None, 30), w.eg_status.text()
        assert w.spec.user == chess.BLACK and w.spec.goal.kind == "empate" and w.spec.board.is_valid()
        assert w.eg_model.controls == {chess.BLACK} and "Empate: segure 15 lances" in w.eg_goal.text()
    finally:
        w.shutdown()
        w.close()


@pytest.mark.stockfish
def test_factory_harvests_saved_games_from_the_tab(qgui, tmp_path):
    from argus.chess.puzzle_factory import FACTORY_SOURCE
    from argus.chess.stockfish_client import EngineOptions, StockfishClient
    from argus.storage.sqlite import SessionRecord, SessionStore
    from argus.ui.pages.tactics_tab import TacticsTab

    path = tmp_path / "argus.sqlite3"
    store = ProgressStore(path)
    SessionStore(path).save(
        SessionRecord(
            "s1",
            time.time(),
            None,
            "observe",
            "teste",
            "1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qxf7# 1-0",
            7,
            {},
            {},
        )
    )
    w = TacticsTab(store, lambda: StockfishClient(options=EngineOptions(threads=1, hash_mb=16)))
    w.factory.make_rater = None
    w.show()
    try:
        assert w.harvest_saved()
        assert not w.fac_start.isEnabled() and w.fac_stop.isEnabled()
        assert _wait(qgui, lambda: w.fac_start.isEnabled(), 120), w.fac_label.text()
        assert "1 partida(s) salva(s)" in w.fac_label.text()
        assert any(p.best_uci == "h5f7" for p in store.puzzles(source=FACTORY_SOURCE))
        w.pz_origin.setCurrentIndex(w.pz_origin.findData("fábrica"))
        assert w._pz is not None and w._pz.source == FACTORY_SOURCE
        # botão Iniciar: partidas bot × bot sem fim até Parar
        QTest.mouseClick(w.fac_start, Qt.MouseButton.LeftButton)
        assert w.factory.running and not w.fac_start.isEnabled() and w.fac_stop.isEnabled()
        assert _wait(qgui, lambda: "Jogando" in w.fac_label.text() or "Rodando" in w.fac_label.text(), 5)
        time.sleep(1.5)
        assert w.factory.running  # games=None: não termina sozinha
        QTest.mouseClick(w.fac_stop, Qt.MouseButton.LeftButton)
        assert _wait(qgui, lambda: w.fac_start.isEnabled(), 30), w.fac_label.text()
        assert not w.factory.running and "Parada" in w.fac_label.text()
    finally:
        w.shutdown()
        w.close()
