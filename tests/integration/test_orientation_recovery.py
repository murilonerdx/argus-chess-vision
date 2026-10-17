"""Orientação automática, inversões de tabuleiro, lances perdidos e reancoragem (pixels reais)."""

from __future__ import annotations

import threading
import time

import chess
import numpy as np
import pytest

from argus.capture.replay_provider import CallableCapture
from argus.chess.fen import START_PLACEMENT, rotate_placement
from argus.chess.legal_reconciler import LegalReconciler
from argus.domain.types import Orientation
from argus.orchestrator.controller import ControllerConfig, SessionController, SessionMode
from argus.orchestrator.event_bus import ControllerListener
from argus.sandbox.render import render_board_rgb


def test_rotate_placement_and_find_path():
    assert rotate_placement(START_PLACEMENT) == "RNBKQBNR/PPPPPPPP/8/8/8/8/pppppppp/rnbkqbnr"
    assert rotate_placement(rotate_placement("8/8/8/3k4/8/8/2K5/8")) == "8/8/8/3k4/8/8/2K5/8"
    start = chess.Board()
    target = chess.Board()
    for san in ("d4", "Nf6", "c4", "e6"):
        target.push_san(san)
    path = LegalReconciler.find_path(start, target.board_fen(), 4)
    assert path is not None and len(path) == 4
    replay = start.copy()
    for mv in path:
        replay.push(mv)
    assert replay.board_fen() == target.board_fen()
    assert LegalReconciler.find_path(start, target.board_fen(), 3) is None  # 4 lances não cabem em 3
    assert LegalReconciler.find_path(start, "8/8/8/8/8/8/8/K6k", 4) is None


def test_tracker_reanchor_infers_turn():
    from argus.chess.game_tracker import GameTracker

    tr = GameTracker()
    tr.reset_to_start()
    after = chess.Board()
    for san in ("e4", "e5", "Nf3", "Nc6", "Bb5"):
        after.push_san(san)
    # Muitas mudanças (5 lances): o caminho existe, mas a reancoragem deve deduzir a vez
    pos = tr.reanchor(after.board_fen())
    assert pos is None  # chegaram peças das duas cores: vez ambígua
    one_side = chess.Board()
    one_side.push_san("e4")
    pos = tr.reanchor(one_side.board_fen())
    assert pos is not None and " b " in pos.fen and not pos.metadata_verified
    assert "KQkq" in pos.fen


class _Screen:
    """Tela sintética: um tabuleiro renderizado que o teste altera (orientação e lances)."""

    def __init__(self) -> None:
        self.board = chess.Board()
        self.orientation = Orientation.WHITE_BOTTOM
        self.lock = threading.Lock()

    def frame(self) -> np.ndarray:
        with self.lock:
            b, o = self.board.copy(), self.orientation
        last = (b.peek().from_square, b.peek().to_square) if b.move_stack else ()
        return render_board_rgb(b, 400, o, "green", margin=16, highlights=last)


class _Msgs(ControllerListener):
    def __init__(self) -> None:
        self.msgs: list[str] = []
        self.orients: list[tuple[Orientation, chess.Color | None]] = []

    def on_message(self, level: str, text: str) -> None:
        self.msgs.append(text)

    def on_orientation(self, orientation: Orientation, my_color: chess.Color | None) -> None:
        self.orients.append((orientation, my_color))


def _wait(cond, timeout: float = 15.0) -> bool:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def session(recognizer):
    screen = _Screen()
    ctrl = SessionController(recognizer, None, None, ControllerConfig(stable_frames=2))
    msgs = _Msgs()
    ctrl.add_listener(msgs)
    yield screen, ctrl, msgs
    ctrl.stop()


def _start(ctrl, screen, **kw):
    cap = CallableCapture(screen.frame, (432, 432), 25)
    ctrl.start(cap, SessionMode.OBSERVE, **kw)


def _tracked(ctrl):
    b = ctrl.tracker.board
    return b.board_fen() if b is not None else None


def test_wrong_locked_orientation_is_fixed_and_my_color_follows(session):
    screen, ctrl, msgs = session
    screen.orientation = Orientation.BLACK_BOTTOM  # você joga de Pretas, mas o app começa "Brancas embaixo"
    _start(ctrl, screen, orientation=Orientation.WHITE_BOTTOM, my_color=chess.WHITE, my_color_is_bottom=True)
    assert _wait(lambda: ctrl.orientation == Orientation.BLACK_BOTTOM and _tracked(ctrl) == START_PLACEMENT)
    assert ctrl.my_color == chess.BLACK
    assert msgs.orients and msgs.orients[-1] == (Orientation.BLACK_BOTTOM, chess.BLACK)
    assert any("partida nova" in m for m in msgs.msgs)


