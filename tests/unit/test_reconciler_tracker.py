"""Reconciliação por sucessores legais: captura, roque, en passant, promoção, lances perdidos."""

from __future__ import annotations

import dataclasses

import chess
import pytest

from argus.chess.fen import START_PLACEMENT, FenMetadata
from argus.chess.game_tracker import GameTracker, SyncStatus
from argus.chess.legal_reconciler import LegalReconciler, ReconcileKind
from argus.domain.types import BoardObservation, Orientation
from argus.vision.recognizer import BoardRecognizer
from tests.conftest import probs_for_board


def _after(fen: str, *sans: str) -> tuple[chess.Board, chess.Board]:
    b = chess.Board(fen)
    target = b.copy()
    for s in sans:
        target.push_san(s)
    return b, target


def test_unchanged():
    b = chess.Board()
    r = LegalReconciler().reconcile(b, probs_for_board(b))
    assert r.kind == ReconcileKind.UNCHANGED and r.moves == ()


@pytest.mark.parametrize(
    ("fen", "san"),
    [
        (chess.STARTING_FEN, "e4"),
        ("rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2", "exd5"),  # captura
        ("r3k2r/pppqbppp/2np1n2/4p3/4P3/2NP1N2/PPPQBPPP/R3K2R w KQkq - 0 1", "O-O"),
        ("r3k2r/pppqbppp/2np1n2/4p3/4P3/2NP1N2/PPPQBPPP/R3K2R w KQkq - 0 1", "O-O-O"),
        ("r3k2r/pppqbppp/2np1n2/4p3/4P3/2NP1N2/PPPQBPPP/R3K2R b KQkq - 0 1", "O-O"),
        ("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3", "exf6"),  # en passant
        ("8/P5k1/8/8/8/8/6K1/8 w - - 0 1", "a8=Q"),
        ("8/P5k1/8/8/8/8/6K1/8 w - - 0 1", "a8=N"),  # sub-promoção
        ("1n4k1/P7/8/8/8/8/6K1/8 w - - 0 1", "axb8=R"),  # captura com promoção
    ],
)
def test_single_move_types(fen, san):
    b, target = _after(fen, san)
    r = LegalReconciler().reconcile(b, probs_for_board(target))
    assert r.kind == ReconcileKind.MOVES
    assert r.moves[0] == b.parse_san(san)


def test_two_missed_plies():
    b, target = _after(chess.STARTING_FEN, "e4", "c5")
    r = LegalReconciler().reconcile(b, probs_for_board(target))
    assert r.kind == ReconcileKind.MOVES and len(r.moves) == 2


def test_ambiguous_promotion_is_uncertain_not_guessed():
    b, target = _after("8/P5k1/8/8/8/8/6K1/8 w - - 0 1", "a8=Q")
    # a casa a8 está dividida entre dama e torre: nunca adivinhar
    probs = probs_for_board(target, overrides={chess.A8: {"Q": 0.5, "R": 0.5}})
    r = LegalReconciler().reconcile(b, probs)
    assert r.kind == ReconcileKind.UNCERTAIN


def test_impossible_transition_is_no_match():
    b = chess.Board()
    target = chess.Board("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1")
    target.remove_piece_at(chess.D1)  # dama desaparece: nenhum lance legal explica
    target.remove_piece_at(chess.D8)
    target.remove_piece_at(chess.A1)
    r = LegalReconciler().reconcile(b, probs_for_board(target))
    assert r.kind == ReconcileKind.NO_MATCH


def _obs(board: chess.Board, conf: float = 0.97, frame: int = 1) -> BoardObservation:
    obs = BoardRecognizer.build_observation(
        probs_for_board(board, conf), frame, None, Orientation.WHITE_BOTTOM
    )
    return obs


def test_tracker_full_flow():
    t = GameTracker()
    assert t.update(_obs(chess.Board())).status == SyncStatus.UNSYNCED
    pos = t.reset_to_start()
    assert pos.metadata_verified
    b = chess.Board()
    b.push_san("d4")
    ev = t.update(_obs(b, frame=2))
    assert ev.status == SyncStatus.SYNCED and ev.new_moves_san == ("d4",)
    assert ev.position is not None and ev.position.position_id != pos.position_id
    # observação de baixa confiança não muda estado
    low = dataclasses.replace(_obs(b, frame=3), confidence=0.2, is_occluded=True)
    assert t.update(low).status == SyncStatus.UNCERTAIN
    # transição impossível -> LOST; volta ao estado verificado -> SYNCED
    bad = chess.Board(None)
    bad.set_board_fen("8/8/8/8/8/8/8/4K2k")
    assert t.update(_obs(bad, frame=4)).status == SyncStatus.LOST
    assert t.update(_obs(b, frame=5)).status == SyncStatus.SYNCED


def test_tracker_midgame_metadata_unverified_by_default():
    t = GameTracker()
    placement = "r1bqk1nr/pppp1ppp/2n5/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R"
    pos = t.reset_from_placement(placement, FenMetadata(chess.WHITE, "KQkq", "-", verified=False))
    assert not pos.metadata_verified
    assert " w KQkq " in pos.fen


def test_tracker_impossible_castling_rights_are_cleaned_and_unverified():
    t = GameTracker()
    pos = t.reset_from_placement("4k3/8/8/8/8/8/8/4K3", FenMetadata(chess.WHITE, "KQkq", "-", verified=True))
    assert not pos.metadata_verified and " w - " in pos.fen


def test_tracker_never_starts_from_non_start_image():
    """Teste negativo: uma imagem de meio de partida não define lado da vez."""
    t = GameTracker()
    b = chess.Board()
    b.push_san("e4")
    ev = t.update(_obs(b))
    assert ev.status == SyncStatus.UNSYNCED and ev.position is None


def test_start_placement_constant():
    assert chess.Board().board_fen() == START_PLACEMENT
