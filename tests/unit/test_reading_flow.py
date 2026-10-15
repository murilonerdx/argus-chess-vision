"""Leitura da partida: tendência, projeção da linha do motor, foco (roques opostos, avalanche,
aproximação), "segue o padrão?", padrões, estatísticas por cor, frases e tempo de ``read_game``.

Inclui as regressões da revisão adversarial: estrutura que só vale desde que surgiu, qualidade
cedida só vira "sacrifício" com saldo material e avaliação, tom de quem errou, trocas do ponto de
vista de quem lê, roques opostos fora do final, raiz no meio da partida e cache do replay."""

from __future__ import annotations

import time

import chess

from argus.chess import game_reading
from argus.chess.game_reading import Adherence, Maneuver, Section, Tone, read_game
from argus.chess.move_tags import Tag
from argus.chess.openings import default_book
from argus.domain.types import EngineAnalysis, EngineLine

CARLSBAD = (
    "d4 d5 c4 e6 Nc3 Nf6 cxd5 exd5 Bg5 c6 e3 Be7 Bd3 Nbd7 Qc2 O-O Nge2 Re8 O-O Nf8 Rab1 Ng6 "
    "b4 a6 a4 Bd6 b5 axb5 axb5"
)
DRAGON = "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 g6 Be3 Bg7 f3 O-O Qd2 Nc6 O-O-O Bd7 g4 Rc8 h4 Ne5 h5 Nc4"
YUGOSLAV = (
    "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 g6 Be3 Bg7 f3 O-O Qd2 Nc6 Bc4 Bd7 O-O-O Rc8 Bb3 Ne5 h4 h5 Kb1 Nc4 "
    "Bxc4 Rxc4 g4 b5"
)
RUY = "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O h3 Na5 Bc2 c5 d4 Qc7"
# Kasparov × Topalov, Wijk aan Zee 1999 (até 24…cxd4: meio-jogo com 48 meios-lances)
KASPAROV_TOPALOV = (
    "e4 d6 d4 Nf6 Nc3 g6 Be3 Bg7 Qd2 c6 f3 b5 Nge2 Nbd7 Bh6 Bxh6 Qxh6 Bb7 a3 e5 O-O-O Qe7 Kb1 a6 "
    "Nc1 O-O-O Nb3 exd4 Rxd4 c5 Rd1 Nb6 g3 Kb8 Na5 Ba8 Bh3 d5 Qf4+ Ka7 Rhe1 d4 Nd5 Nbxd5 exd5 Qd6 "
    "Rxd4 cxd4"
)
KASPAROV_TOPALOV_80 = (  # a mesma partida até 40…c3 (80 meios-lances), para medir o replay
    KASPAROV_TOPALOV + " Re7+ Kb6 Qxd4+ Kxa5 b4+ Ka4 Qc3 Qxd5 Ra7 Bb7 Rxb7 Qc4 Qxf6 Kxa3 Qxa6+ Kxb4 c3+ "
    "Kxc3 Qa1+ Kd2 Qb2+ Kd1 Bf1 Rd2 Rd7 Rxd7 Bxc4 bxc4 Qxh8 Rd3 Qa8 c3"
)


def _game(pgn: str, start: str = chess.STARTING_FEN) -> chess.Board:
    b = chess.Board(start)
    for tok in pgn.split():
        if not tok.endswith("."):
            b.push_san(tok)
    return b


def _positions(board: chess.Board) -> list[chess.Board]:
    b = board.root()
    out = [b.copy(stack=False)]
    for mv in board.move_stack:
        b.push(mv)
        out.append(b.copy(stack=False))
    return out


def _history(board: chess.Board, cps: dict[int, int]) -> dict[int, EngineAnalysis]:
    """Análises finais falsas {ply: cp (Brancas)} com o FEN certo de cada ply."""
    pos = _positions(board)
    return {
        ply: EngineAnalysis(
            f"p{ply}", pos[ply].fen(), (EngineLine(1, (), (), cp, None, 18),), 18, 1, 1, 1.0, None, True
        )
        for ply, cp in cps.items()
    }


def _analysis(
    board: chess.Board,
    sans: str,
    cp: int | None = None,
    mate: int | None = None,
    complete: bool = True,
    depth: int = 20,
) -> EngineAnalysis:
    b = board.copy(stack=False)
    ucis = []
    for s in sans.split():
        mv = b.parse_san(s)
        ucis.append(mv.uci())
        b.push(mv)
    line = EngineLine(1, tuple(ucis), tuple(sans.split()), cp, mate, depth)
    return EngineAnalysis("atual", board.fen(), (line,), depth, 1, 1, 1.0, ucis[0], complete)


