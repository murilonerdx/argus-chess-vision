"""Leitura da partida: estruturas de peões (positivos e negativos), peões fracos/passados, casas
fortes, colunas abertas e saída da teoria (FENs e partidas reais)."""

from __future__ import annotations

import chess
import pytest

from argus.chess.game_reading import (
    detect_structures,
    endgame_kind,
    game_phase,
    material_text,
    pawn_report,
    read_game,
    read_opening,
)
from argus.chess.openings import default_book


def _game(pgn: str, start: str = chess.STARTING_FEN) -> chess.Board:
    b = chess.Board(start)
    for tok in pgn.split():
        if not tok.endswith("."):
            b.push_san(tok)
    return b


def _keys(fen: str) -> dict[str, chess.Color | None]:
    return {s.key: s.owner for s in detect_structures(chess.Board(fen))}


def _sq(*names: str) -> tuple[int, ...]:
    return tuple(chess.parse_square(n) for n in names)


# ------------------------------------------------------------------ estruturas
STRUCTURES = [
    # (FEN real, estrutura, dono)
    ("r1bq1rk1/pp2bppp/2n1pn2/8/3P4/2NB1N2/PP3PPP/R1BQ1RK1 w - - 0 9", "iqp", chess.WHITE),  # QGD Tarrasch
    (
        "r1bq1rk1/pp2bppp/2n2n2/3p4/8/2N2NP1/PP2PPBP/R1BQ1RK1 w - - 0 9",
        "iqp",
        chess.BLACK,
    ),  # Tarrasch das Pretas
    ("r2q1rk1/p3bppp/1p2pn2/8/2PP4/5N2/P3BPPP/R2Q1RK1 w - - 0 14", "hanging", chess.WHITE),
    (
        "r1bq1rk1/pp1nbppp/2p2n2/3p2B1/3P4/2NBP3/PPQ2PPP/R3K1NR w KQ - 2 9",
        "carlsbad",
        chess.WHITE,
    ),  # QGD troca
    (
        "r1bqkb1r/pp2pppp/2n2n2/3p4/3P4/2PB4/PP3PPP/RNBQK1NR w KQkq - 3 6",
        "carlsbad",
        chess.BLACK,
    ),  # Caro-Kann troca
    ("r1bq1rk1/pp2ppbp/2np1np1/8/2PNP3/2N1B3/PP2BPPP/R2QK2R w KQ - 1 9", "maroczy", chess.WHITE),
    (
        "rnbqkb1r/1p2pppp/p2p1n2/8/3NP3/2N5/PPP2PPP/R1BQKB1R w KQkq - 0 6",
        "open_sicilian",
        chess.WHITE,
    ),  # Najdorf
    ("rnbqkbnr/pp3ppp/4p3/2ppP3/3P4/2P5/PP3PPP/RNBQKBNR b KQkq - 0 4", "french_chain", chess.WHITE),
    ("r1bq1rk1/ppp1npbp/3p1np1/3Pp3/2P1P3/2N2N2/PP2BPPP/R1BQ1RK1 w - - 1 9", "kid_center", chess.WHITE),
    (
        "rnbq1rk1/pp2b1pp/2p1pn2/3p1p2/2PP4/5NP1/PP2PPBP/RNBQ1RK1 w - - 0 7",
        "stonewall",
        chess.BLACK,
    ),  # Holandesa
    ("rnbqkb1r/ppp2ppp/4pn2/3p4/3P1P2/3BP3/PPP3PP/RNBQK1NR b KQkq - 0 4", "stonewall", chess.WHITE),
    ("r1bqk2r/ppp2ppp/2n2n2/2b5/2B5/5N2/PPP2PPP/RNBQ1RK1 w kq - 0 7", "open_center", None),
    (chess.STARTING_FEN, "symmetric", None),
]

