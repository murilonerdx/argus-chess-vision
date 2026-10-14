"""Planejador (suas jogadas + recálculo) e acompanhamento do plano na partida observada."""

from __future__ import annotations

import time

import chess
import numpy as np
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


def test_planner_reviews_our_move_and_builds_plan(qgui):
    from argus.bootstrap import Services
    from argus.chess.openings import default_book
    from argus.ui.main_window import MainWindow

    default_book()
    win = MainWindow(Services())
    win.resize(1400, 950)
    win.show()
    win.goto("planner")
    p = win.planner
    for san in ("e4", "c5", "Nf3", "d6", "d4"):
        board, _, _ = p.game.snapshot()
        assert p.game.push(board.parse_san(san), by_agent=False)
    assert _wait(qgui, lambda: len(p._line_evals(p.game.snapshot()[0])) == 6, 60), "linha não avaliada"
    assert _wait(qgui, lambda: p.verdict_head.text().startswith("Seu lance d4"), 10)
    assert "Sicilian Defense" in p.opening_lbl.text()
    assert p.known.count() >= 1 and p.known.item(0).text().startswith("cxd4")
    assert "Melhor resposta do adversário" in p.verdict_detail.text()
    # setas coloridas: uma por candidato, com rótulo de porcentagem
    assert len(p.board.arrows) == len(p.cands.candidates) >= 2
    assert len({a.color for a in p.board.arrows}) == len(p.board.arrows)
    assert all(a.label.endswith("%") for a in p.board.arrows)
    # Voltar/avançar e completar com o motor
    p.undo()
    assert len(p.game.snapshot()[0].move_stack) == 4
    p.redo_move()
    assert len(p.game.snapshot()[0].move_stack) == 5
    # "Completar" acrescenta até 2 lances da linha principal calculada (o PV pode vir mais curto)
    pv = p.cache[p.game.snapshot()[0].fen()].lines[0].moves_uci
    p.complete_line(2)
    after = p.game.snapshot()[0].move_stack
    assert len(after) == 5 + min(2, len(pv)) and [m.uci() for m in after[5:]] == list(pv[:2])
    plan = p.current_plan()
    assert plan is not None and plan.my_color == chess.WHITE and plan.source == "planejador"
    assert plan.moves_uci[:5] == ("e2e4", "c7c5", "g1f3", "d7d6", "d2d4")
    p.send_plan()
    assert win.sessions.active_plan == plan
    p.shutdown()
    win.close()


def test_monitor_tracks_plan_and_flags_counterplay(qgui):
    """Plano e4 e5 Nf3; o adversário responde c5 → contra-jogada marcada no gráfico."""
    from argus.bootstrap import Services
    from argus.capture.replay_provider import CallableCapture
    from argus.chess.plan import Plan
    from argus.domain.types import Orientation
    from argus.orchestrator.controller import SessionMode
    from argus.sandbox.game import SandboxGame
    from argus.sandbox.render import render_board_rgb
    from argus.ui.main_window import MainWindow

    services = Services()
    services.settings.stable_frames = 2
    win = MainWindow(services)
    win.resize(1400, 950)
    win.show()
    win.goto("monitor")
    mon = win.monitor
    mon.my_color_cb.setCurrentIndex(0)
    game = SandboxGame()

    def screen() -> np.ndarray:
        b, last, _ = game.snapshot()
        hl = (last.from_square, last.to_square) if last else ()
        return render_board_rgb(b, 400, Orientation.WHITE_BOTTOM, "brown", margin=16, highlights=hl)

    win.sessions.start(
        CallableCapture(screen, (432, 432), 20),
        SessionMode.OBSERVE,
        "teste",
        None,
        chess.WHITE,
        None,
        Orientation.WHITE_BOTTOM,
        chess.WHITE,
    )
    ctrl = win.sessions.controller
    assert ctrl is not None
    assert _wait(qgui, lambda: ctrl.tracker.position() is not None, 20)
    win.sessions.set_plan(
        Plan(chess.STARTING_FEN, ("e2e4", "e7e5", "g1f3"), chess.WHITE, label="e4 e5 Nf3", promised_cp=30)
    )
    assert "seguindo o plano (0/3)" in mon.plan_lbl.text()
    try:
        assert _wait(qgui, lambda: len(mon.chart.points) >= 1, 20)  # avaliação da posição inicial
        game.push(chess.Move.from_uci("e2e4"), by_agent=False)
        assert _wait(qgui, lambda: "seguindo o plano (1/3)" in mon.plan_lbl.text(), 20), mon.plan_lbl.text()
        assert _wait(qgui, lambda: len(mon.chart.points) >= 2, 20)
        game.push(chess.Move.from_uci("c7c5"), by_agent=False)
        _check_counterplay(qgui, mon)
    finally:
        win.sessions.stop()
        win.close()