# ------------------------------------------------------------------ tendência
def test_trend_growing_advantage_and_voice():
    b = _game(RUY)
    n = len(b.move_stack)
    cps = {n - 8: 30, n - 6: 45, n - 4: 70, n - 2: 100, n: 140}
    r = read_game(b, eval_history=_history(b, cps))
    assert r.trend is not None and r.trend.text == "A vantagem das Brancas cresce: +0,3 → +1,4"
    assert r.trend.points[0] == (n - 8, 30) and r.trend.delta == 110
    assert r.item("trend").priority >= 90 and r.bullets()[0] == r.trend.text
    # sua perspectiva (Pretas): os mesmos números, do seu lado
    mine = read_game(b, eval_history=_history(b, cps), my_color=chess.BLACK)
    assert mine.trend.text == "A vantagem do adversário cresce: −0,3 → −1,4"
    assert mine.item("trend").tone == Tone.BAD
    mine_w = read_game(b, eval_history=_history(b, cps), my_color=chess.WHITE)
    assert mine_w.trend.text == "Sua vantagem cresce: +0,3 → +1,4" and mine_w.item("trend").tone == Tone.GOOD


def test_trend_turns_stable_and_needs_valid_points():
    b = _game(RUY)
    n = len(b.move_stack)
    turn = read_game(b, eval_history=_history(b, {n - 6: -80, n - 3: 10, n: 120}))
    assert turn.trend.text == "A partida virou a favor das Brancas: −0,8 → +1,2"
    stable = read_game(b, eval_history=_history(b, {n - 4: 20, n: 30}))
    assert stable.trend.text == "Avaliação estável e equilibrada: +0,2 → +0,3"
    back = read_game(b, eval_history=_history(b, {n - 4: 140, n: 20}))
    assert back.trend.text == "A partida caminha para o equilíbrio: +1,4 → +0,2"
    # um ponto só, ou análises de outra posição (FEN não bate com o ply): sem tendência
    assert read_game(b, eval_history=_history(b, {n: 50})).trend is None
    wrong = _history(b, {n - 4: 20, n: 300})
    wrong[n - 4] = EngineAnalysis("x", chess.STARTING_FEN, wrong[n - 4].lines, 18, 1, 1, 1.0, None, True)
    assert read_game(b, eval_history=wrong).trend is None
    # janela de 8 meios-lances: avaliações antigas não contam
    assert read_game(b, eval_history=_history(b, {n - 12: -300, n - 10: 400})).trend is None


# ------------------------------------------------------------------- projeção
def test_projection_knight_maneuver_trades_and_breaks():
    b = _game("e4 e5")
    r = read_game(b, _analysis(b, "Nf3 Nc6 d4 exd4 Nxd4", cp=30))
    p = r.projection
    assert p is not None and len(p.moves) == 5
    assert Maneuver(chess.WHITE, chess.KNIGHT, (chess.G1, chess.F3, chess.D4)) in p.maneuvers
    assert p.maneuvers[0].text() == "Cavalo g1→f3→d4"
    assert p.trades == ("peões",) and p.captures[chess.WHITE] == (chess.PAWN,)
    assert [m.label for m in p.breaks] == ["3.d4", "3…exd4"]
    assert p.text == "A linha do motor (+0,3) segue na abertura com material igual"
    path = r.item("projection_path")
    assert path is not None
    assert (
        path.text == "Pelo caminho: manobra Cavalo g1→f3→d4 (Brancas); 1 troca (peões); rupturas 3.d4, 3…exd4"
    )
    assert r.item("projection").detail == ("Linha: 2.Nf3 Nc6 3.d4 exd4 4.Nxd4",)


def test_projection_leads_to_rook_endgame_with_extra_pawn():
    b = chess.Board("3qr1k1/5ppp/8/8/8/P7/5PPP/3QR1K1 w - - 0 30")
    r = read_game(b, _analysis(b, "Qxd8 Rxd8 Kf1 Kf8 Ke2 Ke7 Ke3 Ke6 a4", cp=90))
    p = r.projection
    assert p is not None and r.phase == "meio-jogo" and p.end_phase == "final"
    assert p.end_kind == "final de torres" and p.end_material == "peão a mais para as Brancas"
    assert p.text == "A linha do motor (+0,9) leva a um final de torres com peão a mais para as Brancas"
    assert p.trades == ("damas",)
    texts = {m.text() for m in p.maneuvers}
    assert {"Rei g1→f1→e2→e3", "Rei g8→f8→e7→e6"} <= texts
    # em primeira pessoa (Pretas): a mesma linha vista do seu lado
    mine = read_game(b, _analysis(b, "Qxd8 Rxd8 Kf1 Kf8 Ke2 Ke7 Ke3 Ke6 a4", cp=90), my_color=chess.BLACK)
    assert (
        mine.projection.text
        == "A linha do motor (−0,9) leva a um final de torres com peão a mais para o adversário"
    )
    assert mine.item("projection").tone == Tone.BAD


