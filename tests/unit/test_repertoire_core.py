"""Repertório: árvore por posição (transposições), PGN com variações, buracos e geração."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import chess
import pytest

from argus.chess.openings import Opening
from argus.chess.repertoire import (
    Repertoire,
    find_opening,
    format_line,
    key_of,
    opening_choices,
    suggest_move,
)
from tests.unit.repertoire_fakes import FakeEngine, FakeHuman, FirstLegalHuman, board_after, ucis

START = chess.STARTING_FEN


class FakeBook:
    """``known_moves`` roteirizado: EPD -> {uci: nº de linhas do livro}."""

    def __init__(self, table: dict[str, dict[str, int]] | None = None) -> None:
        self.table = table or {}

    def known_moves(self, board: chess.Board) -> list[SimpleNamespace]:
        return [SimpleNamespace(move_uci=u, lines=n) for u, n in self.table.get(board.epd(), {}).items()]


def test_add_line_prepared_moves_conflict_and_replace():
    rep = Repertoire("Aberto", chess.WHITE)
    res = rep.add_line(START, ucis("e4 e5 Nf3 Nc6 Bb5"))
    assert (res.added_moves, res.new_positions, res.conflicts, res.error) == (5, 6, [], None)
    assert rep.prepared_move(chess.Board()) == "e2e4"
    assert rep.prepared_move(board_after("e4 e5")) == "g1f3"
    assert rep.prepared_move(board_after("e4")) is None  # vez do adversário
    assert rep.known_replies(board_after("e4")) == ["e7e5"]
    res = rep.add_line(START, ucis("e4 c5 Nf3 d6 d4"))
    assert res.added_moves == 4 and rep.known_replies(board_after("e4")) == ["e7e5", "c7c5"]
    # outro lance seu numa posição que já tem um: a linha para ali e o conflito é informado
    res = rep.add_line(START, ucis("e4 c5 Nc3 Nc6"))
    assert len(res.conflicts) == 1 and res.added_moves == 0
    c = res.conflicts[0]
    assert (c.existing_uci, c.new_uci) == ("g1f3", "b1c3") and c.fen == board_after("e4 c5").fen()
    assert rep.prepared_move(board_after("e4 c5")) == "g1f3"
    # replace=True troca o lance e descarta o que só se alcançava pelo antigo
    res = rep.add_line(START, ucis("e4 c5 Nc3 Nc6"), replace=True)
    assert res.added_moves == 2 and rep.prepared_move(board_after("e4 c5")) == "b1c3"
    assert rep.node(board_after("e4 c5 Nf3")) is None and rep.node(board_after("e4 c5 Nf3 d6")) is None
    assert [ln.san() for ln in rep.lines()] == ["1.e4 e5 2.Nf3 Nc6 3.Bb5", "1.e4 c5 2.Nc3 Nc6"]
    # um cartão por posição sua com lance preparado
    assert sorted(u for _, u in rep.cards()) == ["b1c3", "e2e4", "f1b5", "g1f3"]
    assert "ilegal" in (rep.add_line(START, ["e2e5"]).error or "")
    assert "FEN" in (rep.add_line("isto não é FEN", []).error or "")


def test_transposition_shares_position_and_card():
    rep = Repertoire("Nimzo", chess.WHITE)
    rep.add_line(START, ucis("d4 Nf6 c4 e6 Nc3 Bb4"))
    res = rep.add_line(START, ucis("d4 e6 c4 Nf6"))
    assert res.added_moves == 3 and res.new_positions == 2  # a posição final já existia
    a, b = board_after("d4 Nf6 c4 e6"), board_after("d4 e6 c4 Nf6")
    assert key_of(a) == key_of(b)
    assert rep.prepared_move(b) == "b1c3"  # preparado pela outra ordem de lances
    assert len(rep.cards()) == 4  # d4, c4 (×2 posições), Nc3 — a transposição tem um cartão só
    assert len(rep.parents()[key_of(a)]) == 2 and rep.depths()[key_of(a)] == 4
    sans = [ln.san() for ln in rep.lines()]
    assert sans == ["1.d4 Nf6 2.c4 e6 3.Nc3 Bb4", "1.d4 e6 2.c4 Nf6 (transpõe)"]
    # na transposição vale o mesmo lance: outro é conflito
    assert rep.add_line(START, ucis("d4 e6 c4 Nf6 Nf3")).conflicts[0].existing_uci == "b1c3"
    # remover 1...Nf6 apaga só o que dependia dele; a continuação alcançável por 1...e6 fica
    removed = rep.remove_line(START, ucis("d4 Nf6"))
    assert removed == 2
    assert rep.node(board_after("d4 Nf6")) is None and rep.prepared_move(b) == "b1c3"
    assert rep.known_replies(board_after("d4 e6 c4 Nf6 Nc3")) == ["f8b4"]
    assert rep.remove_line(START, ucis("d4 d5")) == 0  # aresta inexistente


def test_any_start_position_black_and_roots_order():
    fen = board_after("e4 e5 Nf3").fen()
    rep = Repertoire("Pretas", chess.BLACK)
    res = rep.add_line(fen, ucis("Nc6 Bb5 a6", fen))
    assert res.added_moves == 3 and rep.prepared_move(chess.Board(fen)) == "b8c6"
    assert rep.prepared_move(board_after("e4 e5 Nf3 Nc6 Bb5")) == "a7a6"
    assert rep.lines()[0].san() == "2…Nc6 3.Bb5 a6"
    rep.add_line(START, ucis("d4 d5"))
    assert rep.roots[0] == key_of(chess.Board())  # a posição inicial vem primeiro na árvore
    assert format_line(START, ucis("e4 e5 Nf3")) == "1.e4 e5 2.Nf3"
    # remover a raiz (sem lances) apaga a linha inteira daquela posição
    assert rep.remove_line(fen, []) == 4 and len(rep.roots) == 1


PGN = """[Event "Siciliana"]
[Result "*"]

