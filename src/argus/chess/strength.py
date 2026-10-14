"""Níveis de força para os jogadores do LABORATÓRIO local (agente e adversário).

Um nível não muda o motor: a mesma análise MultiPV do Stockfish é feita e o lance é
**sorteado entre as melhores linhas**, com probabilidade que cai com a perda em centipeões
(``exp(-perda / temperatura)``) e um teto de perda por nível. "Super inteligente" é sempre a
linha 1. O aprendizado (``LearningBook``) só reordena lances que já estão entre os candidatos
aceitáveis do nível — ele nunca faz o agente escolher um lance que o nível descartaria.

Escopo: o laboratório do próprio ARGUS. Não há atraso artificial, imitação de tempo de
reflexão nem qualquer ajuste voltado a sistemas de detecção de plataformas — ver
``docs/security_and_fair_play.md``.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Protocol

import chess

from argus.chess.coach import MATE_CP
from argus.domain.types import EngineAnalysis, EngineLine


@dataclass(frozen=True)
class StrengthLevel:
    key: str
    label: str
    description: str
    multipv: int  # quantas linhas o motor precisa devolver para este nível escolher
    temperature_cp: float  # 0 = sempre a melhor linha
    max_loss_cp: int  # nunca escolhe lance que perca mais do que isso (vs. a melhor linha)
    learning_bonus_cp: float  # quanto um histórico 100% vitorioso "desconta" da perda


LEVELS: dict[str, StrengthLevel] = {
    "iniciante": StrengthLevel(
        "iniciante",
        "Iniciante",
        "Escolhe entre até 8 linhas, aceita lances bem piores — erra com frequência.",
        8,
        170.0,
        700,
        60.0,
    ),
    "convencional": StrengthLevel(
        "convencional",
        "Convencional",
        "Escolhe entre até 6 linhas; imprecisões comuns, erros graves raros.",
        6,
        70.0,
        300,
        40.0,
    ),
    "forte": StrengthLevel(
        "forte",
        "Forte",
        "Quase sempre um dos melhores lances; perde no máximo ~0,8 peão por lance.",
        4,
        20.0,
        80,
        20.0,
    ),
    "super": StrengthLevel(
        "super",
        "Super inteligente",
        "Sempre o melhor lance do Stockfish (força máxima no tempo configurado).",
        1,
        0.0,
        0,
        0.0,
    ),
}
DEFAULT_LEVEL = "super"


def level(key: str | None) -> StrengthLevel:
    return LEVELS.get(key or DEFAULT_LEVEL, LEVELS[DEFAULT_LEVEL])


def line_value(line: EngineLine, color: chess.Color) -> int | None:
    """Valor da linha em centipeões do ponto de vista de ``color`` (mate -> ±MATE_CP ajustado)."""
    if line.mate is not None:
        v = (MATE_CP - 10 * abs(line.mate)) * (1 if line.mate > 0 else -1)
    elif line.score_cp is not None:
        v = line.score_cp
    else:
        return None
    return v if color == chess.WHITE else -v


class MoveBook(Protocol):
    def move_stats(self, board: chess.Board) -> dict[str, tuple[int, int, int]]:
        """``uci -> (vitórias, empates, derrotas)`` de quem jogou o lance nesta posição."""
        ...


@dataclass(frozen=True)
class Candidate:
    move_uci: str
    loss_cp: int
    learned_bonus_cp: float
    weight: float


@dataclass(frozen=True)
class MoveChoice:
    move: chess.Move
    loss_cp: int
    candidates: tuple[Candidate, ...]
    learned: bool  # o histórico influenciou os pesos

    def describe(self, board: chess.Board) -> str:
        san = board.san(self.move)
        extra = " · histórico de partidas considerado" if self.learned else ""
        if self.loss_cp <= 0:
            return f"{san} (melhor linha{extra})"
        return f"{san} (−{self.loss_cp / 100:.2f} vs. a melhor linha{extra})"


def learned_bonus(stats: tuple[int, int, int] | None, max_bonus_cp: float) -> float:
    """Bônus em cp a partir de V/E/D: positivo para lances que venceram, negativo se perderam."""
    if not stats or max_bonus_cp <= 0:
        return 0.0
    w, d, lo = stats
    n = w + d + lo
    if n == 0:
        return 0.0
    score = (w + 0.5 * d) / n  # 0..1
    confidence = n / (n + 2.0)  # 1 partida pesa 1/3; 10 partidas pesam 5/6
    return max_bonus_cp * (2.0 * score - 1.0) * confidence


def choose_move(
    board: chess.Board,
    analysis: EngineAnalysis,
    strength: StrengthLevel,
    rng: random.Random,
    book: MoveBook | None = None,
) -> MoveChoice | None:
    """Escolhe o lance do nível a partir das linhas MultiPV (None se não houver linha legal)."""
    color = board.turn
    scored: list[tuple[str, int]] = []
    for line in analysis.lines:
        if not line.moves_uci:
            continue
        uci = line.moves_uci[0]
        if chess.Move.from_uci(uci) not in board.legal_moves or any(u == uci for u, _ in scored):
            continue
        v = line_value(line, color)
        if v is not None:
            scored.append((uci, v))
    if not scored:
        return None
    best = max(v for _, v in scored)
    pool = [(u, best - v) for u, v in scored if best - v <= strength.max_loss_cp]
    stats = book.move_stats(board) if book is not None and strength.learning_bonus_cp > 0 else {}
    cands: list[Candidate] = []
    for uci, loss in pool:
        bonus = learned_bonus(stats.get(uci), strength.learning_bonus_cp)
        eff = max(0.0, loss - bonus)
        if strength.temperature_cp <= 0:
            w = 1.0 if loss == 0 else 0.0
        else:
            w = math.exp(-eff / strength.temperature_cp)
        cands.append(Candidate(uci, loss, bonus, w))
    total = sum(c.weight for c in cands)
    if total <= 0:
        pick = min(cands, key=lambda c: c.loss_cp)
    else:
        r = rng.random() * total
        acc = 0.0
        pick = cands[-1]
        for c in cands:
            acc += c.weight
            if r < acc:
                pick = c
                break
    return MoveChoice(
        chess.Move.from_uci(pick.move_uci),
        pick.loss_cp,
        tuple(cands),
        any(c.learned_bonus_cp != 0 for c in cands),
    )


class MovePolicy:
    """Política de lance de um jogador do laboratório (nível + sorteio + livro aprendido)."""

    def __init__(
        self, strength: StrengthLevel, book: MoveBook | None = None, seed: int | None = None
    ) -> None:
        self.strength = strength
        self.book = book
        self.rng = random.Random(seed)
        self.last_choice: MoveChoice | None = None

    def choose(self, board: chess.Board, analysis: EngineAnalysis) -> MoveChoice | None:
        choice = choose_move(board, analysis, self.strength, self.rng, self.book)
        self.last_choice = choice
        return choice