def test_projection_mate_stale_and_shallow_lines():
    b = chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
    mate = read_game(b, _analysis(b, "Ra8#", mate=1))
    assert mate.projection.text == "A linha do motor termina em xeque-mate para as Brancas"
    b2 = _game("e4 e5")
    other = _analysis(_game("d4 d5"), "c4 e6")  # análise de outra posição
    assert read_game(b2, other).projection is None
    assert read_game(b2, _analysis(b2, "Nf3 Nc6", cp=20, complete=False, depth=6)).projection is None
    assert read_game(b2, _analysis(b2, "Nf3 Nc6", cp=20, complete=False, depth=14)).projection is not None
    # linha com lance ilegal: projeta só o trecho legal
    bad = _analysis(b2, "Nf3 Nc6", cp=20)
    bad = EngineAnalysis(
        "a", b2.fen(), (EngineLine(1, ("g1f3", "e8e6", "b8c6"), (), 20, None, 20),), 20, 1, 1, 1, "g1f3", True
    )
    assert len(read_game(b2, bad).projection.moves) == 1


def test_projection_structure_change():
    b = _game("d4 d5 c4 e6 Nc3 Nf6 Bg5 Be7")
    r = read_game(b, _analysis(b, "cxd5 exd5 e3 c6", cp=25))
    assert "carlsbad" in {s.key for s in r.projection.structures_after}
    item = r.item("structure_after")
    assert item is not None and "Carlsbad" in item.text


def test_projection_trades_from_the_readers_point_of_view():
    # Nimzo 4.a3 Bxc3+ bxc3: as Pretas entregam o bispo pelo cavalo
    b = _game("d4 Nf6 c4 e6 Nc3 Bb4 a3")
    line = "Bxc3+ bxc3 O-O e3"
    neutral = read_game(b, _analysis(b, line, cp=20))
    assert neutral.projection.trades == ("Brancas trocam cavalo por bispo",)
    white = read_game(b, _analysis(b, line, cp=20), my_color=chess.WHITE)
    assert white.projection.trades == ("você troca cavalo por bispo",)
    black = read_game(b, _analysis(b, line, cp=20), my_color=chess.BLACK)
    assert black.projection.trades == ("você troca bispo por cavalo",)
    assert black.item("projection_path").text.startswith(
        "Pelo caminho: 1 troca (você troca bispo por cavalo)"
    )


def test_projection_first_move_recapture_is_not_a_break():
    b = _game("e4 d5 f3 dxe4")
    r = read_game(b, _analysis(b, "fxe4 e5 Nf3", cp=0))
    assert r.projection.breaks == ()
    assert r.item("projection_path") is None or "rupturas" not in r.item("projection_path").text
    # uma captura de peão que não é recaptura continua sendo ruptura no 1º lance
    b2 = _game("e4 d5")
    r2 = read_game(b2, _analysis(b2, "exd5 Qxd5 Nc3", cp=30))
    assert [m.label for m in r2.projection.breaks] == ["2.exd5"]


# ------------------------------------------------------------------------ foco
def test_opposite_castling_and_pawn_storm():
    r = read_game(_game(DRAGON))
    assert r.opposite_castling
    storm = r.focus[chess.WHITE]
    assert set(storm.storm) >= {"10.g4", "11.h4", "12.h5"} and storm.storm_target == chess.G8
    assert r.focus[chess.BLACK].storm == ()
    item = r.item("storm:white")
    assert item is not None and item.text.startswith("Avalanche de peões das Brancas contra o rei em g8")
    assert r.item("opposite_castling").text.startswith("Roques opostos (reis em c1 e g8)")
    assert any(m.key == "avalanche" for m in r.motifs)
    # mesmo lado: nada de roques opostos nem avalanche
    same = read_game(_game(RUY))
    assert (
        not same.opposite_castling
        and same.focus[chess.WHITE].storm == ()
        and same.item("storm:white") is None
    )


