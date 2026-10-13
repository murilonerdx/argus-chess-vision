"""Replay de uma partida documentada pelo pipeline completo (captura gravada -> controlador)."""

from __future__ import annotations

import time

import chess
import chess.pgn
import pytest

from argus.capture.replay_provider import CallableCapture, RecordedFramesCapture
from argus.chess.analysis import AnalysisProfile
from argus.chess.pgn import board_to_pgn
from argus.domain.types import AppState, Orientation
from argus.orchestrator.controller import ControllerConfig, SessionController, SessionMode
from argus.orchestrator.event_bus import ControllerListener

# Roque dos dois lados, en passant (3.exd6) e sub-promoção com captura (5.cxb8=N).
GAME = "e4 a6 e5 d5 exd6 Nf6 dxc7 e6 cxb8=N Bd6 Nf3 O-O Bd3 Rxb8 O-O Qc7 Nc3 b5"


class Rec(ControllerListener):
    def __init__(self) -> None:
        self.states, self.positions, self.analyses, self.meta_requests, self.msgs = [], [], [], [], []

    def on_state(self, old, new, reason):
        self.states.append(new)

    def on_position(self, p):
        self.positions.append(p)

    def on_analysis(self, a):
        self.analyses.append(a)

    def on_needs_metadata(self, obs):
        self.meta_requests.append(obs)

    def on_message(self, level, text):
        self.msgs.append((level, text))


def _frames(qgui, sans: str, orientation=Orientation.WHITE_BOTTOM, skip=()):
    from argus.sandbox.render import render_board_rgb

    b = chess.Board()
    frames = [render_board_rgb(b, 360, orientation, "green", margin=18)]
    for i, san in enumerate(sans.split()):
        mv = b.push_san(san)
        if i in skip:
            continue  # simula lances perdidos (tela mudou duas vezes entre observações)
        frames.append(
            render_board_rgb(
                b, 360, orientation, "green", margin=18, highlights=(mv.from_square, mv.to_square)
            )
        )
    return b, frames


def _run(recognizer, capture, engine=None, timeout=60):
    ctrl = SessionController(
        recognizer, engine, config=ControllerConfig(stable_frames=2, profile=AnalysisProfile("t", 0.05, 1))
    )
    rec = Rec()
    ctrl.add_listener(rec)
    ctrl.start(capture, SessionMode.OBSERVE)
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout and not capture.finished:
        time.sleep(0.05)
    time.sleep(0.5)
    ctrl.stop()
    return ctrl, rec


@pytest.mark.parametrize("orientation", list(Orientation))
def test_replay_documented_game_and_export_pgn(qgui, recognizer, orientation):
    final, frames = _frames(qgui, GAME, orientation, skip=(10,))
    cap = RecordedFramesCapture(frames, target_fps=60, hold=4)
    ctrl, rec = _run(recognizer, cap)
    tracked = ctrl.tracker.board
    assert tracked is not None
    assert [m.uci() for m in tracked.move_stack] == [m.uci() for m in final.move_stack]
    assert ctrl.state == AppState.STOPPED
    pgn = board_to_pgn(tracked, "teste")
    game = chess.pgn.read_game(__import__("io").StringIO(pgn))
    assert game is not None and game.end().board().fen() == final.fen()
    assert not rec.meta_requests  # partiu da posição inicial: nenhum metadado pedido


def test_midgame_start_requests_metadata_and_never_assumes(qgui, recognizer):
    from argus.sandbox.render import render_board_rgb

    b = chess.Board()
    for san in ["e4", "e5", "Nf3"]:
        b.push_san(san)
    img = render_board_rgb(b, 360, Orientation.WHITE_BOTTOM, margin=18)
    cap = RecordedFramesCapture([img], target_fps=60, hold=20)
    ctrl, rec = _run(recognizer, cap)
    assert rec.meta_requests, "deveria pedir lado a jogar/roque"
    assert ctrl.tracker.board is None  # nenhum estado completo inventado
    assert not rec.positions


