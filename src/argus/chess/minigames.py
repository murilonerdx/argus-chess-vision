"""Minijogos de treino: "Adivinhe o lance" e "Desafio do plano"."""

from __future__ import annotations

from dataclasses import dataclass

import chess

from argus.chess.candidates import MoveCandidate
from argus.chess.strength import line_value
from argus.domain.types import EngineAnalysis


@dataclass(frozen=True)
class GuessResult:
    points: int
    rank: int | None  # posição do seu lance entre os candidatos (1 = melhor)
    text: str


def guess_points(cands: tuple[MoveCandidate, ...], move_uci: str, san: str) -> GuessResult:
    """3 pontos se for o melhor lance, 1 se estiver entre os 3 primeiros, 0 caso contrário."""
    if not cands:
        return GuessResult(0, None, "Sem análise pronta para pontuar — espere o motor antes de jogar.")
    for c in cands:
        if c.move_uci == move_uci:
            if c.rank == 1:
                return GuessResult(3, 1, f"{san} era o melhor lance! +3")
            if c.rank <= 3:
                return GuessResult(
                    1, c.rank, f"{san} era o {c.rank}º melhor (o melhor era {cands[0].san}). +1"
                )
            return GuessResult(0, c.rank, f"{san} foi o {c.rank}º da lista; o melhor era {cands[0].san}.")
    return GuessResult(
        0, None, f"{san} não estava entre os {len(cands)} melhores; o melhor era {cands[0].san}."
    )


@dataclass(frozen=True)
class ChallengeResult:
    survived: bool
    checked: int  # lances do adversário verificados
    total: int  # lances do adversário no plano
    refutation_ply: int | None = None  # 1 = primeiro lance do plano
    refutation_san: str | None = None
    planned_san: str | None = None
    gain_cp: int | None = None  # quanto o adversário ganha desviando

    def text(self) -> str:
        if self.total == 0:
            return "O plano não tem lances do adversário para desafiar."
        if self.survived:
            extra = (
                ""
                if self.checked == self.total
                else f" ({self.checked}/{self.total} verificados; analise o resto)"
            )
            return f"Seu plano sobreviveu às respostas do bot!{extra}"
        return (
            f"O bot quebra o plano no lance {self.refutation_ply}: em vez de {self.planned_san}, joga "
            f"{self.refutation_san} e ganha {(self.gain_cp or 0) / 100:.2f} peão em relação ao previsto."
        )


def plan_challenge(
    start_fen: str,
    moves_uci: tuple[str, ...],
    my_color: chess.Color,
    analyses: dict[str, EngineAnalysis],
    tolerance_cp: int = 50,
) -> ChallengeResult:
    """O "bot" (melhor lance do motor) tenta sair do plano a cada lance do adversário.

    ``analyses``: FEN → análise (como o cache do Planejador). Um desvio que ganhe mais de
    ``tolerance_cp`` para o adversário quebra o plano; vale o desvio mais forte.
    """
    board = chess.Board(start_fen)
    total = checked = 0
    worst: tuple[int, str, str, int] | None = None
    for i, uci in enumerate(moves_uci, start=1):
        mv = chess.Move.from_uci(uci)
        if mv not in board.legal_moves:
            break
        if board.turn != my_color:
            total += 1
            a = analyses.get(board.fen())
            if a is not None and a.complete and a.lines:
                opp = board.turn
                best_line = a.lines[0]
                best_val = line_value(best_line, opp)
                planned_val = None
                for ln in a.lines:
                    if ln.moves_uci and ln.moves_uci[0] == uci:
                        planned_val = line_value(ln, opp)
                        break
                if planned_val is None:
                    after = board.copy(stack=False)
                    after.push(mv)
                    a2 = analyses.get(after.fen())
                    if a2 is not None and a2.lines:
                        v = line_value(a2.lines[0], opp)
                        planned_val = v
                if best_val is not None and planned_val is not None:
                    checked += 1
                    gain = best_val - planned_val
                    if gain > tolerance_cp and best_line.moves_uci and (worst is None or gain > worst[3]):
                        best_san = board.san(chess.Move.from_uci(best_line.moves_uci[0]))
                        worst = (i, best_san, board.san(mv), gain)
        board.push(mv)
    if worst is None:
        return ChallengeResult(True, checked, total)
    return ChallengeResult(False, checked, total, worst[0], worst[1], worst[2], worst[3])