def test_no_opposite_castling_or_storm_in_endgames():
    for fen in ("1k6/ppp5/8/8/8/8/5PPP/6K1 w - - 0 40", "2k5/ppp2r2/8/8/8/8/5PPP/3R2K1 w - - 0 40"):
        r = read_game(chess.Board(fen))
        assert r.phase == "final" and not r.opposite_castling
        assert r.item("opposite_castling") is None
        assert not any(it.text.startswith("Roques opostos") for it in r.items)
    # peões avançando contra o rei num final de torres: não é "avalanche"
    b = _game("h4 a5 g4 a4 h5 a3", "2k5/ppp2r2/8/8/8/8/5PPP/3R2K1 w - - 0 40")
    r = read_game(b)
    assert r.phase == "final" and r.focus[chess.WHITE].storm == () and r.item("storm:white") is None


def test_wing_focus_and_approach_to_the_king():
    r = read_game(_game(CARLSBAD), my_color=chess.WHITE)
    f = r.focus[chess.WHITE]
    assert f.dominant == "dama" and f.wings["dama"] >= 5
    assert r.item("wing:white").text.startswith("Você (Brancas): ")
    assert "na ala da dama" in r.item("wing:white").text
    fried = read_game(_game("e4 e5 Nf3 Nc6 Bc4 Nf6 Ng5 d5 exd5 Nxd5 Nxf7 Kxf7 Qf3+ Ke6 Nc3"))
    assert {"4.Ng5", "5.exd5", "6.Nxf7"} <= set(fried.focus[chess.WHITE].approach)
    assert fried.item("approach:white") is not None
    assert read_game(_game(RUY)).focus[chess.WHITE].approach == ()


def test_king_safety_exposed():
    b = _game("e4 e5 Nf3 Nc6 Bc4 Nf6 Ng5 d5 exd5 Nxd5 Nxf7 Kxf7 Qf3+ Ke6 Nc3")
    r = read_game(b, my_color=chess.BLACK)
    ks = r.king_safety[chess.BLACK]
    assert ks.king == chess.E6 and ks.level == "exposto" and ks.attackers >= 2
    item = r.item("king:black")
    assert item is not None and item.text.startswith("Rei das Pretas (você) exposto em e6")
    assert item.priority >= 88 and item.tone == Tone.BAD
    assert r.king_safety[chess.WHITE].level in ("seguro", "atenção")


# ------------------------------------------------------------- segue o padrão?
def test_carlsbad_minority_attack_is_being_followed():
    b = _game(CARLSBAD)
    r = read_game(b, _analysis(b, "Ne4 Bxe4 dxe4", cp=40), my_color=chess.WHITE)
    by_color = {a.color: a for a in r.adherence if a.structure == "carlsbad:white"}
    white, black = by_color[chess.WHITE], by_color[chess.BLACK]
    assert white.status == Adherence.FOLLOWING and white.evidence == ("12.b4", "14.b5")
    assert black.status == Adherence.NOT_STARTED and black.predicted == ("15…Ne4",)
    item = r.item("structure:carlsbad")
    assert item.text == (
        "Estrutura: Carlsbad (ataque de minoria das Brancas) — você: seguindo (12.b4, 14.b5) · "
        "adversário: ainda não iniciado"
    )
    assert any("o motor prevê 15…Ne4" in d for d in item.detail)
    assert any(d.startswith("Plano típico das Brancas (você): Ataque de minoria") for d in item.detail)
    minority = [m for m in r.motifs if m.key == "minority"]
    assert minority and minority[0].color == chess.WHITE and minority[0].evidence == ("12.b4", "14.b5")


def test_kid_deviation_when_playing_on_the_wrong_wing():
    pgn = "d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 Nf3 O-O Be2 e5 d5 a5 h3 Na6 g4 Nc5 Rg1 Bd7 h4 Qe8 g5 Nh5"
    r = read_game(_game(pgn))
    adh = {a.color: a for a in r.adherence if a.structure == "kid_center:white"}
    assert adh[chess.WHITE].status == Adherence.DEVIATING
    assert set(adh[chess.WHITE].evidence) >= {"9.g4", "11.h4", "12.g5"}
    assert adh[chess.BLACK].status == Adherence.FOLLOWING and adh[chess.BLACK].evidence == ("12…Nh5",)
    assert "Brancas: desviando" in r.item("structure:kid_center").text


