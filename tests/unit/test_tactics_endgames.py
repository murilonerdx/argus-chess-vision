"""Finais: catálogo, gerador aleatório (legalidade), classificação com motor falso e progresso."""

from __future__ import annotations

import random

import chess
import pytest

from argus.analysis.tactics import best_capture_see
from argus.chess.endgames import (
    CATALOG,
    SIGNATURES,
    EndgameGoal,
    EndgameRun,
    EndgameSpec,
    catalog_spec,
    classify,
    format_value,
    generate_endgame,
    parse_signature,
    random_position,
    signature_label,
)
from tests.unit.tactics_fakes import FakeEngine


def test_catalog_positions_are_legal_and_user_is_to_move():
    keys = {s.key for s in CATALOG}
    assert {"dama", "torre", "peao-ganho", "peao-empate", "lucena", "philidor", "bispo-cavalo"} <= keys
    for s in CATALOG:
        b = s.board
        assert b.is_valid() and not b.is_game_over(), s.key
        assert b.turn == s.user, s.key
        assert (s.goal.kind == "empate") == (s.goal.hold_moves > 0)
    assert catalog_spec("lucena").goal.kind == "vença" and catalog_spec("philidor").user == chess.BLACK
    with pytest.raises(KeyError):
        catalog_spec("nada")


def test_signatures():
    assert parse_signature("KRPvKR") == ([chess.KING, chess.ROOK, chess.PAWN], [chess.KING, chess.ROOK])
    assert signature_label("KRPvKR") == "T+P × T" and signature_label("KQvK") == "D × rei"
    assert signature_label("KBNvK") == "B+C × rei"
    for bad in ("KQK", "QvK", "KKvK", "KXvK"):
        with pytest.raises(ValueError):
            parse_signature(bad)


@pytest.mark.parametrize("signature", SIGNATURES)
def test_random_positions_are_legal(signature):
    rng = random.Random(11)
    strong, weak = parse_signature(signature)
    for i in range(150):
        turn = chess.WHITE if i % 2 else chess.BLACK
        b = random_position(signature, rng, turn)
        assert b.is_valid(), b.fen()  # inclui: reis não colados, sem xeque para quem não joga
        assert b.turn == turn and not b.is_game_over()
        assert not b.is_check() and best_capture_see(b)[1] <= 0  # posição "calma"
        for color, pieces in ((chess.WHITE, strong), (chess.BLACK, weak)):
            for pt in set(pieces):
                assert len(b.pieces(pt, color)) == pieces.count(pt)
        for sq in b.pieces(chess.PAWN, chess.WHITE) | b.pieces(chess.PAWN, chess.BLACK):
            assert 1 <= chess.square_rank(sq) <= 6
        assert chess.Board(b.fen()).is_valid()  # o FEN reproduz a posição
    loose = random_position("KQvK", random.Random(1), calm=False)
    assert loose.is_valid()


def test_classify_and_generate_with_fake_engine():
    class ScoreEngine(FakeEngine):
        """Avalia pela quantidade de peões: sem peão = vitória do forte; com peão = empate."""

        def analyse(self, board, position_id, profile):
            mv = next(iter(board.legal_moves)).uci()
            pawn = bool(board.pieces(chess.PAWN, chess.WHITE) | board.pieces(chess.PAWN, chess.BLACK))
            strong_white = len(board.pieces(chess.QUEEN, chess.WHITE)) > 0 or (
                pawn and board.pieces(chess.PAWN, chess.WHITE)
            )
            cp_white = (0 if pawn else 900) * (1 if strong_white else -1)
            stm = cp_white if board.turn == chess.WHITE else -cp_white
            self.table[board.epd()] = [([mv], stm, None)]
            return super().analyse(board, position_id, profile)

    eng = ScoreEngine()
    g = generate_endgame("KQvK", eng, "vitória", random.Random(2))
    assert g is not None and g.outcome == "vitória" and g.value_cp == 900 and g.board.turn == chess.WHITE
    spec = g.as_spec()
    assert spec.user == chess.WHITE and spec.goal.kind == "vença" and spec.board.is_valid()
    assert generate_endgame("KQvK", ScoreEngine(), "empate", random.Random(2), tries=5) is None
    d = generate_endgame("KPvK", ScoreEngine(), "empate", random.Random(3))
    assert d is not None and d.outcome == "empate" and d.board.turn == chess.BLACK
    ds = d.as_spec(hold_moves=12)
    assert ds.user == chess.BLACK and ds.goal == EndgameGoal("empate", hold_moves=12)
    # espelhado: o lado forte joga de Pretas
    f = generate_endgame("KQvK", ScoreEngine(), "vitória", random.Random(4), flip=True)
    assert f is not None and f.strong == chess.BLACK and f.board.turn == chess.BLACK
    assert f.board.pieces(chess.QUEEN, chess.BLACK) and f.as_spec().user == chess.BLACK
    assert classify(chess.Board("8/8/8/4k3/8/8/8/3QK3 w - - 0 1"), ScoreEngine(), chess.WHITE)[0] == "vitória"