1. e4 c5 (1... e5 2. Nf3 Nc6) 2. Nf3 (2. Nc3 Nc6 (2... e6) 3. g3 (3. f4 g6) 3... g6) 2... d6
3. d4 cxd4 4. Nxd4 Nf6 5. Nc3 a6 *

[Event "Contra 1.d4"]
[Result "*"]

1. d4 Nf6 2. c4 e6 *
"""


def test_import_pgn_with_nested_variations_and_round_trip():
    rep = Repertoire("Siciliana", chess.BLACK)
    res = rep.import_pgn(PGN)
    assert res.games == 2 and not res.errors
    # 1...e5 e 2...e6 são alternativas SUAS: o repertório guarda um lance por posição
    assert sorted(c.new_uci for c in res.conflicts) == ["e7e5", "e7e6"]
    assert rep.known_replies(chess.Board()) == ["e2e4", "d2d4"]
    assert rep.known_replies(board_after("e4 c5")) == ["g1f3", "b1c3"]
    assert rep.known_replies(board_after("e4 c5 Nc3 Nc6")) == ["g2g3", "f2f4"]
    assert rep.prepared_move(board_after("e4 c5 Nc3 Nc6 f4")) == "g7g6"  # variação aninhada
    assert rep.prepared_move(board_after("e4 c5 Nc3 Nc6 g3")) == "g7g6"
    assert rep.prepared_move(board_after("e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3")) == "a7a6"
    assert rep.prepared_move(board_after("d4 Nf6 c4")) == "e7e6"
    assert rep.node(board_after("e4 e5")) is None
    assert len(rep.cards()) == 10
    # exportar e importar de novo dá o mesmo repertório
    again = Repertoire("cópia", chess.BLACK)
    assert again.import_pgn(rep.export_pgn()).conflicts == []
    assert set(again.nodes) == set(rep.nodes)
    for k, node in rep.nodes.items():
        assert again.nodes[k].my_move == node.my_move and set(again.nodes[k].replies) == set(node.replies)
    # replace=True vale contra o que já estava no repertório
    other = Repertoire("aberto", chess.BLACK)
    other.add_line(START, ucis("e4 e5"))
    assert other.import_pgn(PGN).conflicts[0].existing_uci == "e7e5"
    assert other.prepared_move(board_after("e4")) == "e7e5"
    assert other.import_pgn(PGN, replace=True) and other.prepared_move(board_after("e4")) == "c7c5"


def test_import_pgn_from_fen_header_and_garbage():
    fen = board_after("e4 e5 Nf3 Nc6").fen()
    text = f'[Event "x"]\n[SetUp "1"]\n[FEN "{fen}"]\n\n3. Bc4 Bc5 4. c3 *\n'
    rep = Repertoire("Italiana", chess.WHITE)
    res = rep.import_pgn(text)
    assert res.games == 1 and rep.roots == [key_of(chess.Board(fen))]
    assert rep.prepared_move(chess.Board(fen)) == "f1c4"
    assert rep.prepared_move(board_after("e4 e5 Nf3 Nc6 Bc4 Bc5")) == "c2c3"
    junk = Repertoire("lixo", chess.WHITE).import_pgn("1. e4 e5 2. Ke3 Nf6 *")
    assert junk.errors  # lance inválido informado, sem exceção


def test_merge_keeps_both_sides():
    a = Repertoire("a", chess.WHITE)
    a.add_line(START, ucis("e4 e5 Nf3"))
    b = a.copy()
    b.add_line(START, ucis("e4 c5 Nf3"))
    a.add_line(START, ucis("e4 e6 d4"))  # editado "enquanto" b era gerado
    b.add_line(START, ucis("e4 e6 d3"))
    res = a.merge(b)
    assert res.added_moves == 2 and len(res.conflicts) == 1  # d3 × d4: fica o que já estava
    assert a.known_replies(board_after("e4")) == ["e7e5", "e7e6", "c7c5"]
    assert a.prepared_move(board_after("e4 e6")) == "d2d4"
    with pytest.raises(ValueError):
        a.merge(Repertoire("p", chess.BLACK))


def _hole_model() -> FakeHuman:
    m = FakeHuman()
    m.set(board_after("e4"), {"e7e5": 0.45, "c7c5": 0.3, "d7d5": 0.1, "e7e6": 0.08, "c7c6": 0.07})
    m.set(board_after("e4 e5 Nf3"), {"b8c6": 0.6, "g8f6": 0.25, "d7d6": 0.15})
    return m


def test_holes_ranked_by_reach():
    rep = Repertoire("e4", chess.WHITE)
    rep.add_line(START, ucis("e4 e5 Nf3"))
    rep.add_line(START, ucis("e4 d5"))  # resposta conhecida, sem lance seu depois
    holes = rep.holes(_hole_model(), min_prob=0.1)
    got = [(h.reply_san, round(h.reach, 4)) for h in holes]
    assert got == [("c5", 0.3), ("Nc6", 0.27), ("Nf6", 0.1125), ("d5", 0.1), ("d6", 0.0675)]
    c5, nc6, _, d5, _ = holes
    assert not c5.known_reply and not c5.at_line_end and c5.path_uci == ("e2e4",)
    assert d5.known_reply and d5.fen == board_after("e4 d5").fen()
    assert nc6.at_line_end and nc6.path_uci == tuple(ucis("e4 e5 Nf3")) and nc6.prob == 0.6
    assert nc6.depth == 3 and "60% dos humanos" in nc6.label() and "2.Nf3 Nc6" in nc6.label()
    assert [h.reply_san for h in rep.holes(_hole_model(), 0.1, include_line_ends=False)] == ["c5", "d5"]
    assert [h.reply_san for h in rep.holes(_hole_model(), 0.1, max_depth=2)] == ["c5", "d5"]
    assert [h.reply_san for h in rep.holes(_hole_model(), 0.2)] == ["c5", "Nc6", "Nf6"]
    # preparar a resposta fecha o buraco
    rep.add_line(START, ucis("e4 c5 Nf3"))
    assert "c5" not in [h.reply_san for h in rep.holes(_hole_model(), 0.1)]


def test_holes_sum_transpositions_and_suggest():
    rep = Repertoire("d4", chess.WHITE)
    rep.add_line(START, ucis("d4 Nf6 c4"))
    rep.add_line(START, ucis("d4 e6 c4"))
    m = FakeHuman()
    m.set(board_after("d4"), {"g8f6": 0.6, "e7e6": 0.4})
    m.set(board_after("d4 Nf6 c4"), {"e7e6": 0.5, "g7g6": 0.5})
    m.set(board_after("d4 e6 c4"), {"g8f6": 0.7, "f8b4": 0.3})
    holes = rep.holes(m, 0.1)
    assert [(h.reply_san, round(h.reach, 4)) for h in holes] == [("e6", 0.58), ("g6", 0.3), ("Bb4+", 0.12)]
    x = holes[0]  # mesma posição por dois caminhos: um buraco só, com o caminho mais provável
    assert x.fen == board_after("d4 Nf6 c4 e6").fen() and x.path_uci == tuple(ucis("d4 Nf6 c4"))
    eng = FakeEngine()
    with_sugg = rep.holes(m, 0.1, engine=eng, suggest_top=1)
    assert eng.calls == 1 and with_sugg[1].suggestion is None
    s = with_sugg[0].suggestion
    assert s is not None and chess.Move.from_uci(s.uci) in chess.Board(x.fen).legal_moves
    stop = threading.Event()
    stop.set()
    assert rep.holes(m, 0.1, stop=stop) == []


def test_hole_report_says_when_the_search_was_stopped():
    """L7: busca cancelada devolve o que achou até ali COM o aviso de que é parcial."""
    rep = Repertoire("e4", chess.WHITE)
    rep.add_line(START, ucis("e4 e5 Nf3"))
    full = rep.hole_report(_hole_model(), 0.1)
    assert not full.stopped and [h.reply_san for h in full.holes] == [
        h.reply_san for h in rep.holes(_hole_model())
    ]
    stop = threading.Event()
    stop.set()
    cut = rep.hole_report(_hole_model(), 0.1, stop=stop)
    assert cut.stopped and cut.holes == []
    calls = []

    class StopAfterFirst:  # o usuário cancela durante a 1ª consulta ao modelo
        name = "cancela"

        def reply_distribution(self, board: chess.Board) -> dict[str, float]:
            calls.append(board.epd())
            stop.set()
            return _hole_model().reply_distribution(board)

    stop.clear()
    part = rep.hole_report(StopAfterFirst(), 0.1, stop=stop)
    assert part.stopped and len(calls) == 1 and 0 < len(part.holes) < len(full.holes)
    # interrompido só nas sugestões do motor: a lista está completa, mas o aviso continua
    eng = FakeEngine()
    stop.clear()

    class StopAtSuggestion(FakeEngine):
        def analyse(self, board, position_id, profile):  # type: ignore[no-untyped-def]
            stop.set()
            return eng.analyse(board, position_id, profile)

    sugg = rep.hole_report(_hole_model(), 0.1, engine=StopAtSuggestion(), suggest_top=3, stop=stop)
    assert sugg.stopped and len(sugg.holes) == len(full.holes)
    assert [h.suggestion is not None for h in sugg.holes[:3]] == [True, False, False]


def test_holes_root_reached_from_another_root_is_not_counted_twice():
    """L10: uma raiz que a posição inicial também alcança só recebe o alcance dos pais (antes,
    1,0 + o que chegava por eles: 60% para um buraco que vale 0,5 × 0,4 = 20%)."""
    rep = Repertoire("r", chess.WHITE)
    mid = board_after("e4 e5 Nf3 Nc6")  # linha começada no meio (ex.: do Planejador)
    rep.add_line(mid.fen(), ucis("Bb5 a6 Ba4", mid.fen()))
    rep.add_line(START, ucis("e4 e5 Nf3 Nc6 Bb5"))  # depois, a mesma posição desde o início
    rep.add_line(START, ucis("e4 c5 Nf3"))
    assert len(rep.roots) == 2
    m = FakeHuman()
    m.set(board_after("e4"), {"e7e5": 0.5, "c7c5": 0.5})
    m.set(board_after("e4 e5 Nf3 Nc6 Bb5"), {"a7a6": 0.6, "g8f6": 0.4})
    m.set(board_after("e4 c5 Nf3"), {"d7d6": 0.5, "b8c6": 0.5})
    holes = {h.reply_san: h for h in rep.holes(m, 0.1)}
    assert {k: round(h.reach, 4) for k, h in holes.items()} == {"Nc6": 0.25, "d6": 0.25, "Nf6": 0.2}
    assert holes["Nf6"].root_fen == START and holes["Nf6"].path_uci == tuple(ucis("e4 e5 Nf3 Nc6 Bb5"))
    assert sum(h.reach for h in holes.values()) <= 1.0
    # sem a linha desde o início, a raiz do meio volta a valer 100%
    alone = Repertoire("r", chess.WHITE)
    alone.add_line(mid.fen(), ucis("Bb5 a6 Ba4", mid.fen()))
    assert [round(h.reach, 4) for h in alone.holes(m, 0.1)] == [0.4]


def test_graph_walks_reuse_child_keys(monkeypatch):
    """L11: depois que as arestas foram vistas, percorrer o grafo (profundidade, linhas, ordem
    topológica) não refaz tabuleiros nem calcula EPD de novo."""
    import argus.chess.repertoire as repertoire

    rep = Repertoire("e4", chess.WHITE)
    rep.import_pgn("1. e4 e5 (1... c5 2. Nf3 d6 (2... Nc6 3. d4)) 2. Nf3 Nc6 3. Bb5 *")
    loaded = Repertoire("e4", chess.WHITE)  # como vem do banco: sem nada calculado
    loaded.nodes, loaded.roots = rep.copy().nodes, list(rep.roots)
    expected = loaded.depths()
    calls = []
    real = repertoire.key_of
    monkeypatch.setattr(repertoire, "key_of", lambda b: calls.append(1) or real(b))
    for r in (rep, loaded, rep.copy()):
        assert r.depths() == expected
        r.lines()
        r._topo_order()
        r.parents()
    assert calls == []


def test_holes_uniform_when_model_does_not_know():
    rep = Repertoire("e4", chess.WHITE)
    rep.add_line(START, ucis("e4 e5 Nf3"))
    rep.add_line(START, ucis("e4 c5"))
    holes = rep.holes(FakeHuman(), 0.1)  # modelo não conhece nada: respostas preparadas dividem
    assert [(h.reply_san, h.prob, h.known_reply) for h in holes] == [("c5", 0.5, True)]


def test_suggest_move_prefers_close_book_move():
    b = board_after("e4 e5")
    eng = FakeEngine()
    eng.set(b, [("f1c4", 50), ("g1f3", 40), ("d2d4", 30), ("a2a3", -80)])
    assert suggest_move(b, eng).uci == "f1c4"  # sem livro: o melhor do motor
    book = FakeBook({b.epd(): {"g1f3": 10, "d2d4": 3}})
    s = suggest_move(b, eng, book=book)
    assert (s.uci, s.san, s.value_cp, s.from_book) == ("g1f3", "Nf3", 40, True)
    far = FakeBook({b.epd(): {"a2a3": 99}})
    assert suggest_move(b, eng, book=far).uci == "f1c4"
    blk = board_after("f3 e5 g4")
    assert suggest_move(blk, FakeEngine()).value_cp == 40  # valor para quem joga (Pretas)
    assert suggest_move(board_after("f3 e5 g4 Qh4"), FakeEngine()) is None  # mate: nada a sugerir


ITALIAN = Opening("C50", "Italian Game", tuple(ucis("e4 e5 Nf3 Nc6 Bc4")))


def test_generate_from_opening_with_fakes():
    rep = Repertoire("Italiana", chess.WHITE)
    eng = FakeEngine()
    res = rep.generate_from_opening(
        ITALIAN, eng, FirstLegalHuman(), depth_my_moves=2, min_prob=0.15, book=FakeBook()
    )
    assert res.opening is ITALIAN and not res.line.conflicts and not res.stopped
    # 1ª posição: 2 respostas (70% e 20%); na de 70%: 2 respostas; na de 20%: 2 (alcance 14% e 4%)
    assert (res.expanded, res.replies, res.my_moves, res.model_calls) == (3, 6, 6, 3)
    assert res.engine_calls == res.my_moves and res.fallback_replies == 0
    assert len(rep.cards()) == 3 + 6  # e4, Nf3, Bc4 + os lances escolhidos pelo motor
    end = board_after("e4 e5 Nf3 Nc6 Bc4")
    first = sorted(m.uci() for m in end.legal_moves)[:2]
    assert rep.known_replies(end) == first
    for uci in first:
        child = end.copy()
        child.push_uci(uci)
        mine = rep.prepared_move(child)
        assert mine == sorted(m.uci() for m in child.legal_moves)[0]  # o melhor do motor falso
    # nenhuma linha passa de 2 lances seus depois da abertura
    for ln in rep.lines():
        assert len(ln.moves_uci) <= len(ITALIAN.moves_uci) + 4


def test_generate_limits_stop_conflict_and_fallback():
    rep = Repertoire("Italiana", chess.WHITE)
    res = rep.generate_from_opening(
        ITALIAN, FakeEngine(), FirstLegalHuman(), 3, 0.15, book=FakeBook(), max_positions=1
    )
    assert res.stopped and res.expanded == 1
    stop = threading.Event()
    stop.set()
    rep2 = Repertoire("Italiana", chess.WHITE)
    res = rep2.generate_from_opening(ITALIAN, FakeEngine(), FirstLegalHuman(), book=FakeBook(), stop=stop)
    assert res.stopped and res.expanded == 0 and len(rep2.cards()) == 3  # só a linha nomeada
    # modelo que não conhece nada: supõe a melhor resposta do motor
    rep3 = Repertoire("Italiana", chess.WHITE)
    res = rep3.generate_from_opening(ITALIAN, FakeEngine(), FakeHuman(), 2, book=FakeBook())
    assert res.fallback_replies == 2 and res.replies == 2 and res.my_moves == 2
    # a linha nomeada não cabe no repertório: nada é gerado
    rep4 = Repertoire("Italiana", chess.WHITE)
    rep4.add_line(START, ucis("e4 e5 Nf3 Nc6 Nc3"))
    res = rep4.generate_from_opening(ITALIAN, FakeEngine(), FirstLegalHuman(), book=FakeBook())
    assert res.line.conflicts and res.my_moves == 0 and res.expanded == 0


def test_find_opening_in_real_book():
    from argus.chess.openings import default_book

    book = default_book()
    if book is None:
        pytest.skip("livro de aberturas indisponível")
    op = find_opening(book, "c50")
    assert op is not None and op.eco == "C50"
    assert all(o.ply >= op.ply for o in book.lines if o.eco == "C50")
    it = find_opening(book, "italian game")
    assert it is not None and it.name == "Italian Game" and it.moves_uci == tuple(ucis("e4 e5 Nf3 Nc6 Bc4"))
    assert find_opening(book, it.label()) == it
    naj = find_opening(book, "Najdorf")
    assert naj is not None and "Najdorf" in naj.name and naj.eco.startswith("B9")
    assert find_opening(book, "zzz não existe") is None and find_opening(book, "  ") is None
    choices = opening_choices(book)
    assert len(choices) == len(set(choices)) and it.label() in choices
    with pytest.raises(ValueError):
        Repertoire("x", chess.WHITE).generate_from_opening("zzz", FakeEngine(), FakeHuman(), book=book)
