from __future__ import annotations

import chess
import pytest

from argus.domain.types import AppState
from argus.execution.base import ExecutionRequest, ExecutionStatus
from argus.execution.local_sandbox import (
    AuthorizedSandboxTarget,
    HeadlessSandboxTarget,
    LocalSandboxExecutor,
    is_authorized_target,
)
from argus.execution.no_op import NoOpExecutor
from argus.execution.safety import SafetyGuard
from argus.orchestrator.state_machine import InvalidTransitionError, StateMachine
from argus.sandbox.game import ClickOutcome, SandboxBoardModel, SandboxGame


# ------------------------------------------------------------- máquina de estados
def test_state_machine_transitions():
    seen = []
    sm = StateMachine(lambda o, n, r: seen.append((o, n)))
    assert sm.to(AppState.CALIBRATING)
    assert not sm.to(AppState.CALIBRATING)  # idempotente
    sm.to(AppState.WATCHING)
    sm.to(AppState.PAUSED)
    with pytest.raises(InvalidTransitionError):
        sm.to(AppState.EXECUTING_LOCAL)  # nunca executar a partir de pausa
    assert not sm.try_to(AppState.EXECUTING_LOCAL)
    sm.to(AppState.STOPPED)
    assert seen[-1] == (AppState.PAUSED, AppState.STOPPED)


def test_execution_only_from_proposing():
    sm = StateMachine()
    sm.to(AppState.WATCHING)
    assert not sm.try_to(AppState.EXECUTING_LOCAL)
    sm.to(AppState.PROPOSING)
    assert sm.try_to(AppState.EXECUTING_LOCAL)


# ------------------------------------------------------------------ segurança
def _setup(agent=chess.WHITE):
    game = SandboxGame(agent)
    model = SandboxBoardModel(game)
    model.agent_controlled = agent
    ex = LocalSandboxExecutor(HeadlessSandboxTarget(model))
    ex.guard.arm()
    return game, model, ex


def _req(move="e2e4", pid="p1", fen=chess.STARTING_FEN, conf=0.95, color=chess.WHITE):
    return ExecutionRequest(chess.Move.from_uci(move), pid, fen, conf, color)


def test_executes_once_and_is_idempotent():
    game, _, ex = _setup()
    r = ex.execute(_req(), "p1")
    assert r.status == ExecutionStatus.EXECUTED
    assert game.board.peek() == chess.Move.from_uci("e2e4")
    again = ex.execute(_req(), "p1")
    assert again.status == ExecutionStatus.ALREADY_EXECUTED
    assert len(game.board.move_stack) == 1


@pytest.mark.parametrize(
    ("req_kwargs", "current", "reason"),
    [
        ({"pid": "old"}, "new", "position_id desatualizado"),
        ({"conf": 0.3}, "p1", "confiança visual baixa"),
        ({"color": chess.BLACK}, "p1", "não é a vez do agente"),
        ({"move": "e2e5"}, "p1", "lance ilegal"),
    ],
)
def test_guard_blocks(req_kwargs, current, reason):
    game, _, ex = _setup()
    r = ex.execute(_req(**req_kwargs), current)
    assert r.status == ExecutionStatus.BLOCKED
    assert any(reason in x for x in r.reasons)
    assert not game.board.move_stack


def test_disarmed_and_unverified_metadata_block():
    _game, _, ex = _setup()
    ex.guard.disarm()
    assert ex.execute(_req(), "p1").status == ExecutionStatus.BLOCKED
    ex.guard.arm()
    ex.metadata_verified = False
    r = ex.execute(_req(pid="p2"), "p2")
    assert r.status == ExecutionStatus.BLOCKED and any("metadados" in x for x in r.reasons)


def test_arbitrary_targets_are_never_authorized():
    """Teste negativo: autoplay nunca é liberado para janelas/objetos arbitrários."""

    class FakeWindow:
        model = SandboxBoardModel(SandboxGame())

        def click_squares(self, squares, abort=None, timeout=2.0):
            raise AssertionError("não deveria clicar")

    class ExternalTarget(AuthorizedSandboxTarget):  # subclasse fora dos módulos do ARGUS
        model = SandboxBoardModel(SandboxGame())

        def click_squares(self, squares, abort=None, timeout=2.0):
            raise AssertionError("não deveria clicar")

    assert not is_authorized_target(FakeWindow())
    assert not is_authorized_target(ExternalTarget())
    for target in (FakeWindow(), ExternalTarget()):
        ex = LocalSandboxExecutor(target, SafetyGuard())
        ex.guard.arm()
        r = ex.execute(_req(), "p1")
        assert r.status == ExecutionStatus.BLOCKED
        assert any("não autorizado" in x for x in r.reasons)


def test_noop_never_acts():
    r = NoOpExecutor().execute(_req(), "p1")
    assert r.status == ExecutionStatus.NOT_SUPPORTED


def test_cancel_aborts_before_click():
    game, _, ex = _setup()
    ex.cancel()
    assert ex.execute(_req(), "p1").status == ExecutionStatus.BLOCKED
    assert not game.board.move_stack


# --------------------------------------------------------------- modelo sandbox
def test_click_flow_castling_and_promotion():
    game = SandboxGame()
    m = SandboxBoardModel(game)
    game.board = chess.Board("r3k2r/pppqbppp/2np1n2/4p3/4P3/2NP1N2/PPPQBPPP/R3K2R w KQkq - 0 1")
    assert m.click(chess.E1) == ClickOutcome.SELECTED
    assert m.click(chess.G1) == ClickOutcome.MOVED
    assert game.board.peek() == chess.Move.from_uci("e1g1")
    game.board = chess.Board("8/P5k1/8/8/8/8/6K1/8 w - - 0 1")
    clicks = m.clicks_for_move(chess.Move.from_uci("a7a8n"))
    outcomes = [m.click(sq) for sq in clicks]
    assert outcomes == [ClickOutcome.SELECTED, ClickOutcome.PROMOTION_PENDING, ClickOutcome.MOVED]
    assert game.board.peek().promotion == chess.KNIGHT


def test_human_cannot_move_agent_pieces():
    game = SandboxGame(chess.WHITE)
    m = SandboxBoardModel(game)
    m.agent_controlled = chess.WHITE
    assert m.click(chess.E2, by_agent=False) == ClickOutcome.IGNORED
    assert m.click(chess.E2, by_agent=True) == ClickOutcome.SELECTED


def test_illegal_click_is_rejected_and_counted():
    game = SandboxGame()
    m = SandboxBoardModel(game)
    m.click(chess.E2)
    assert m.click(chess.E5) == ClickOutcome.REJECTED
    assert game.stats.rejected_actions == 1


def test_game_finish_records_pgn():
    game = SandboxGame(chess.WHITE)
    for san in ("f3", "e5", "g4", "Qh4#"):
        game.push(game.board.parse_san(san), by_agent=game.board.turn == chess.WHITE)
    assert game.is_over and game.stats.agent_losses == 1
    assert game.history[0].headers["Result"] == "0-1"