def test_minority_attack_not_confused_with_storm():
    # …b5–b4 contra o rei branco em c1 é avalanche, não ataque de minoria
    r = read_game(
        _game("e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6 Be3 e5 Nb3 Be6 f3 Be7 Qd2 O-O O-O-O Nbd7 g4 b5 g5 b4")
    )
    assert not [m for m in r.motifs if m.key == "minority"]
    assert "open_sicilian" in r.structure_keys


def test_plan_moves_only_count_after_the_structure_appeared():
    # Stonewall holandês: 2.c4 foi jogado muito antes da estrutura (4…d5) e não "segue" nada
    r = read_game(_game("d4 f5 c4 Nf6 g3 e6 Bg2 d5 Nf3 c6 O-O Bd6 b3 Qe7 Bb2 O-O"), my_color=chess.WHITE)
    adh = {a.color: a for a in r.adherence if a.structure == "stonewall:black"}
    assert adh[chess.WHITE].status == Adherence.NOT_STARTED and adh[chess.WHITE].evidence == ()
    assert adh[chess.WHITE].since_ply == 8 and r.structure_since == {"stonewall:black": 8}
    item = r.item("structure:stonewall")
    assert "seguindo" not in item.text and "(2.c4)" not in item.text
    assert "Surgiu com 4…d5; só os lances desde então contam para o plano" in item.detail
    assert "Você (Brancas): plano típico ainda não iniciado (chave: Ne5)" in item.detail
    # QGA e Eslava: nem Siciliana, nem "seguindo (1.d4)"
    for pgn in (
        "d4 d5 c4 dxc4 Nf3 Nf6 e3 e6 Bxc4 a6 O-O",
        "d4 d5 c4 c6 Nf3 Nf6 Nc3 dxc4 a4 Bf5 e3 e6 Bxc4 Bb4 O-O O-O Qe2 Nbd7",
    ):
        qga = read_game(_game(pgn), my_color=chess.BLACK)
        assert "open_sicilian" not in qga.structure_keys
        assert not any("1.d4" in it.text for it in qga.items if it.section == Section.ESTRUTURA)
    # Benoni Tcheca: c5 ocupado; o plano e a chave não citam c4–c5
    benoni = read_game(_game("d4 Nf6 c4 c5 d5 e5 Nc3 d6 e4 Be7"))
    detail = benoni.item("structure:kid_center").detail
    assert "Brancas: plano típico ainda não iniciado (chave: b4)" in detail
    assert not any("c4–c5" in d for d in detail)


# --------------------------------------------------------- padrões e estatísticas
def test_move_stats_per_color():
    r = read_game(_game("e4 e5 Nf3 Nc6 Bb5 a6 Bxc6 dxc6 O-O"))
    w, b = r.stats[chess.WHITE], r.stats[chess.BLACK]
    assert w.moves == 5 and w.by_piece == {chess.PAWN: 1, chess.KNIGHT: 1, chess.BISHOP: 2}
    assert w.castles == 1 and w.captures == 1 and w.castle == "O-O" and w.castle_number == 5
    assert b.moves == 4 and b.by_piece == {chess.PAWN: 3, chess.KNIGHT: 1} and b.captures == 1
    assert r.item("stats:white").text == (
        "Brancas: 5 lances — peão 1, cavalo 1, bispo 2; 1 captura, 0 xeques, roque pequeno no lance 5"
    )
    assert r.item("stats:white").section == Section.LANCES


def test_mid_game_root_does_not_invent_castling_and_labels_counts():
    # Monitor ligado no lance 10 (os dois já tinham rocado) — também é o caso da reancoragem
    root = "r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N2N2/PP2BPPP/R1BQ1RK1 w - - 0 10"
    r = read_game(_game("Bf4 dxc4 Bxc4 b6", root), my_color=chess.WHITE)
    assert r.tracked_from == 10
    assert r.item("stats:white").text == (
        "Você (Brancas): 2 lances desde o início do acompanhamento (lance 10) — bispo 2; 1 captura, "
        "0 xeques, rei já estava em g1 no início do acompanhamento"
    )
    assert not any("sem roque" in it.text for it in r.items)
    assert (
        "Surgiu com 10…dxc4; só os lances desde então contam para o plano" in r.item("structure:iqp").detail
    )
    # raiz sem direito de roque e rei fora de c/g: não dá para saber, nada é dito sobre roque
    loose = read_game(_game("Rhd1 Rd8", "r3k2r/pp3ppp/2n1pn2/8/8/2N2N2/PP2KPPP/R6R w - - 0 20"))
    assert loose.item("stats:white").text == (
        "Brancas: 1 lance desde o início do acompanhamento (lance 20) — torre 1; 0 capturas, 0 xeques"
    )
    # raiz com direito de roque: ninguém rocou antes dela, então dá para afirmar
    rights = "r1bqk2r/pp2bppp/2n1pn2/3p4/2PP4/2N2N2/PP3PPP/R1BQKB1R w KQkq - 0 10"
    assert read_game(_game("Be2 Qc7", rights)).item("stats:white").text.endswith("ainda sem roque")
    assert read_game(_game("Ke2 Qc7", rights)).item("stats:white").text.endswith("rei já se moveu sem roque")
    # partida desde a posição inicial: sem rótulo de acompanhamento
    assert read_game(_game(RUY)).tracked_from is None


