"""Candidatos: tipos de lance, probabilidades V/E/D, pontuação esperada e opções por estilo."""

from __future__ import annotations

import random
from collections import Counter

import chess
import pytest

from argus.chess.candidates import Option, build_candidates, expected_score, style_options
from argus.chess.coach import MoveQuality
from argus.chess.move_tags import Tag, move_tags
from argus.chess.strength import LEVELS, PlayStyle, choose_move, pick_probabilities, weigh_candidates
from argus.domain.types import EngineAnalysis, EngineLine


def _an(
    board: chess.Board,
    lines: list[tuple[str, int | None, int | None, tuple[int, int, int] | None]],
) -> EngineAnalysis:
    """``lines``: (uci, cp Brancas, mate Brancas, wdl Brancas em ‰)."""
    els = []
    for i, (uci, cp, mate, wdl) in enumerate(lines):
        b = board.copy()
        pv = [b.san(chess.Move.from_uci(uci))]
        els.append(EngineLine(i + 1, (uci,), tuple(pv), cp, mate, 14, wdl))
    return EngineAnalysis("p", board.fen(), tuple(els), 14, 1, 1, 1.0, lines[0][0], True)


def _tags(fen: str, san: str) -> tuple[Tag, ...]:
    b = chess.Board(fen)
    return move_tags(b, b.parse_san(san))


def test_move_tags_basic_types():
    start = chess.STARTING_FEN
    assert _tags(start, "Nf3") == (Tag.DEVELOPMENT, Tag.QUIET)
    assert _tags(start, "e4") == (Tag.PAWN_PUSH, Tag.QUIET)
    # Mate do pastor
    assert _tags("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4", "Qxf7#") == (
        Tag.MATE,
        Tag.CAPTURE,
    )
    roque = _tags("r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4", "O-O")
    assert Tag.CASTLE in roque and Tag.QUIET not in roque
    # Troca de cavalos (mesmo valor)
    assert Tag.TRADE in _tags("4k3/8/8/3n4/8/4N3/8/4K3 w - - 0 1", "Nxd5")
    # Promoção com xeque
    promo = _tags("8/P7/8/8/8/8/8/k6K w - - 0 1", "a8=Q+")
    assert Tag.PROMOTION in promo and Tag.CHECK in promo


def test_sacrifice_hangs_and_passed_pawn():
    # Bxf7+: bispo (3) troca por peão (1) numa casa defendida pelo rei
    fen = "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 2 3"
    b = chess.Board(fen)
    tags = move_tags(b, b.parse_san("Bxf7+"))
    assert Tag.SACRIFICE in tags and Tag.CHECK in tags
    # Dama em casa atacada por peão: entrega material
    hang = _tags("4k3/8/8/4p3/8/8/8/3QK3 w - - 0 1", "Qd4")
    assert Tag.SACRIFICE in hang
    # Peão passado: nenhum peão adversário à frente nas colunas vizinhas
    assert Tag.PASSED_PAWN in _tags("4k3/8/8/8/8/P7/8/4K3 w - - 0 1", "a4")
    assert Tag.PAWN_PUSH in _tags("4k3/1p6/8/8/8/P7/8/4K3 w - - 0 1", "a4")


def test_expected_score_curve():
    assert expected_score(0) == 0.5
    assert 0.58 < expected_score(100) < 0.60  # curva do Lichess: +1,00 ≈ 59%
    assert expected_score(-100) == pytest.approx(1 - expected_score(100))
    assert expected_score(100_000 - 30) == 1.0 and expected_score(-(100_000 - 30)) == 0.0