NEGATIVES = [
    # (FEN real, estrutura que NÃO pode aparecer)
    ("r1bq1rk1/pp2bppp/2n1pn2/8/3P4/2NBPN2/PP3PPP/R1BQ1RK1 w - - 0 9", "iqp"),  # peão e3 ao lado do d4
    ("r2q1rk1/p3bppp/1p2pn2/8/2PP4/5N2/PP2BPPP/R2Q1RK1 w - - 0 14", "hanging"),  # peão b2 vizinho
    ("rnbqkb1r/ppp2ppp/4pn2/3p4/2PP4/2N5/PP2PPPP/R1BQKBNR w KQkq - 0 4", "carlsbad"),  # GD antes da troca
    ("rnbqkb1r/1p2pppp/p2p1n2/8/3NP3/2N5/PPP2PPP/R1BQKB1R w KQkq - 0 6", "maroczy"),  # c2, não c4
    ("r1bq1rk1/pp2ppbp/2np1np1/8/2PNP3/2N1B3/PP2BPPP/R2QK2R w KQ - 1 9", "open_sicilian"),  # é Maroczy
    (
        "r1bqk1nr/pp2ppbp/2np2p1/2p5/4P3/2NP2P1/PPP2PBP/R1BQK1NR w KQkq - 0 6",
        "open_sicilian",
    ),  # Siciliana fechada
    ("rnbqkbnr/ppp2ppp/8/3p4/3P4/8/PPP2PPP/RNBQKBNR w KQkq - 0 4", "french_chain"),  # Francesa de troca
    ("r1bq1rk1/ppp2pbp/2np1np1/4p3/2PPP3/2N2N2/PP2BPPP/R1BQ1RK1 w - - 0 8", "kid_center"),  # antes de d5
    ("rnbqkb1r/ppp2ppp/4pn2/3p4/3P4/3BP3/PPP2PPP/RNBQK1NR b KQkq - 0 4", "stonewall"),  # sem f4
    (chess.STARTING_FEN, "open_center"),
    ("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1", "symmetric"),
]


@pytest.mark.parametrize(("fen", "key", "owner"), STRUCTURES)
def test_structure_detected(fen, key, owner):
    found = _keys(fen)
    assert key in found, found
    assert found[key] == owner


@pytest.mark.parametrize(("fen", "key"), NEGATIVES)
def test_structure_not_detected(fen, key):
    assert key not in _keys(fen)


def test_structure_plans_are_mirrored_for_black():
    iqp_w = detect_structures(chess.Board(STRUCTURES[0][0]))[0]
    iqp_b = detect_structures(chess.Board(STRUCTURES[1][0]))[0]
    assert "d4" in iqp_w.rule and "d5" in iqp_b.rule
    # quem bloqueia: Pretas em d5 contra o IQP branco; Brancas em d4 contra o IQP preto
    assert "…Nd5" in iqp_w.plans[1].text and "Nd4" in iqp_b.plans[1].text
    assert "ruptura d5" in iqp_w.plans[0].text and "ruptura …d4" in iqp_b.plans[0].text
    carls = detect_structures(chess.Board(STRUCTURES[3][0]))[0]
    rev = detect_structures(chess.Board(STRUCTURES[4][0]))[0]
    assert carls.name.startswith("Carlsbad (ataque de minoria das Brancas")
    assert "b4–b5" in carls.plans[0].text and "…Ne4" in carls.plans[1].text
    assert rev.name.startswith("Carlsbad invertida") and "…b5–b4" in rev.plans[0].text
    # espelhar troca a cor das casas: Stonewall branco → trocar bispos de casas claras (…Ba6)
    sw_w = next(s for s in detect_structures(chess.Board(STRUCTURES[10][0])) if s.key == "stonewall")
    sw_b = next(s for s in detect_structures(chess.Board(STRUCTURES[9][0])) if s.key == "stonewall")
    assert "casas claras (…Ba6)" in sw_w.plans[1].text and "casas escuras (Ba3)" in sw_b.plans[1].text
    assert "casa forte e4" in sw_w.plans[1].text and "casa forte e5" in sw_b.plans[1].text


def test_kid_and_french_plans():
    kid = detect_structures(chess.Board(STRUCTURES[8][0]))[0]
    assert kid.plans[0].wing == "dama" and "c4–c5" in kid.plans[0].text
    assert kid.plans[1].wing == "rei" and "…f5" in kid.plans[1].text
    fr = detect_structures(chess.Board(STRUCTURES[7][0]))[0]
    assert fr.plans[0].wing == "rei" and "f4–f5" in fr.plans[0].text
    assert "…c5" in fr.plans[1].text and "…f6" in fr.plans[1].text


