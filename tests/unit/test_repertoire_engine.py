"""Repertório com motores reais: geração a partir de abertura (Stockfish) e buracos com a Maia."""

from __future__ import annotations

import chess
import pytest

from argus.chess.human_model import BookModel, MaiaModel
from argus.chess.repertoire import Repertoire
from tests.unit.repertoire_fakes import board_after, ucis

pytestmark = pytest.mark.stockfish


@pytest.fixture(scope="module")
def engine():
    from argus.chess.stockfish_client import StockfishClient

    eng = StockfishClient()
    try:
        yield eng
    finally:
        eng.close()


@pytest.fixture(scope="module")
def book():
    from argus.chess.openings import default_book

    b = default_book()
    if b is None:
        pytest.skip("livro de aberturas indisponível")
    return b


def test_generate_from_opening_with_stockfish(engine, book):
    rep = Repertoire("Italiana", chess.WHITE)
    model = BookModel(book)
    res = rep.generate_from_opening(
        "C50", engine, model, depth_my_moves=2, min_prob=0.2, time_s=0.05, book=book
    )
    assert res.opening.eco == "C50" and not res.line.conflicts and not res.stopped
    end = chess.Board()
    for uci in res.opening.moves_uci:
        assert rep.prepared_move(end) in (None, uci)  # a linha nomeada entrou como está
        end.push_uci(uci)
    assert res.my_moves >= 2 and res.engine_calls >= res.my_moves and res.expanded >= 1
    # a resposta mais popular no livro depois da abertura tem um lance seu preparado pelo motor
    dist = model.reply_distribution(end)
    top = max(dist, key=lambda u: dist[u])
    assert top in rep.known_replies(end)
    after = end.copy()
    after.push_uci(top)
    mine = rep.prepared_move(after)
    assert mine is not None and chess.Move.from_uci(mine) in after.legal_moves
    # todo lance preparado é legal e toda linha cabe no limite de 2 lances seus após a abertura
    for key, node in rep.nodes.items():
        if node.my_move:
            assert chess.Move.from_uci(node.my_move) in chess.Board(node.fen).legal_moves, key
    assert max(len(ln.moves_uci) for ln in rep.lines()) <= len(res.opening.moves_uci) + 4


def test_holes_with_maia_and_engine_suggestions(engine, book):
    from argus.chess.maia import available_ratings

    if 1500 not in available_ratings():
        pytest.skip("Maia 1500 (lc0 + pesos) não instalada")
    rep = Repertoire("e4", chess.WHITE)
    rep.add_line(chess.STARTING_FEN, ucis("e4 e5 Nf3 Nc6 Bb5"))
    maia = MaiaModel(1500)
    try:
        holes = rep.holes(maia, min_prob=0.1, engine=engine, time_s=0.05, suggest_top=2, book=book)
        p_e5 = maia.reply_distribution(board_after("e4")).get("e7e5", 0.0)
    finally:
        maia.close()
    assert holes and all(h.prob >= 0.1 for h in holes)
    reach = [h.reach for h in holes]
    assert reach == sorted(reach, reverse=True)
    # as respostas a 1.e4 fora do repertório somam no máximo o que sobra além de 1...e5
    first = [h for h in holes if h.path_uci == ("e2e4",)]
    assert first and sum(h.reach for h in first) <= 1 - p_e5 + 1e-6
    for h in holes[:2]:
        assert (
            h.suggestion is not None
            and chess.Move.from_uci(h.suggestion.uci) in chess.Board(h.fen).legal_moves
        )
    assert all(h.suggestion is None for h in holes[2:])
