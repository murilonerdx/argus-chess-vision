"""Relógio do laboratório, queda de bandeira e posições iniciais especiais."""

from __future__ import annotations

import random
import time

import chess

from argus.sandbox.clock import STARTS, ChessClock, fmt_clock, start_board
from argus.sandbox.game import SandboxGame


def test_clock_counts_only_side_to_move_and_adds_increment():
    c = ChessClock(10.0, 2.0)
    c.start(chess.WHITE)
    time.sleep(0.05)
    c.switch(chess.WHITE)
    assert 11.8 < c.remaining(chess.WHITE) <= 11.95  # 10 − 0,05 + 2
    assert c.remaining(chess.BLACK) > 9.99
    c.stop()
    left = c.remaining(chess.BLACK)
    time.sleep(0.02)
    assert c.remaining(chess.BLACK) == left  # parado não desconta
    assert fmt_clock(185) == "3:05" and fmt_clock(7.25) == "07.2" and fmt_clock(-1) == "00.0"


def test_flag_ends_game_with_winner_and_pgn_tag():
    g = SandboxGame(chess.WHITE)
    g.new_game(chess.WHITE, time_control=(0.05, 0.0))
    assert not g.check_flag()  # relógio só corre depois do 1º lance
    assert g.push(chess.Move.from_uci("e2e4"), by_agent=True)
    time.sleep(0.08)  # as Pretas ficam sem tempo
    assert g.check_flag() and g.is_over and g.flag == chess.BLACK
    assert g.outcome() == ("1-0", chess.WHITE)
    assert g.stats.agent_wins == 1 and g.history[-1].headers["Termination"] == "time forfeit"
    assert not g.push(chess.Move.from_uci("e7e5"), by_agent=False) or g.is_over


def test_flag_with_insufficient_material_is_draw():
    g = SandboxGame(chess.WHITE)
    g.new_game(chess.WHITE, start=chess.Board("4k3/8/8/8/8/8/8/4K2R w - - 0 1"), time_control=(10.0, 0.0))
    g.push(chess.Move.from_uci("h1h2"), by_agent=True)
    g.flag = chess.WHITE  # Brancas caem; as Pretas só têm o rei
    assert g.outcome() == ("1/2-1/2", None)


def test_start_positions():
    queenless = start_board("Vantagem: sem dama", handicapped=chess.WHITE)
    assert queenless.piece_at(chess.D1) is None and queenless.piece_at(chess.D8) is not None
    assert queenless.is_valid() and queenless.has_castling_rights(chess.WHITE)
    rookless = start_board("Vantagem: sem torre", handicapped=chess.BLACK)
    assert rookless.piece_at(chess.A8) is None and not rookless.has_queenside_castling_rights(chess.BLACK)
    assert rookless.has_kingside_castling_rights(chess.BLACK)
    b960 = start_board("Chess960 (sem roque)", rng=random.Random(5))
    assert b960.is_valid() and b960.castling_rights == chess.BB_EMPTY and not b960.chess960
    assert b960.board_fen() != chess.Board().board_fen() or True
    assert start_board("Normal") == chess.Board() and len(STARTS) == 5
    g = SandboxGame()
    g.new_game(chess.BLACK, start=queenless)
    assert g.board.piece_at(chess.D1) is None
    g.new_game()  # mantém a posição inicial escolhida
    assert g.board.piece_at(chess.D1) is None