def test_reanchored_tracker_board_reads_since_the_reanchor():
    from argus.chess.game_tracker import GameTracker

    # os dois já rocaram; o Monitor se perde e reancora pela colocação da tela (sem pilha de lances)
    game = _game("d4 d5 c4 e6 Nc3 Nf6 Nf3 Be7 Bg5 O-O e3 Nbd7 Bd3 c6 O-O dxc4")
    tracker = GameTracker()
    tracker.reset(game, verified=True)
    screen = game.copy()
    screen.push_san("Bxc4")
    assert tracker.reanchor(screen.board_fen()) is not None
    b = tracker.board
    assert b is not None and not b.move_stack and not b.castling_rights
    b.push_san("b5")
    b.push_san("Bd3")
    r = read_game(b, my_color=chess.BLACK)
    assert r.tracked_from == 9
    mine = r.item("stats:black").text
    assert mine.startswith("Você (Pretas): 1 lance desde o início do acompanhamento (lance 9)")
    assert mine.endswith("rei já estava em g8 no início do acompanhamento")
    assert not any("sem roque" in it.text for it in r.items)


def test_fork_tag_and_confirmed_sacrifice():
    fork = chess.Board("r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1")
    fork.push_san("Nc7+")
    r = read_game(fork)
    assert r.stats[chess.WHITE].tags[Tag.FORK] == 1 and r.stats[chess.WHITE].tags[Tag.CHECK] == 1
    assert "garfo ×1" in r.item("tags:white").text
    b = chess.Board("r1bq1rk1/pppn1ppp/4p3/3pP3/1b1P4/2NB1N2/PPP2PPP/R2QK2R w KQ - 0 8")
    b.push_san("Bxh7+")
    assert Tag.SACRIFICE not in read_game(b).stats[chess.WHITE].tags  # sem avaliação: não afirma
    ok = read_game(b, eval_history=_history(b, {0: 100, 1: 120}))
    assert ok.stats[chess.WHITE].tags[Tag.SACRIFICE] == 1
    blunder = read_game(b, eval_history=_history(b, {0: 100, 1: -300}))
    assert Tag.SACRIFICE not in blunder.stats[chess.WHITE].tags


def test_motifs_fianchetto_exchange_and_back_and_forth():
    kid = read_game(chess.Board("r1bq1rk1/ppp1npbp/3p1np1/3Pp3/2P1P3/2N2N2/PP2BPPP/R1BQ1RK1 w - - 1 9"))
    fian = [m for m in kid.motifs if m.key == "fianchetto"]
    assert [m.text for m in fian] == ["Fianchetto do bispo do rei das Pretas (…Bg7)"]
    back = read_game(_game("e4 e5 Nf3 Nc6 Ng1 Nf6"))
    bf = [m for m in back.motifs if m.key == "back_and_forth"]
    assert bf and bf[0].text == "Ida e volta das Brancas: Cavalo g1→f3→g1 (2.Nf3, 3.Ng1)"


def _exchange(r) -> list[tuple[str, str, Tone]]:
    """(motivo, frase, tom) dos itens de qualidade cedida."""
    out = []
    for it in r.items:
        parts = it.key.split(":")
        if parts[0] == "motif" and parts[1] in ("exchange", "exchange_sac", "exchange_loss"):
            out.append((parts[1], it.text, it.tone))
    return out


