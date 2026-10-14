"""E2E: o agente joga partidas completas no laboratório observando PIXELS e verificando cada lance."""

from __future__ import annotations

import time

import chess
import pytest

from argus.domain.types import AppState

pytestmark = [pytest.mark.stockfish, pytest.mark.slow]


def test_headless_full_games(qgui):
    from argus.sandbox.headless import run_sandbox_games

    rep = run_sandbox_games(2, game_timeout_s=180)
    assert len(rep.games) == 2
    for g in rep.games:
        assert g.completed, g.reason
        assert g.result in ("1-0", "0-1", "1/2-1/2")
    assert rep.rejected_actions == 0, "nenhuma ação ilegal pode chegar ao tabuleiro"
    assert rep.illegal_moves_sent == 0
    assert not rep.incidents.get("verification_mismatch")
    agent_moves = sum(g.agent_moves for g in rep.games)
    assert rep.verified_moves >= agent_moves - 2  # último lance pode encerrar o jogo antes da verificação


def _wait(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_gui_autoplay_then_emergency_stop(qgui):
    """Abre a janela, ativa o agente (renderização interna), confirma lances e PARA com F12."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from argus.bootstrap import Services
    from argus.ui.main_window import MainWindow

    services = Services()
    services.settings.stable_frames = 2
    win = MainWindow(services)
    win.resize(1200, 800)
    win.show()
    win.goto("sandbox")
    page = win.sandbox
    page.source.setCurrentIndex(1)  # renderização interna: não depende de display real
    page.opp_time.setValue(0.02)
    page.start_agent()
    assert page.agent_running
    ctrl = win.sessions.controller
    assert ctrl is not None
    assert _wait(qgui, lambda: ctrl.verified_moves >= 3, 60), "agente não confirmou lances"
    QTest.keyClick(win, Qt.Key.Key_F12)
    assert _wait(qgui, lambda: not win.sessions.running, 3)
    assert ctrl.state == AppState.STOPPED
    plies = len(page.game.board.move_stack)
    _wait(qgui, lambda: False, 1.0)
    assert len(page.game.board.move_stack) <= plies + 1  # nada mais é executado após PARAR
    assert page.game.stats.rejected_actions == 0
    # o usuário recupera o controle: pode mover as peças do agente
    assert page.model.agent_controlled is None
    win.close()


def test_qt_target_clicks_only_own_widget(qgui):
    from argus.sandbox.game import ClickOutcome, SandboxBoardModel, SandboxGame
    from argus.ui.components.chess_board_widget import ChessBoardWidget
    from argus.ui.sandbox_target import QtSandboxTarget

    game = SandboxGame()
    w = ChessBoardWidget()
    w.set_model(SandboxBoardModel(game))
    w.resize(400, 400)
    w.show()
    target = QtSandboxTarget(w)
    out = target.click_squares([chess.E2, chess.E4])
    assert out == [ClickOutcome.SELECTED, ClickOutcome.MOVED]
    assert game.board.peek() == chess.Move.from_uci("e2e4")
    # abort consultado antes de cada clique
    out2 = target.click_squares([chess.E7, chess.E5], abort=lambda: True)
    assert out2 == [] and len(game.board.move_stack) == 1
    w.close()


def test_gui_agent_level_and_learning_record(qgui):
    """Nível escolhido na GUI chega ao agente; partidas terminadas entram no placar por nível."""
    from argus.bootstrap import Services
    from argus.ui.main_window import MainWindow

    services = Services()
    services.settings.stable_frames = 2
    win = MainWindow(services)
    win.resize(1200, 800)
    win.show()
    win.goto("sandbox")
    page = win.sandbox
    assert page.learning is not None
    page.source.setCurrentIndex(1)
    page.opp_time.setValue(0.02)
    page.agent_level.setCurrentIndex(page.agent_level.findData("iniciante"))
    page.opp_level.setCurrentIndex(page.opp_level.findData("forte"))
    assert not page.skill.isEnabled()  # Skill Level só com o adversário "Stockfish (Skill Level)"
    msgs: list[str] = []
    win.sessions.bridge.message.connect(lambda _lvl, text: msgs.append(text))
    games_before, _ = page.learning.counts()
    page.start_agent()
    ctrl = win.sessions.controller
    assert ctrl is not None and ctrl.config.move_policy is not None
    assert ctrl.config.move_policy.strength.key == "iniciante"
    assert not page.agent_level.isEnabled() and not page.opp_level.isEnabled()
    assert page.opponent is not None and page.opponent.policy is not None
    assert page.opponent.policy.strength.key == "forte"
    assert _wait(qgui, lambda: ctrl.verified_moves >= 3, 60)
    assert any(m.startswith("Agente (Iniciante):") for m in msgs)
    # Fim de partida (sinalizado pela thread de quem fez o último lance) vai para o SQLite pela UI
    mate = chess.Board()
    for san in ("f3", "e5", "g4", "Qh4#"):
        mate.push_san(san)
    page._game_finished_threadsafe(mate, chess.WHITE)
    assert _wait(qgui, lambda: page.learning.counts()[0] == games_before + 1, 3)
    assert "Iniciante × Forte" in page.perf.text()
    win.sessions.stop()
    assert _wait(qgui, lambda: page.agent_level.isEnabled(), 3)
    assert page.game.stats.rejected_actions == 0
    win.close()


def test_headless_levels_and_learning(qgui, tmp_path):
    """Agente "iniciante" contra adversário "super" com aprendizado: tudo legal e registrado."""
    from argus.sandbox.headless import run_sandbox_games
    from argus.storage.learning import LearningStore

    store = LearningStore(tmp_path / "learn.sqlite3")
    rep = run_sandbox_games(
        1, game_timeout_s=180, agent_level="iniciante", opponent_level="super", learning=store, seed=11
    )
    g = rep.games[0]
    assert g.completed, g.reason
    assert rep.rejected_actions == 0 and rep.illegal_moves_sent == 0
    assert not rep.incidents.get("verification_mismatch")
    if g.result != "*":
        games, moves = store.counts()
        assert games == 1 and moves > 0
        (rec,) = store.level_records()
        assert (rec.agent_level, rec.opponent_level) == ("iniciante", "super")
    assert g.agent_acpl is not None and g.agent_acpl > 0


def test_gui_you_choose_mode_executes_selected_candidate(qgui):
    """Modo "Você escolhe": o agente espera, mostra candidatos e executa o lance escolhido."""
    from argus.bootstrap import Services
    from argus.ui.main_window import MainWindow

    services = Services()
    services.settings.stable_frames = 2
    services.settings.multipv = 4
    win = MainWindow(services)
    win.resize(1200, 800)
    win.show()
    win.goto("sandbox")
    page = win.sandbox
    page.source.setCurrentIndex(1)
    page.opp_time.setValue(0.02)
    page.color.setCurrentIndex(0)
    page.agent_level.setCurrentIndex(page.agent_level.findData("manual"))
    assert not page.agent_pers.isEnabled() and not page.natural.isEnabled()
    page.start_agent()
    ctrl = win.sessions.controller
    assert ctrl is not None and ctrl.config.manual_choice and ctrl.config.move_policy is None
    assert _wait(qgui, lambda: page.cands.play_enabled and len(page.cands.candidates) >= 2, 30)
    # Nada é executado enquanto você não escolhe
    _wait(qgui, lambda: False, 0.5)
    assert page.game.board.move_stack == []
    pick = page.cands.candidates[1]  # deliberadamente não o melhor lance
    page.cands.playRequested.emit(pick.move_uci)
    assert _wait(qgui, lambda: ctrl.verified_moves >= 1, 15)
    assert page.game.board.move_stack[0].uci() == pick.move_uci
    win.sessions.stop()
    assert page.game.stats.rejected_actions == 0
    win.close()


def test_choice_outside_waiting_position_is_ignored(recognizer):
    """Escolha sem o agente aguardando (ou para posição antiga) não executa nada."""
    from argus.execution.local_sandbox import HeadlessSandboxTarget, LocalSandboxExecutor
    from argus.orchestrator.controller import ControllerConfig, SessionController
    from argus.orchestrator.event_bus import ControllerListener
    from argus.sandbox.game import SandboxBoardModel, SandboxGame

    game = SandboxGame()
    executor = LocalSandboxExecutor(HeadlessSandboxTarget(SandboxBoardModel(game)))
    ctrl = SessionController(recognizer, None, executor, ControllerConfig(manual_choice=True))
    msgs: list[str] = []

    class L(ControllerListener):
        def on_message(self, level: str, text: str) -> None:
            msgs.append(text)

    ctrl.add_listener(L())
    ctrl._apply_command("choose", "e2e4")
    assert any("ignorada" in m for m in msgs)
    assert executor.log == [] and game.board.move_stack == []