def _spec(fen: str, user: chess.Color, goal: EndgameGoal) -> EndgameSpec:
    return EndgameSpec("t", "teste", fen, user, goal)


def test_endgame_run_win_goal():
    run = EndgameRun(_spec("8/4P3/8/8/8/2k5/8/4K3 w - - 0 1", chess.WHITE, EndgameGoal("vença")))
    b = run.spec.board
    a = run.assess(b, 600)
    assert a.status == "andamento" and a.progress == pytest.approx(5 / 6) and "+6,00" in a.message
    b.push_uci("e7e8q")
    run.user_moved(chess.Move.from_uci("e7e8q"))
    a = run.assess(b, 900)
    assert a.status == "sucesso" and "Promoveu" in a.message
    assert run.assess(b, -500) is a  # veredito fica
    # mate
    mate = EndgameRun(_spec("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1", chess.WHITE, EndgameGoal("vença")))
    mb = mate.spec.board
    mb.push_uci("a1a8")
    assert mate.assess(mb).status == "sucesso"
    # a vitória escapou
    lost = EndgameRun(_spec("8/8/8/4k3/8/8/8/3QK3 w - - 0 1", chess.WHITE, EndgameGoal("vença")))
    lb = lost.spec.board
    assert lost.assess(lb, 99_900).progress == pytest.approx(1 - 10 / 11)  # mate em 10: a referência
    assert lost.assess(lb, 99_950).progress == pytest.approx(1 - 5 / 11)
    f = lost.assess(lb, 50)
    assert f.status == "falha" and "escapou" in f.message
    # afogamento = falha para quem precisava vencer
    stale = EndgameRun(_spec("k7/8/1QK5/8/8/8/8/8 b - - 0 1", chess.BLACK, EndgameGoal("vença")))
    assert stale.spec.board.is_stalemate()
    s = EndgameRun(_spec("k7/8/1QK5/8/8/8/8/8 b - - 0 1", chess.WHITE, EndgameGoal("vença"))).assess(
        stale.spec.board
    )
    assert s.status == "falha" and "afogamento" in s.message


def test_endgame_run_draw_goal():
    goal = EndgameGoal("empate", hold_moves=3)
    run = EndgameRun(_spec("4k3/8/8/8/4P3/4K3/8/8 b - - 0 1", chess.BLACK, goal))
    b = run.spec.board
    for i, (mine, theirs) in enumerate((("e8e7", "e3d4"), ("e7d6", "e4e5"))):
        b.push_uci(mine)
        run.user_moved(chess.Move.from_uci(mine))
        a = run.assess(b, -50)
        assert a.status == "andamento" and a.progress == pytest.approx((i + 1) / 3)
        b.push_uci(theirs)
        assert run.assess(b).status == "andamento"
    b.push_uci("d6e6")
    run.user_moved(chess.Move.from_uci("d6e6"))
    a = run.assess(b, 0)
    assert a.status == "sucesso" and "Segurou 3 lances" in a.message
    bad = EndgameRun(_spec("4k3/8/8/8/4P3/4K3/8/8 b - - 0 1", chess.BLACK, goal))
    bb = bad.spec.board
    bb.push_uci("e8d7")
    bad.user_moved(chess.Move.from_uci("e8d7"))
    assert bad.assess(bb, -400).status == "falha"
    # empate de regra conta como sucesso para quem defende
    dead = EndgameRun(_spec("8/8/4k3/8/8/2K5/8/8 w - - 0 1", chess.WHITE, goal))
    a = dead.assess(dead.spec.board)
    assert a.status == "sucesso" and "material insuficiente" in a.message
    # levar mate é falha
    mated = EndgameRun(_spec("R5k1/5ppp/8/8/8/8/5PPP/6K1 b - - 0 1", chess.BLACK, goal))
    assert mated.assess(mated.spec.board).status == "falha"
    assert format_value(99_960) == "mate em 4" and format_value(-99_980) == "leva mate em 2"
    assert format_value(-312) == "-3,12"
