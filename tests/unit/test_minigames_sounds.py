"""Adivinhe o lance, Desafio do plano e sons gerados."""

from __future__ import annotations

import io
import wave

import chess

from argus.chess.candidates import build_candidates
from argus.chess.minigames import guess_points, plan_challenge
from argus.domain.types import EngineAnalysis, EngineLine
from argus.ui.sounds import SOUNDS, sound_for, wav_bytes


def _an(board: chess.Board, lines: list[tuple[str, int]]) -> EngineAnalysis:
    els = [
        EngineLine(i + 1, (u,), (board.san(chess.Move.from_uci(u)),), cp, None, 12)
        for i, (u, cp) in enumerate(lines)
    ]
    return EngineAnalysis(board.fen(), board.fen(), tuple(els), 12, 1, 1, 1.0, lines[0][0], True)


def test_guess_points():
    b = chess.Board()
    cands = build_candidates(b, _an(b, [("e2e4", 40), ("d2d4", 35), ("g1f3", 30), ("c2c4", 20)]))
    assert guess_points(cands, "e2e4", "e4").points == 3
    r = guess_points(cands, "g1f3", "Nf3")
    assert r.points == 1 and r.rank == 3 and "o melhor era e4" in r.text
    assert guess_points(cands, "c2c4", "c4").points == 0
    assert guess_points(cands, "a2a3", "a3").rank is None
    assert guess_points((), "e2e4", "e4").points == 0


def test_plan_challenge_finds_the_refutation():
    start = chess.Board()
    plan = ("e2e4", "e7e5", "g1f3", "b8c6")  # minhas: e4, Nf3 · adversário: e5, Nc6
    after_e4 = start.copy()
    after_e4.push_san("e4")
    after_nf3 = after_e4.copy()
    after_nf3.push_san("e5")
    after_nf3.push_san("Nf3")
    # 1º lance do adversário: e5 é o melhor (cp perspectiva Brancas)
    analyses = {
        after_e4.fen(): _an(after_e4, [("e7e5", 30), ("c7c5", 35)]),
        after_nf3.fen(): _an(after_nf3, [("b8c6", 40)]),
    }
    ok = plan_challenge(start.fen(), plan, chess.WHITE, analyses)
    assert ok.survived and ok.checked == ok.total == 2 and "sobreviveu" in ok.text()
    # agora ...d6 é bem melhor para as Pretas do que ...Nc6
    analyses[after_nf3.fen()] = _an(after_nf3, [("d7d6", -100), ("b8c6", 40)])
    bad = plan_challenge(start.fen(), plan, chess.WHITE, analyses)
    assert not bad.survived and bad.refutation_ply == 4 and bad.refutation_san == "d6"
    assert bad.planned_san == "Nc6" and bad.gain_cp == 140
    assert "em vez de Nc6, joga d6 e ganha 1.40" in bad.text()
    partial = plan_challenge(start.fen(), plan, chess.WHITE, {})
    assert partial.survived and partial.checked == 0 and "0/2 verificados" in partial.text()
    assert plan_challenge(start.fen(), ("e2e4",), chess.WHITE, {}).text().startswith("O plano não tem")


def test_generated_sounds_are_valid_wavs():
    for name in SOUNDS:
        data = wav_bytes(name)
        with wave.open(io.BytesIO(data)) as w:
            assert w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getnframes() > 500
    assert sound_for("Qxf7#") == "end" and sound_for("Bb5+") == "check"
    assert sound_for("exd5") == "capture" and sound_for("Nf3") == "move"