# --------------------------------------------------------------------- peões
def test_pawn_report_passed_doubled_isolated_backward_islands():
    passed = pawn_report(chess.Board("4k3/8/3P4/8/8/2K5/8/8 w - - 0 1"), chess.WHITE)
    assert passed.passed == _sq("d6") and passed.isolated == _sq("d6")
    blocked = pawn_report(chess.Board("4k3/3p4/8/8/3P4/2K5/8/8 w - - 0 1"), chess.WHITE)
    assert blocked.passed == ()  # peão adversário à frente na mesma coluna
    doubled = pawn_report(chess.Board("4k3/8/8/8/8/2P5/2P2PPP/4K3 w - - 0 1"), chess.WHITE)
    assert doubled.doubled_files == (2,) and doubled.islands == 2
    assert set(doubled.isolated) == set(_sq("c2", "c3"))
    # IQP: d4 isolado, 3 ilhas (a-b, d, f-h)
    iqp = pawn_report(chess.Board(STRUCTURES[0][0]), chess.WHITE)
    assert iqp.isolated == _sq("d4") and iqp.islands == 3 and iqp.passed == ()
    # Najdorf com …e5: d6 atrasado (e5 à frente, d5 atacada por e4, coluna d semiaberta)
    najdorf = chess.Board("rnbqkb1r/1p3ppp/p2p1n2/4p3/4P3/1NN5/PPP2PPP/R1BQKB1R w KQkq - 0 7")
    assert pawn_report(najdorf, chess.BLACK).backward == _sq("d6")
    # com um peão c7 vizinho atrás, d6 pode ser apoiado: não é atrasado
    supported = chess.Board("rnbqkb1r/1pp2ppp/p2p1n2/4p3/4P3/1NN5/PPP2PPP/R1BQKB1R w KQkq - 0 7")
    assert pawn_report(supported, chess.BLACK).backward == ()


def test_reading_items_for_pawns():
    r = read_game(
        chess.Board("rnbqkb1r/1p3ppp/p2p1n2/4p3/4P3/1NN5/PPP2PPP/R1BQKB1R w KQkq - 0 7"), my_color=chess.WHITE
    )
    weak = r.item("weak:black")
    assert weak is not None and weak.text == "Adversário (Pretas): peão atrasado em d6 (2 ilhas de peões)"
    r2 = read_game(chess.Board("4k3/8/3P4/8/8/2K5/8/8 w - - 0 1"))
    passed = r2.item("passed:white")
    assert passed is not None and passed.text == "Brancas: peão passado em d6" and passed.priority >= 80


# ------------------------------------------------------------- casas e colunas
def test_outposts():
    najdorf = read_game(chess.Board("rnbqkb1r/1p3ppp/p2p1n2/4p3/4P3/1NN5/PPP2PPP/R1BQKB1R w KQkq - 0 7"))
    assert [o.square for o in najdorf.outposts[chess.WHITE]] == list(_sq("d5"))
    # com o cavalo instalado em d5
    occupied = read_game(chess.Board("r1bqkb1r/1p3ppp/p1np1n2/3Np3/4P3/1N6/PPP2PPP/R1BQKB1R b KQkq - 1 8"))
    op = occupied.outposts[chess.WHITE][0]
    assert op.square == chess.D5 and op.occupant == chess.KNIGHT
    item = occupied.item("outpost:white")
    assert item is not None and "d5 (ocupada pelo cavalo)" in item.text
    # um peão c7 ainda pode chegar a c6 e atacar d5: não é casa forte
    c7 = read_game(chess.Board("rnbqkb1r/1pp2ppp/p2p1n2/4p3/4P3/1NN5/PPP2PPP/R1BQKB1R w KQkq - 0 7"))
    assert chess.D5 not in [o.square for o in c7.outposts[chess.WHITE]]
    # buracos clássicos do Stonewall: e5 contra o das Pretas, e4 contra o das Brancas
    assert chess.E5 in [o.square for o in read_game(chess.Board(STRUCTURES[9][0])).outposts[chess.WHITE]]
    assert chess.E4 in [o.square for o in read_game(chess.Board(STRUCTURES[10][0])).outposts[chess.BLACK]]


