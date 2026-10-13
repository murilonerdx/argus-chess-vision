"""Treinador: orientação por cor do usuário e avaliação de cada lance jogado.

* ``coach_advice``: transforma a análise do Stockfish da posição atual numa instrução do
  ponto de vista do usuário ("SUA VEZ — jogue Cf3" / "vez do adversário, ameaça ...Dh4").
* ``review_move``: classifica um lance comparando a avaliação ANTES (melhor lance disponível)
  com a avaliação DEPOIS do lance jogado, ambas na perspectiva de quem jogou
  (perda em centipeões, como fazem as ferramentas de análise usuais).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

import chess

from argus.domain.types import EngineAnalysis

MATE_CP = 100_000


def line_cp_white(analysis: EngineAnalysis) -> int | None:
    """Avaliação da 1ª linha em centipeões, perspectiva das Brancas (mate -> ±100000 ajustado)."""
    if not analysis.lines:
        return None
    line = analysis.lines[0]
    if line.mate is not None:
        sign = 1 if line.mate > 0 else -1
        return sign * (MATE_CP - 10 * abs(line.mate))
    return line.score_cp


def pov(cp_white: int, color: chess.Color) -> int:
    return cp_white if color == chess.WHITE else -cp_white


def format_eval(cp_white: int | None, color: chess.Color) -> str:
    """Texto da avaliação na perspectiva de ``color`` (positivo = bom para essa cor)."""
    if cp_white is None:
        return "—"
    v = pov(cp_white, color)
    if abs(v) >= MATE_CP - 1000:
        n = (MATE_CP - abs(v)) // 10
        return f"mate em {n}" if v > 0 else f"leva mate em {n}"
    return f"{v / 100:+.2f}"


class MoveQuality(enum.StrEnum):
    BEST = "melhor lance"
    GOOD = "boa"
    INACCURACY = "imprecisão"
    MISTAKE = "erro"
    BLUNDER = "erro grave"
    UNKNOWN = "sem análise"


NAG = {
    MoveQuality.INACCURACY: 6,  # ?!
    MoveQuality.MISTAKE: 2,  # ?
    MoveQuality.BLUNDER: 4,  # ??
}


@dataclass(frozen=True)
class MoveReview:
    ply: int  # 1 = primeiro meio-lance da partida rastreada
    move_uci: str
    san: str
    color: chess.Color  # quem jogou
    quality: MoveQuality
    loss_cp: int | None  # perda em centipeões em relação ao melhor lance
    best_uci: str | None
    best_san: str | None
    eval_after_white: int | None

    def text(self) -> str:
        who = "Brancas" if self.color == chess.WHITE else "Pretas"
        base = f"{who}: {self.san} — {self.quality.value}"
        if (
            self.quality in (MoveQuality.INACCURACY, MoveQuality.MISTAKE, MoveQuality.BLUNDER)
            and self.best_san
        ):
            base += f" (perde {self.loss_cp / 100:.1f}; melhor era {self.best_san})" if self.loss_cp else ""
        return base


def classify_loss(loss_cp: int) -> MoveQuality:
    if loss_cp <= 80:
        return MoveQuality.GOOD
    if loss_cp <= 150:
        return MoveQuality.INACCURACY
    if loss_cp <= 300:
        return MoveQuality.MISTAKE
    return MoveQuality.BLUNDER


def review_move(
    board_before: chess.Board,
    move: chess.Move,
    ply: int,
    before: EngineAnalysis | None,
    after: EngineAnalysis | None,
) -> MoveReview:
    """``before`` = análise da posição antes do lance; ``after`` = da posição resultante."""
    color = board_before.turn
    san = board_before.san(move)
    best_uci = before.best_move_uci if before else None
    best_san = None
    if best_uci:
        bm = chess.Move.from_uci(best_uci)
        if bm in board_before.legal_moves:
            best_san = board_before.san(bm)
    board_after = board_before.copy(stack=False)
    board_after.push(move)
    # Avaliação após o lance (perspectiva das Brancas)
    if board_after.is_checkmate():
        after_white: int | None = MATE_CP if color == chess.WHITE else -MATE_CP
    elif board_after.is_game_over(claim_draw=True):
        after_white = 0
    elif after is not None and after.lines:
        after_white = line_cp_white(after)
    else:
        # Sem análise completa da posição resultante (o adversário respondeu rápido): usa a
        # linha MultiPV da posição anterior que começa com o lance jogado, se houver.
        after_white = None
        for line in before.lines if before is not None else ():
            if line.moves_uci and line.moves_uci[0] == move.uci():
                after_white = (
                    (MATE_CP - 10 * abs(line.mate)) * (1 if line.mate > 0 else -1)
                    if line.mate is not None
                    else line.score_cp
                )
                break
    before_white = line_cp_white(before) if before is not None else None
    if move.uci() == best_uci:
        quality = MoveQuality.BEST
        loss: int | None = 0
    elif before_white is None or after_white is None:
        quality = MoveQuality.UNKNOWN
        loss = None
    else:
        loss = max(0, pov(before_white, color) - pov(after_white, color))
        # Diferenças entre valores de mate não são perdas reais se o mate continua garantido.
        if pov(before_white, color) >= MATE_CP - 1000 and pov(after_white, color) >= MATE_CP - 1000:
            loss = min(loss, 20)
        quality = classify_loss(min(loss, 10_000))
    return MoveReview(ply, move.uci(), san, color, quality, loss, best_uci, best_san, after_white)


@dataclass(frozen=True)
class CoachAdvice:
    my_turn: bool
    headline: str  # texto curto e grande
    detail: str  # plano / ameaça / avaliação
    arrow_uci: str | None  # lance a destacar no tabuleiro
    eval_text: str


def coach_advice(
    board: chess.Board, analysis: EngineAnalysis | None, my_color: chess.Color | None
) -> CoachAdvice:
    """Instrução para o usuário. ``my_color=None`` = modo análise (os dois lados)."""
    if board.is_game_over(claim_draw=True):
        outcome = board.outcome(claim_draw=True)
        if outcome is not None and outcome.winner is not None and my_color is not None:
            msg = "Você venceu!" if outcome.winner == my_color else "Você perdeu."
        else:
            msg = f"Partida encerrada ({board.result(claim_draw=True)})"
        return CoachAdvice(False, msg, "", None, "")
    first = analysis.lines[0] if analysis and analysis.lines else None
    best = analysis.best_move_uci if analysis else None
    cp = line_cp_white(analysis) if analysis else None
    perspective = my_color if my_color is not None else board.turn
    eval_text = format_eval(cp, perspective)
    best_san = first.san[0] if first and first.san else None
    plan = " ".join(first.san[1:6]) if first and len(first.san) > 1 else ""
    if my_color is None or board.turn == my_color:
        side = "SUA VEZ" if my_color is not None else ("Brancas jogam" if board.turn else "Pretas jogam")
        if best_san is None:
            return CoachAdvice(True, f"{side} — analisando…", "", None, eval_text)
        detail = f"Plano: {plan}" if plan else ""
        if best:
            m = chess.Move.from_uci(best)
            detail = f"({chess.square_name(m.from_square)} → {chess.square_name(m.to_square)})  " + detail
        return CoachAdvice(True, f"{side} — jogue {best_san}", detail.strip(), best, eval_text)
    threat = f"Resposta mais forte do adversário: {best_san}" if best_san else "Analisando a posição…"
    if plan:
        threat += f"  (seguido de {plan})"
    return CoachAdvice(False, "Vez do adversário — aguardando o lance", threat, None, eval_text)