def test_auto_mode_detects_bottom_color(session):
    screen, ctrl, _msgs = session
    screen.orientation = Orientation.BLACK_BOTTOM
    _start(ctrl, screen, orientation=None, my_color=None, my_color_is_bottom=True)
    assert _wait(lambda: ctrl.my_color == chess.BLACK and _tracked(ctrl) == START_PLACEMENT)


def test_new_game_with_other_color_and_midgame_board_flip(session):
    screen, ctrl, msgs = session
    _start(ctrl, screen, orientation=None, my_color=None, my_color_is_bottom=True)
    assert _wait(lambda: ctrl.my_color == chess.WHITE and _tracked(ctrl) == START_PLACEMENT)
    with screen.lock:
        screen.board.push_san("e4")
    assert _wait(lambda: ctrl.tracker.board is not None and len(ctrl.tracker.board.move_stack) == 1)
    # o tabuleiro gira no site: mesma partida, e a SUA cor é sempre a de baixo
    with screen.lock:
        screen.orientation = Orientation.BLACK_BOTTOM
    assert _wait(lambda: ctrl.orientation == Orientation.BLACK_BOTTOM)
    assert ctrl.my_color == chess.BLACK and len(ctrl.tracker.board.move_stack) == 1
    with screen.lock:
        screen.board.push_san("c5")
    assert _wait(lambda: ctrl.tracker.board is not None and len(ctrl.tracker.board.move_stack) == 2)
    # partida nova: agora você é das Pretas (o site mostra as Pretas embaixo)… gira de novo para Brancas?
    with screen.lock:
        screen.board = chess.Board()
        screen.orientation = Orientation.WHITE_BOTTOM
    assert _wait(lambda: ctrl.orientation == Orientation.WHITE_BOTTOM and _tracked(ctrl) == START_PLACEMENT)
    assert ctrl.my_color == chess.WHITE
    assert any("Nova partida" in m or "partida nova" in m for m in msgs.msgs)


def test_missed_moves_are_recovered(session):
    screen, ctrl, msgs = session
    _start(ctrl, screen, orientation=Orientation.WHITE_BOTTOM, my_color=chess.WHITE, my_color_is_bottom=True)
    assert _wait(lambda: _tracked(ctrl) == START_PLACEMENT)
    with screen.lock:  # 3 meios-lances de uma vez (o app "piscou")
        for san in ("d4", "d5", "c4"):
            screen.board.push_san(san)
        expected = screen.board.board_fen()
    assert _wait(lambda: _tracked(ctrl) == expected), msgs.msgs[-3:]
    assert ctrl.tracker.board.turn == chess.BLACK and ctrl.tracker.position().metadata_verified
    assert any(m.startswith("Recuperados 3") for m in msgs.msgs)


def test_reanchor_when_no_legal_path(session):
    screen, ctrl, msgs = session
    _start(ctrl, screen, orientation=Orientation.WHITE_BOTTOM, my_color=chess.WHITE, my_color_is_bottom=True)
    assert _wait(lambda: _tracked(ctrl) == START_PLACEMENT)
    # posição sem caminho legal curto a partir do início, com só peças brancas "chegando"
    target = chess.Board("rnbqkbnr/pppppppp/8/8/2B1P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 0 1")
    with screen.lock:
        screen.board = target
    assert _wait(lambda: _tracked(ctrl) == target.board_fen(), 20), msgs.msgs[-3:]
    pos = ctrl.tracker.position()
    assert pos is not None and " b " in pos.fen and not pos.metadata_verified
    assert any("Reancorado" in m for m in msgs.msgs)


def test_flip_with_moves_in_between_is_found_by_legality(session):
    """A tela girou E saíram lances enquanto isso: a leitura direta não segue a partida, a girada segue."""
    screen, ctrl, msgs = session
    _start(ctrl, screen, orientation=None, my_color=None, my_color_is_bottom=True)
    assert _wait(lambda: ctrl.my_color == chess.WHITE and _tracked(ctrl) == START_PLACEMENT)
    with screen.lock:
        screen.board.push_san("e4")
    assert _wait(lambda: ctrl.tracker.board is not None and len(ctrl.tracker.board.move_stack) == 1)
    with screen.lock:
        screen.orientation = Orientation.BLACK_BOTTOM
        for san in ("c5", "Nf3"):
            screen.board.push_san(san)
        expected = screen.board.board_fen()
    assert _wait(lambda: ctrl.orientation == Orientation.BLACK_BOTTOM and _tracked(ctrl) == expected), (
        msgs.msgs[-4:]
    )
    assert ctrl.my_color == chess.BLACK
    assert len(ctrl.tracker.board.move_stack) == 3 and not any("Reancorado" in m for m in msgs.msgs)
    assert any("a leitura girada segue a partida" in m for m in msgs.msgs)