def _check_counterplay(qgui, mon) -> None:
    assert _wait(qgui, lambda: "contra-jogada" in mon.plan_lbl.text(), 20), mon.plan_lbl.text()
    assert "jogou c5 em vez de e5" in mon.plan_lbl.text()
    assert any(m.label == "desvio" and m.ply == 2 for m in mon.chart.markers)
    assert any(m.label == "plano" and m.ply == 0 for m in mon.chart.markers)
    assert _wait(qgui, lambda: "Sicilian Defense" in mon.opening_lbl.text(), 10), mon.opening_lbl.text()
    assert _wait(qgui, lambda: len(mon.chart.points) >= 3, 20)
    assert mon.chart.promised == (0, 30)


def test_planner_guess_mode_challenge_and_humans(qgui):
    from argus.bootstrap import Services
    from argus.chess.maia import available_ratings
    from argus.ui.main_window import MainWindow

    win = MainWindow(Services())
    win.resize(1400, 950)
    win.show()
    win.goto("planner")
    p = win.planner
    try:
        p.guess_cb.setChecked(True)
        # na SUA vez as opções ficam escondidas
        assert _wait(
            qgui,
            lambda: p.cache.get(chess.STARTING_FEN) is not None and p.cache[chess.STARTING_FEN].complete,
            30,
        )
        p._refresh()
        assert p.cands.candidates == () and "Adivinhe" in p.cands.hint.text()
        best = p.cache[chess.STARTING_FEN].best_move_uci
        assert p.game.push(chess.Move.from_uci(best), by_agent=False)
        p._user_moved()
        assert "+3" in p.guess_lbl.text() and p.guess_score == 3
        # vez do adversário: opções visíveis de novo
        assert _wait(qgui, lambda: len(p.cands.candidates) >= 2, 30)
        # desafio de um plano curto (o motor calcula a linha toda para o gráfico)
        board, _, _ = p.game.snapshot()
        reply = p.cache.get(board.fen())
        assert _wait(qgui, lambda: p.cache.get(board.fen()) is not None and p.cache[board.fen()].complete, 30)
        reply = p.cache[board.fen()]
        p.game.push(chess.Move.from_uci(reply.best_move_uci), by_agent=False)
        assert _wait(qgui, lambda: len(p._line_evals(p.game.snapshot()[0])) == 3, 40)
        p.challenge_plan()
        assert "sobreviveu" in p.plan_msg.text()
        if 1500 in available_ratings():
            assert _wait(qgui, lambda: "Humanos ~1500" in p.human_lbl.text(), 20), p.human_lbl.text()
    finally:
        p.shutdown()
        win.close()


def test_monitor_narrates_and_summarizes(qgui):
    from argus.bootstrap import Services
    from argus.domain.types import ChessPosition
    from argus.ui.main_window import MainWindow

    win = MainWindow(Services())
    win.show()
    mon = win.monitor
    try:
        b = chess.Board("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4")
        b.push_san("Qxf7#")
        mon._narrate_and_summarize(b)
        assert "Xeque-mate!" in mon.narr_lbl.text()
        assert "Resumo" in mon.coach_review.text() and "Resultado: 1-0" in mon.coach_review.text()
        # animação do lance no tabuleiro do Monitor
        mon._on_position(ChessPosition("p1", chess.STARTING_FEN, True, 1))
        after = chess.Board()
        after.push_san("e4")
        mon._on_position(ChessPosition("p2", after.fen(), True, 2, last_move_uci="e2e4"))
        assert mon.board._anim is not None
        assert _wait(qgui, lambda: mon.board._anim is None, 2)
    finally:
        win.close()
