"""Leitura da partida: tendência, projeção da linha do motor, foco (roques opostos, avalanche,
aproximação), "segue o padrão?", padrões, estatísticas por cor, frases e tempo de ``read_game``."""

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
RUY = "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O h3 Na5 Bc2 c5 d4 Qc7"
# Kasparov × Topalov, Wijk aan Zee 1999 (até 24…cxd4: meio-jogo com 48 meios-lances)
KASPAROV_TOPALOV = (
    "e4 d6 d4 Nf6 Nc3 g6 Be3 Bg7 Qd2 c6 f3 b5 Nge2 Nbd7 Bh6 Bxh6 Qxh6 Bb7 a3 e5 O-O-O Qe7 Kb1 a6 "
    "Nc1 O-O-O Nb3 exd4 Rxd4 c5 Rd1 Nb6 g3 Kb8 Na5 Ba8 Bh3 d5 Qf4+ Ka7 Rhe1 d4 Nd5 Nbxd5 exd5 Qd6 "
    "Rxd4 cxd4"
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


def test_motifs_fianchetto_exchange_sac_back_and_forth():
    kid = read_game(chess.Board("r1bq1rk1/ppp1npbp/3p1np1/3Pp3/2P1P3/2N2N2/PP2BPPP/R1BQ1RK1 w - - 1 9"))
    fian = [m for m in kid.motifs if m.key == "fianchetto"]
    assert [m.text for m in fian] == ["Fianchetto do bispo do rei das Pretas (…Bg7)"]
    sac = chess.Board("4k3/8/4p3/3n4/8/8/8/3RK3 w - - 0 1")
    sac.push_san("Rxd5")
    sac.push_san("exd5")
    r = read_game(sac)
    ex = [m for m in r.motifs if m.key == "exchange_sac"]
    assert ex and ex[0].color == chess.WHITE
    assert ex[0].text == "Sacrifício de qualidade das Brancas: 1.Rxd5 (recapturado com 1…exd5)"
    dropped = read_game(sac, eval_history=_history(sac, {0: 0, 2: -400}))
    assert [m.text for m in dropped.motifs if m.key == "exchange_sac"] == [
        "Entrega de qualidade das Brancas: 1.Rxd5 (a avaliação caiu)"
    ]
    back = read_game(_game("e4 e5 Nf3 Nc6 Ng1 Nf6"))
    bf = [m for m in back.motifs if m.key == "back_and_forth"]
    assert bf and bf[0].text == "Ida e volta das Brancas: Cavalo g1→f3→g1 (2.Nf3, 3.Ng1)"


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
        t0 = time.perf_counter()
        r = read_game(b, analysis, history, chess.WHITE, book)
        cold.append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        read_game(b, analysis, history, chess.WHITE, book)
        warm.append((time.perf_counter() - t0) * 1000)
    print(f"read_game (48 meios-lances): frio {min(cold):.1f} ms, quente {min(warm):.1f} ms")
    assert min(cold) < 20 and min(warm) < 20
    assert r.projection is not None and len(r.projection.moves) == 10 and r.trend is not None
