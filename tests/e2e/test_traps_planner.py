"""Planejador: painel "Armadilhas práticas" (thread própria, cancelamento, setas, modelo "Você").

O 1º teste usa um motor FALSO (rápido e determinístico); o 2º, o Stockfish real no Planejador.
"""

from __future__ import annotations

import time

import chess
import pytest

# Armadilha do Elefante: depois de 5...exd5, 6.Nxd5?? perde uma peça.
ELEPHANT = ["d4", "d5", "c4", "e6", "Nc3", "Nf6", "Bg5", "Nbd7", "cxd5"]


def _wait(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_traps_panel_with_fake_engine(qgui):
    from argus.ui.components.traps_panel import MODEL_BOOK, SIDE_OPPONENT, TRAP_COLOR, TrapsPanel
    from tests.unit.test_traps_core import MODEL, TABLE, FakeEngine, FakeModel

    extra: dict[str, object] = {"traps_model": MODEL_BOOK}
    engines: list[FakeEngine] = []

    def factory() -> FakeEngine:
        engines.append(FakeEngine(TABLE))
        return engines[-1]

    panel = TrapsPanel(factory, extra, lambda: None)
    panel._models[MODEL_BOOK] = FakeModel(MODEL)  # modelo humano falso no lugar do livro
    try:
        board = chess.Board()
        panel.update_position(board, chess.WHITE, main_ready=False)
        assert "Aguardando a análise principal" in panel.status.text() and not engines
        panel.update_position(board, chess.WHITE, main_ready=True)
        assert panel.busy and len(engines) == 1
        assert _wait(qgui, lambda: not panel.busy and bool(panel.infos), 10), panel.status.text()
        assert [i.san for i in panel.infos] == ["d4", "e4", "Nf3"] and "1 armadilha" in panel.status.text()
        first = panel.list.item(0).text()
        assert first.startswith("★ d4 — erro provável 30% · ganho esperado +0,8")
        assert "Se ele jogar e5 (30%), você ganha com dxe5 (+3,0)." in first
        assert "e5: 30% → +3,0 (punição dxe5) — erro" in panel.list.item(0).toolTip()
        panel.list.setCurrentRow(0)
        assert [(a.from_square, a.to_square, a.label) for a in panel.arrows()] == [
            (chess.D2, chess.D4, "★"),
            (chess.E7, chess.E5, "30%"),
        ]
        assert panel.arrows()[0].color == TRAP_COLOR
        # vez do outro lado: lista e setas somem
        after = board.copy()
        after.push_san("e4")
        panel.update_position(after, chess.WHITE, True)
        assert not panel.infos and panel.selected is None and "na sua vez (Brancas)" in panel.status.text()
        panel.update_position(board, chess.WHITE, True, hide=True)
        assert "Adivinhe o lance" in panel.status.text() and not panel.infos
        # de volta: resultado guardado, sem chamar o motor de novo
        calls = len(engines[0].calls)
        panel.update_position(board, chess.WHITE, True)
        assert len(panel.infos) == 3 and len(engines[0].calls) == calls and not panel.busy
        panel.enabled_cb.setChecked(False)
        panel.update_position(board, chess.WHITE, True)
        assert "Desligado" in panel.status.text() and not panel.infos
        panel.enabled_cb.setChecked(True)
        panel.side_cb.setCurrentIndex(SIDE_OPPONENT)
        panel.update_position(board, chess.WHITE, True)
        assert "na vez do adversário (Pretas)" in panel.status.text()
        assert extra == {"traps_model": MODEL_BOOK, "traps_enabled": True, "traps_side": SIDE_OPPONENT}
    finally:
        panel.shutdown()


@pytest.mark.stockfish
@pytest.mark.slow
def test_planner_traps_panel_against_you(qgui):
    from argus.bootstrap import Services
    from argus.ui.components.traps_panel import MODEL_BOOK, MODEL_YOU, SIDE_OPPONENT, TRAP_COLOR
    from argus.ui.main_window import MainWindow

    win = MainWindow(Services())
    win.resize(1400, 950)
    win.show()
    win.goto("planner")
    p = win.planner
    panel = p.traps
    try:
        # os SEUS lances: em 3 partidas você (Brancas) caiu na armadilha com 6.Nxd5??
        store = p._progress()
        assert store is not None
        fell = chess.Board()
        for san in [*ELEPHANT, "exd5", "Nxd5"]:
            fell.push_san(san)
        for _ in range(3):
            store.record_human_moves(fell, chess.WHITE, {})
        p.my_color_cb.setCurrentIndex(0)  # minhas jogadas = Brancas
        panel.enabled_cb.setChecked(True)
        panel.side_cb.setCurrentIndex(SIDE_OPPONENT)  # armadilhas do adversário contra mim
        panel.model_cb.setCurrentIndex(panel.model_cb.findData(MODEL_YOU))
        assert p.services.settings.extra["traps_model"] == MODEL_YOU
        for san in ELEPHANT:
            board, _, _ = p.game.snapshot()
            assert p.game.push(board.parse_san(san), by_agent=False)
        assert _wait(qgui, lambda: bool(panel.infos) and not panel.busy, 120), panel.status.text()
        top = panel.infos[0]
        assert top.san == "exd5" and top.is_trap
        assert top.likely_mistake is not None and top.likely_mistake.reply_san == "Nxd5"
        text = panel.list.item(0).text()
        assert text.startswith("★ exd5") and "Se você jogar Nxd5" in text and "ele ganha com Nxd5" in text
        assert "armadilha" in panel.status.text()
        # clicar desenha o lance-armadilha e o erro provável
        panel.list.setCurrentRow(0)
        arrows = p.board.arrows
        assert [(a.from_square, a.to_square) for a in arrows] == [(chess.E6, chess.D5), (chess.C3, chess.D5)]
        assert arrows[0].color == TRAP_COLOR and arrows[0].label == "★" and arrows[1].label.endswith("%")
        # clicar num candidato volta às setas dos candidatos
        p._candidate_clicked(p.cands.candidates[0].move_uci)
        assert panel.selected is None and len(p.board.arrows) == len(p.cands.candidates)
        assert all(a.label != "★" for a in p.board.arrows)

        # outro modelo começa um cálculo novo; mudar de posição o cancela
        events: list[tuple[str, bool]] = []
        panel._bridge.done.connect(lambda k, _infos, cancelled, _err: events.append((k, cancelled)))
        panel.model_cb.setCurrentIndex(panel.model_cb.findData(MODEL_BOOK))
        job = panel._wanted
        assert job is not None and job.endswith(MODEL_BOOK) and panel.busy
        p.undo()
        p._refresh()
        assert not panel.busy and not panel.infos and "vez do adversário" in panel.status.text()
        _wait(qgui, lambda: False, 2.0)  # deixa o worker terminar/descartar
        assert all(cancelled for k, cancelled in events if k == job) and job not in panel._results
        # voltar à posição com o modelo "Você": resultado do cache, sem recalcular
        panel.model_cb.setCurrentIndex(panel.model_cb.findData(MODEL_YOU))
        p.redo_move()
        p._refresh()
        assert panel.infos and panel.infos[0].san == "exd5" and not panel.busy
        # o Monitor (partidas ao vivo) não tem nada disso
        assert not hasattr(win.monitor, "traps")
    finally:
        p.shutdown()
        win.close()