def test_open_and_semi_open_files():
    r = read_game(chess.Board("2r3k1/pp3ppp/4p3/8/3P4/8/PP3PPP/2R2RK1 w - - 0 1"))
    files = {f.file: f for f in r.files}
    c = files[2]
    assert (
        c.kind == "aberta" and c.occupants[chess.WHITE] == ("Rc1",) and c.occupants[chess.BLACK] == ("Rc8",)
    )
    assert files[3].kind == "semiaberta" and files[3].for_color == chess.BLACK  # d: só peão branco
    assert files[4].kind == "semiaberta" and files[4].for_color == chess.WHITE  # e: só peão preto
    item = r.item("files")
    assert item is not None and "c aberta — disputada (Rc1 × Rc8)" in item.text
    r2 = read_game(chess.Board("6k1/pp3ppp/4p3/8/3P4/8/PP3PPP/2R3K1 w - - 0 1"), my_color=chess.WHITE)
    item2 = r2.item("files")
    assert item2 is not None and "c aberta — você (Rc1)" in item2.text


# ----------------------------------------------------------------- abertura
def test_opening_out_of_theory_reports_move_and_book_continuations():
    book = default_book()
    assert book is not None
    b = _game("e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O h3 Kh8")
    o = read_opening(b, book)
    assert o is not None and not o.in_theory
    assert o.opening is not None and o.opening.name == "Ruy Lopez: Closed"
    assert o.exit_number == 9 and o.exit_move == "…Kh8" and o.exit_color == chess.BLACK and o.exit_ply == 18
    assert set(o.theory) == {"…Na5", "…Nb8", "…Bb7"}  # Chigorin, Breyer, Zaitsev
    assert o.text() == (
        "Abertura: Ruy Lopez: Closed (C92) — saiu da teoria no lance 9 com …Kh8; a teoria seguia …Na5/…Nb8/…Bb7"
    )
    # o lance das Brancas que sai do livro
    b2 = _game("d4 d5 c4 e6 Nc3 Nf6 Bg5 Be7 e3 O-O Nf3 h6 Bh4 b6 Qc2")
    o2 = read_opening(b2, book)
    assert o2 is not None and o2.exit_move == "Qc2" and o2.exit_number == 8 and o2.theory == ("cxd5",)
    # ainda na teoria
    b3 = _game("e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O h3 Na5")
    o3 = read_opening(b3, book)
    assert o3 is not None and o3.in_theory and o3.text().endswith("— na teoria")
    assert "Chigorin" in o3.text()


def test_opening_item_in_reading():
    book = default_book()
    b = _game("e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O h3 Kh8")
    r = read_game(b, book=book)
    it = r.item("opening")
    assert it is not None and "saiu da teoria no lance 9 com …Kh8" in it.text
    assert read_game(b).opening is None  # sem livro, sem leitura de abertura


# --------------------------------------------------------- fase e material
def test_phase_material_and_endgame_names():
    assert game_phase(chess.Board()) == "abertura"
    assert game_phase(chess.Board("3r2k1/5ppp/8/8/8/P7/5PPP/3R2K1 w - - 0 30")) == "final"
    assert endgame_kind(chess.Board("3r2k1/5ppp/8/8/8/P7/5PPP/3R2K1 w - - 0 30")) == "final de torres"
    assert (
        endgame_kind(chess.Board("6k1/4bppp/8/8/8/P7/2B2PPP/6K1 w - - 0 30"))
        == "final de bispos de cores opostas"
    )
    assert endgame_kind(chess.Board("6k1/5ppp/8/8/8/8/5PPP/6K1 w - - 0 30")) == "final de peões"
    assert (
        endgame_kind(chess.Board("6k1/5ppp/4n3/8/8/8/2B2PPP/6K1 w - - 0 30"))
        == "final de bispo contra cavalo"
    )
    assert (
        material_text(chess.Board("3r2k1/5ppp/8/8/8/P7/5PPP/3R2K1 w - - 0 30"))
        == "peão a mais para as Brancas"
    )
    assert (
        material_text(chess.Board("3r2k1/5ppp/8/8/8/P7/5PPP/3R2K1 w - - 0 30"), chess.BLACK)
        == "peão a mais para o adversário"
    )
    # qualidade: torre contra bispo
    assert (
        material_text(chess.Board("6k1/5ppp/4b3/8/8/8/5PPP/3R2K1 w - - 0 30"))
        == "qualidade a mais para as Brancas"
    )
    assert material_text(chess.Board()) == "material igual"