def test_exchange_without_evaluation_is_not_called_a_sacrifice():
    sac = _game("Rxd5 exd5", "4k3/8/4p3/3n4/8/8/8/3RK3 w - - 0 1")
    r = read_game(sac, my_color=chess.WHITE)
    assert _exchange(r) == [
        (
            "exchange",
            "Qualidade cedida por você: 1.Rxd5 (recapturado com 1…exd5) — sem avaliação que confirme sacrifício",
            Tone.INFO,
        )
    ]
    assert not any("Sacrifício" in it.text for it in r.items)
    # com avaliação que se mantém (perspectiva de quem cedeu): agora sim, sacrifício
    ok = read_game(sac, eval_history=_history(sac, {0: 0, 2: -60}), my_color=chess.WHITE)
    assert _exchange(ok) == [
        (
            "exchange_sac",
            "Sacrifício de qualidade das Brancas (você): 1.Rxd5 (recapturado com 1…exd5; a avaliação confirma)",
            Tone.GOOD,
        )
    ]


def test_exchange_loss_has_the_tone_of_who_blundered():
    # evidência da revisão: 20.Rxd5 exd5 com a avaliação 0 → −2,0 → −2,5
    b = _game("Rxd5 exd5", "4k3/ppp2ppp/4p3/3n4/8/8/PPP2PPP/3RK3 w - - 0 20")
    h = _history(b, {0: 0, 1: -200, 2: -250})
    for my, who, tone in (
        (chess.WHITE, " (você)", Tone.BAD),  # você errou: ruim para você
        (chess.BLACK, " (adversário)", Tone.GOOD),  # o adversário errou: bom para você
        (None, "", Tone.WARN),
    ):
        r = read_game(b, eval_history=h, my_color=my)
        text = f"Entrega de qualidade das Brancas{who}: 20.Rxd5 (a avaliação caiu 2,5)"
        assert _exchange(r) == [("exchange_loss", text, tone)]


def test_exchange_needs_material_balance_and_initiative():
    # Rxd5 Rxd5 Rxd5: quem capturou primeiro ganhou um cavalo — não há qualidade cedida
    won = _game("Rxd5 Rxd5 Rxd5", "3r2k1/5ppp/8/3n4/8/8/3R1PPP/3R2K1 w - - 0 1")
    assert _exchange(read_game(won, my_color=chess.WHITE)) == []
    assert _exchange(read_game(won, eval_history=_history(won, {0: 300, 3: 320}), my_color=chess.WHITE)) == []
    # antes da última recaptura a sequência ainda está aberta: nada é dito
    assert _exchange(read_game(_game("Rxd5 Rxd5", "3r2k1/5ppp/8/3n4/8/8/3R1PPP/3R2K1 w - - 0 1"))) == []
    # …Bxe1 Rxe1 Rxe1+ Qxe1: a torre branca só recapturou; quem ganhou a qualidade foram as Pretas
    lost = _game("Bxe1 Rxe1 Rxe1+ Qxe1", "4r1k1/5ppp/8/b7/8/8/5QPP/R3R1K1 b - - 0 1")
    assert _exchange(read_game(lost, my_color=chess.WHITE)) == []


def test_back_and_forth_ignores_captures_and_long_range_pieces_aim_at_the_king():
    r = read_game(_game(YUGOSLAV))
    # 11.Bb3 e 14.Bxc4: a volta foi uma captura, não perda de tempo
    assert not [m for m in r.motifs if m.key == "back_and_forth"]
    # Bc4/Bb3/Bxc4 miram o roque em g8: contam na ala do rei, junto da avalanche h4/g4
    white = r.focus[chess.WHITE]
    assert white.dominant == "rei" and white.wings == {"dama": 0, "centro": 1, "rei": 5}
    assert r.item("wing:white").text == "Brancas: 5 dos últimos 6 lances na ala do rei"
    assert r.item("storm:white") is not None
    bb3 = next(m for m in game_reading._replay(_game(YUGOSLAV), None).moves if m.label == "11.Bb3")
    assert bb3.aim == "rei" and bb3.wing == "rei"
    # as Pretas seguem na ala da dama (Rc8, Nc4, Rxc4, b5)
    assert r.focus[chess.BLACK].dominant == "dama"


# ------------------------------------------------------------------- frases
def test_bullets_are_ranked_short_and_use_your_voice():
    b = _game(CARLSBAD)
    n = len(b.move_stack)
    r = read_game(
        b,
        _analysis(b, "Ne4 Bxe4 dxe4", cp=40),
        _history(b, {n - 6: 10, n - 2: 30, n: 60}),
        chess.WHITE,
        default_book(),
    )
    bullets = r.bullets()
    assert 1 <= len(bullets) <= 8
    ranked = sorted(r.items, key=lambda it: -it.priority)
    assert bullets[0] == ranked[0].text
    assert any(t.startswith("Você (Brancas)") for t in (it.text for it in r.items))
    assert not any(it.text.startswith("Brancas:") for it in r.items)
    neutral = read_game(b)
    assert not any("Você" in it.text or "você" in it.text for it in neutral.items)
    # todas as seções existem para a interface, mesmo vazias
    assert set(neutral.by_section()) == set(Section)