def test_build_candidates_black_perspective_wdl_and_quality():
    b = chess.Board()
    b.push_san("e4")
    an = _an(
        b,
        [
            ("c7c5", 30, None, (100, 800, 100)),  # +0,30 para as Brancas
            ("e7e5", 35, None, (120, 800, 80)),
            ("g7g5", 260, None, (500, 450, 50)),
        ],
    )
    cands = build_candidates(b, an)
    assert [c.san for c in cands] == ["c5", "e5", "g5"]
    c5, e5, g5 = cands
    assert c5.value_cp == -30 and c5.quality == MoveQuality.BEST and c5.rank == 1
    assert e5.loss_cp == 5 and e5.quality == MoveQuality.GOOD
    assert g5.loss_cp == 230 and g5.quality == MoveQuality.MISTAKE
    # V/E/D convertido para quem joga (Pretas): vitória das Pretas = derrota das Brancas
    assert c5.wdl == (0.1, 0.8, 0.1) and g5.wdl == (0.05, 0.45, 0.5)
    assert c5.expected > g5.expected
    assert c5.pick_probability is None


def test_style_options_distinct_and_safe_by_wdl():
    b = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 2 3")
    an = _an(
        b,
        [
            ("d2d4", 40, None, (200, 700, 100)),
            ("c2c3", 35, None, (150, 820, 30)),  # mais seguro: menor chance de derrota
            ("c4f7", -30, None, (150, 400, 450)),  # Bxf7+ (sacrifício, agressivo)
            ("e1g1", 30, None, (140, 800, 60)),
        ],
    )
    cands = build_candidates(b, an)
    opts = style_options(cands)
    assert opts[Option.BEST].san == "d4"
    assert opts[Option.SAFE].san == "c3"
    assert opts[Option.AGGRESSIVE].san == "Bxf7+"
    assert Tag.SACRIFICE in opts[Option.AGGRESSIVE].tags
    # Posicional prefere um lance ainda não sugerido (d4 e c3 já estão nas outras opções)
    assert opts[Option.POSITIONAL].san == "O-O"


def test_style_options_without_wdl_has_no_safe_option():
    b = chess.Board()
    cands = build_candidates(b, _an(b, [("e2e4", 30, None, None)]))
    opts = style_options(cands)
    assert Option.SAFE not in opts and opts[Option.BEST].san == "e4"
    assert style_options(()) == {}


def test_pick_probabilities_match_level_and_sampling():
    b = chess.Board()
    an = _an(b, [("e2e4", 40, None, None), ("d2d4", 30, None, None), ("g2g4", -300, None, None)])
    probs = pick_probabilities(weigh_candidates(b, an, LEVELS["convencional"]))
    assert abs(sum(probs.values()) - 1) < 1e-9
    assert "g2g4" not in probs  # perde 3,4 peões: acima do teto do nível
    assert probs["e2e4"] > probs["d2d4"] > 0
    rng = random.Random(9)
    freq = Counter(choose_move(b, an, LEVELS["convencional"], rng).move.uci() for _ in range(4000))  # type: ignore[union-attr]
    assert abs(freq["e2e4"] / 4000 - probs["e2e4"]) < 0.03
    cands = build_candidates(b, an, LEVELS["convencional"])
    assert {c.move_uci: c.pick_probability for c in cands}["g2g4"] == 0.0
    sup = build_candidates(b, an, LEVELS["super"])
    assert sup[0].pick_probability == 1.0


def test_aggressive_style_prefers_forcing_moves():
    b = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 2 3")
    an = _an(b, [("d2d4", 40, None, None), ("c2c3", 35, None, None), ("c4f7", 0, None, None)])
    lv = LEVELS["convencional"]
    base = pick_probabilities(weigh_candidates(b, an, lv))
    agg = pick_probabilities(weigh_candidates(b, an, lv, style=PlayStyle.AGGRESSIVE))
    pos = pick_probabilities(weigh_candidates(b, an, lv, style=PlayStyle.POSITIONAL))
    assert agg["c4f7"] > base["c4f7"] > pos["c4f7"]
    # Super inteligente ignora estilo
    sup = pick_probabilities(weigh_candidates(b, an, LEVELS["super"], style=PlayStyle.AGGRESSIVE))
    assert sup == {"d2d4": 1.0}