@pytest.mark.stockfish
def test_analysis_follows_position_and_stop_is_immediate(qgui, recognizer):
    from argus.chess.stockfish_client import EngineOptions, StockfishClient
    from argus.sandbox.render import render_board_rgb

    img = render_board_rgb(chess.Board(), 360, Orientation.WHITE_BOTTOM, margin=18)
    cap = CallableCapture(lambda: img, (396, 396), target_fps=30)
    engine = StockfishClient(options=EngineOptions(threads=1, hash_mb=16))
    ctrl = SessionController(
        recognizer, engine, config=ControllerConfig(stable_frames=2, profile=AnalysisProfile("long", 20.0, 3))
    )
    rec = Rec()
    ctrl.add_listener(rec)
    ctrl.start(cap, SessionMode.OBSERVE)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 10 and ctrl.state != AppState.THINKING:
        time.sleep(0.02)
    assert ctrl.state == AppState.THINKING
    t1 = time.monotonic()
    while time.monotonic() - t1 < 5 and not rec.analyses:
        time.sleep(0.05)
    assert rec.analyses and not rec.analyses[-1].complete  # parciais chegando durante o cálculo
    # pausa e retomada
    ctrl.pause()
    assert ctrl.state == AppState.PAUSED
    ctrl.resume()
    assert ctrl.state in (AppState.WATCHING, AppState.RECOGNIZING, AppState.SYNCING, AppState.THINKING)
    time.sleep(0.5)
    t1 = time.perf_counter()
    ctrl.stop()  # durante cálculo de 20 s
    assert time.perf_counter() - t1 < 1.5
    assert ctrl.state == AppState.STOPPED and not ctrl.running
    ctrl.stop()  # idempotente
    engine.close()
    best = [a for a in rec.analyses if a.best_move_uci]
    assert all(chess.Move.from_uci(a.best_move_uci) in chess.Board().legal_moves for a in best)


def test_autoplay_requires_sandbox_executor(recognizer):
    ctrl = SessionController(recognizer)
    cap = CallableCapture(lambda: None, (10, 10))
    with pytest.raises(PermissionError):
        ctrl.start(cap, SessionMode.SANDBOX_AUTOPLAY)


@pytest.mark.stockfish
def test_coach_reviews_every_move_live(qgui, recognizer):
    """Modo treinador: cada lance observado na tela recebe uma avaliação do motor."""
    from argus.chess.coach import MoveQuality
    from argus.chess.stockfish_client import EngineOptions, StockfishClient

    final, frames = _frames(qgui, "e4 e5 Qh5 Nc6 Qxf7+ Kxf7 Nf3 d5")
    cap = RecordedFramesCapture(frames, target_fps=30, hold=24)  # ~0,8 s por posição: dá tempo ao motor
    engine = StockfishClient(options=EngineOptions(threads=1, hash_mb=16))
    ctrl = SessionController(
        recognizer, engine, config=ControllerConfig(stable_frames=2, profile=AnalysisProfile("t", 0.1, 3))
    )
    reviews = []

    class L(ControllerListener):
        def on_move_review(self, review):
            reviews.append(review)

    ctrl.add_listener(L())
    ctrl.start(cap, SessionMode.OBSERVE, orientation=Orientation.WHITE_BOTTOM, my_color=chess.WHITE)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 60 and not cap.finished:
        time.sleep(0.05)
    time.sleep(1.0)
    ctrl.stop()
    engine.close()
    assert [m.uci() for m in ctrl.tracker.board.move_stack] == [m.uci() for m in final.move_stack]
    assert [r.ply for r in reviews] == list(range(1, 9))
    assert all(r.quality != MoveQuality.UNKNOWN for r in reviews)
    by_san = {r.san: r for r in reviews}
    assert by_san["Qxf7+"].quality == MoveQuality.BLUNDER  # entrega a dama
    assert by_san["Kxf7"].quality == MoveQuality.BEST
    assert ctrl.my_color == chess.WHITE