def test_midgame_start_with_wrong_orientation_is_flipped_by_the_screen(session):
    """Começou no meio da partida com a orientação errada (ex.: cor escolhida errada): a própria imagem
    corrige quem está embaixo, e a sua cor acompanha."""
    screen, ctrl, msgs = session
    mid = chess.Board()
    for san in ("d4", "Nf6", "c4", "e6", "Nc3", "Bb4", "e3", "O-O"):
        mid.push_san(san)
    with screen.lock:
        screen.board = mid
        screen.orientation = Orientation.BLACK_BOTTOM
    _start(ctrl, screen, orientation=Orientation.WHITE_BOTTOM, my_color=chess.WHITE, my_color_is_bottom=True)
    assert _wait(lambda: ctrl.orientation == Orientation.BLACK_BOTTOM), msgs.msgs[-4:]
    assert ctrl.my_color == chess.BLACK
    assert ctrl.incidents["orientation_flip"] >= 1


CASTLING_GAME = (
    "e4",
    "e5",
    "Nf3",
    "Nc6",
    "Bc4",
    "Bc5",
    "O-O",
    "Nf6",
    "d3",
    "O-O",
    "Nc3",
    "d6",
    "Be3",
    "Bxe3",
)
LONG_CASTLE_GAME = ("d4", "d5", "Nc3", "Nc6", "Bf4", "Bf5", "Qd2", "Qd7", "O-O-O", "O-O-O", "e3", "e6")


@pytest.mark.parametrize("orientation", [Orientation.WHITE_BOTTOM, Orientation.BLACK_BOTTOM])
@pytest.mark.parametrize("game", [CASTLING_GAME, LONG_CASTLE_GAME], ids=["roque-curto", "roque-longo"])
def test_castling_by_either_side_keeps_the_game(session, orientation, game):
    screen, ctrl, msgs = session
    screen.orientation = orientation
    _start(ctrl, screen, orientation=None, my_color=None, my_color_is_bottom=True)
    assert _wait(lambda: _tracked(ctrl) == START_PLACEMENT)
    for i, san in enumerate(game, start=1):
        with screen.lock:
            screen.board.push_san(san)
            expected = screen.board.board_fen()
        assert _wait(lambda e=expected: _tracked(ctrl) == e), (san, msgs.msgs[-4:])
        assert len(ctrl.tracker.board.move_stack) == i
    assert not any("Reancorado" in m or "perdido" in m.lower() for m in msgs.msgs), msgs.msgs


def test_castling_animation_king_before_rook(session):
    """Sites animam o roque: por um instante o rei já está em g8 e a torre ainda em h8."""
    screen, ctrl, msgs = session
    _start(ctrl, screen, orientation=None, my_color=None, my_color_is_bottom=True)
    assert _wait(lambda: _tracked(ctrl) == START_PLACEMENT)
    for san in CASTLING_GAME[:9]:  # até 5.d3; agora as Pretas rocam
        with screen.lock:
            screen.board.push_san(san)
            expected = screen.board.board_fen()
        assert _wait(lambda e=expected: _tracked(ctrl) == e), (san, msgs.msgs[-4:])
    half = screen.board.copy()
    half.remove_piece_at(chess.E8)
    half.set_piece_at(chess.G8, chess.Piece(chess.KING, chess.BLACK))  # rei chegou, torre ainda não
    with screen.lock:
        real = screen.board
        screen.board = chess.Board(half.fen())
    time.sleep(0.5)  # meio do roque fica parado na tela (animação lenta / quadro capturado no meio)
    with screen.lock:
        real.push_san("O-O")
        screen.board = real
        expected = real.board_fen()
    assert _wait(lambda: _tracked(ctrl) == expected), msgs.msgs[-4:]
    assert ctrl.tracker.board.move_stack[-1].uci() == "e8g8"
    assert not any("Reancorado" in m for m in msgs.msgs), msgs.msgs


def test_midgame_start_without_castling_rights_still_follows_castling(session):
    """Começou no meio da partida e os direitos de roque não foram marcados: o roque continua sendo seguido."""
    from argus.chess.fen import FenMetadata

    screen, ctrl, msgs = session
    mid = chess.Board()
    for san in CASTLING_GAME[:9]:
        mid.push_san(san)
    with screen.lock:
        screen.board = mid.copy()
    _start(ctrl, screen, orientation=Orientation.WHITE_BOTTOM, my_color=chess.WHITE, my_color_is_bottom=True)
    assert _wait(lambda: ctrl.tracker.status.name == "UNSYNCED" or _tracked(ctrl) is not None)
    ctrl.set_initial_position(mid.board_fen(), FenMetadata(turn=chess.BLACK, castling="-", verified=True))
    assert _wait(lambda: _tracked(ctrl) == mid.board_fen())
    with screen.lock:
        screen.board.push_san("O-O")
        expected = screen.board.board_fen()
    assert _wait(lambda: _tracked(ctrl) == expected), msgs.msgs[-4:]
    assert ctrl.tracker.board.move_stack[-1].uci() == "e8g8"
    assert not any("Reancorado" in m for m in msgs.msgs), msgs.msgs