def test_replay_cache_reuses_prefix_and_matches_a_cold_replay():
    book = default_book()
    b = _game(KASPAROV_TOPALOV)
    game_reading._REPLAY_CACHE.clear()
    first = game_reading._replay(b, book)
    assert game_reading._replay(b, book) is first  # mesma pilha (parcial do motor): nada refeito
    longer = b.copy()
    longer.push_san("Re7+")
    ext = game_reading._replay(longer, book)  # lance novo: só ele é processado
    assert len(ext.moves) == 49 and all(x is y for x, y in zip(ext.moves, first.moves, strict=False))
    back = b.copy()
    back.pop()
    cut = game_reading._replay(back, book)  # voltou um lance: recorte do guardado
    assert cut.moves == first.moves[:47] and cut.keys == first.keys[:48] and cut.end_epd == back.epd()
    # voltou um lance e jogou outro: refaz só o fim; a partida longa continua no cache (mesma raiz)
    other = back.copy()
    other.push(next(m for m in other.legal_moves if m != b.move_stack[-1]))
    div = game_reading._replay(other, book)
    assert game_reading._replay(longer, book) is ext
    game_reading._REPLAY_CACHE.clear()
    cold = game_reading._replay(other, book)
    assert (div.moves, div.keys, div.named, div.in_book, div.pawns, div.end_epd) == (
        cold.moves,
        cold.keys,
        cold.named,
        cold.in_book,
        cold.pawns,
        cold.end_epd,
    )
    # a leitura vinda do cache é igual à leitura fria
    warm_items = read_game(other, my_color=chess.WHITE, book=book).items
    game_reading._REPLAY_CACHE.clear()
    assert read_game(other, my_color=chess.WHITE, book=book).items == warm_items


def test_read_game_speed_long_game_with_replay_cache():
    """80 meios-lances: frio (replay inteiro) × parcial do motor (mesma pilha, replay em cache)."""
    book = default_book()
    b = _game(KASPAROV_TOPALOV_80)
    assert len(b.move_stack) == 80
    history = _history(b, {p: 20 * (p % 5) for p in range(81)})
    analysis = _analysis(b, "Qa7", cp=900)
    read_game(b, analysis, history, chess.WHITE, book)  # aquece os caches de tipos de lance e estruturas
    cold: list[float] = []
    warm: list[float] = []
    for _ in range(5):
        game_reading._REPLAY_CACHE.clear()
        t0 = time.perf_counter()
        read_game(b, analysis, history, chess.WHITE, book)
        cold.append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        read_game(b, analysis, history, chess.WHITE, book)
        warm.append((time.perf_counter() - t0) * 1000)
    print(f"read_game (80 meios-lances): replay frio {min(cold):.1f} ms, com cache {min(warm):.1f} ms")
    assert min(warm) < min(cold) and min(warm) < 20 and min(cold) < 40


def test_read_game_speed_middlegame():
    """< 20 ms por posição (requisito); mede o melhor de 5 a frio (sem cache de tipos de lance)."""
    book = default_book()
    b = _game(KASPAROV_TOPALOV)
    assert len(b.move_stack) == 48
    n = len(b.move_stack)
    history = _history(b, {p: 20 * (p % 5) for p in range(n + 1)})
    analysis = _analysis(b, "Re7+ Kb6 Qxd4+ Kxa5 b4+ Ka4 Qc3 Qxd5 Ra7 Bb7", cp=250)
    cold: list[float] = []
    warm: list[float] = []
    for _ in range(5):
        game_reading._TAG_CACHE.clear()
        game_reading._REPLAY_CACHE.clear()
        t0 = time.perf_counter()
        r = read_game(b, analysis, history, chess.WHITE, book)
        cold.append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        read_game(b, analysis, history, chess.WHITE, book)
        warm.append((time.perf_counter() - t0) * 1000)
    print(f"read_game (48 meios-lances): frio {min(cold):.1f} ms, quente {min(warm):.1f} ms")
    assert min(cold) < 20 and min(warm) < 20
    assert r.projection is not None and len(r.projection.moves) == 10 and r.trend is not None
