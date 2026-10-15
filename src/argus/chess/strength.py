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

import enum
import itertools
import math
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

import chess

from argus.chess.coach import MATE_CP
from argus.chess.move_tags import AGGRESSIVE_TAGS, POSITIONAL_TAGS, Tag, move_tags
from argus.chess.openings import KnownMove, OpeningBook
from argus.chess.personality import Personality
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
    # Modelo de "erro ocasional" (força contínua): na maioria dos lances joga bem
    # (temperature_cp baixa); com probabilidade error_rate escolhe com error_temperature_cp
    # (pode ser um erro de verdade). 0 = desligado (presets clássicos).
    error_rate: float = 0.0
    error_temperature_cp: float = 0.0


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
    source: str = ""  # mistura de lances: "muito bom" / "aprendido" / "razoável" (``move_mix``)
    note: str = ""  # de onde veio um lance aprendido (ex.: "visto 3× em partidas observadas")

    def describe(self, board: chess.Board) -> str:
        san = board.san(self.move)
        extra = " · histórico de partidas considerado" if self.learned and not self.source else ""
        if self.source:
            extra += f" · lance {self.source}" + (f" ({self.note})" if self.note else "")
        if self.loss_cp < 0:
            return f"{san} (lance fora das linhas calculadas{extra})"
        if self.loss_cp == 0:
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


class PlayStyle(enum.StrEnum):
    BALANCED = "equilibrado"
    AGGRESSIVE = "agressivo"  # favorece xeques, capturas, sacrifícios, ataque ao rei
    POSITIONAL = "posicional"  # favorece lances tranquilos, desenvolvimento, roque, peões


STYLE_LABELS = {
    PlayStyle.BALANCED: "Equilibrado",
    PlayStyle.AGGRESSIVE: "Agressivo",
    PlayStyle.POSITIONAL: "Posicional",
}
STYLE_BONUS_CP = 30.0
MAX_BONUS_CP = 150.0  # teto do desconto de estilo/personalidade por lance


def _style_bonus(tags: set[Tag], style: PlayStyle) -> float:
    if style == PlayStyle.BALANCED:
        return 0.0
    wanted = AGGRESSIVE_TAGS if style == PlayStyle.AGGRESSIVE else POSITIONAL_TAGS
    return STYLE_BONUS_CP if tags & wanted else 0.0


# ----------------------------------------------------------------- força contínua (0–100)
PRESET_VALUES = {"iniciante": 15, "convencional": 45, "forte": 75, "super": 100}


# Fraqueza interna por valor do controle (0–100). A força cresce MUITO rápido quando a taxa de
# erro cai de ~45% para ~30%, e pouco acima disso; por isso o controle dedica mais pontos a essa
# faixa. Pontos ajustados com partidas contra as redes Maia (docs/benchmarks/bots/).
_WEAKNESS_CURVE = (
    (0, 1.6),
    (10, 1.4),
    (20, 1.25),
    (30, 1.12),
    (40, 1.0),
    (50, 0.92),
    (60, 0.84),
    (70, 0.76),
    (80, 0.65),
    (90, 0.45),
    (99, 0.1),
)


def weakness(value: float) -> float:
    v = max(0.0, min(99.0, float(value)))
    for (v0, w0), (v1, w1) in itertools.pairwise(_WEAKNESS_CURVE):
        if v0 <= v <= v1:
            return w0 + (w1 - w0) * (v - v0) / (v1 - v0)
    return _WEAKNESS_CURVE[-1][1]


def strength_from_weakness(w: float, key: str = "", label: str = "") -> StrengthLevel:
    """Modelo de erro ocasional: joga bem na maioria dos lances e, com taxa que cresce com ``w``,
    comete um erro sorteado entre muitas linhas (erros maiores quando ``w`` > 1)."""
    error_rate = min(0.85, 0.45 * w**1.5)
    return StrengthLevel(
        key or f"fraqueza-{w:.2f}",
        label or f"Fraqueza {w:.2f}",
        f"Joga bem na maioria dos lances; erra em ~{error_rate * 100:.0f}% deles (mais em posições difíceis).",
        round(6 + 14 * min(w, 1.4)),
        6.0 + 30.0 * min(w, 1.0),
        int(300 + 900 * w),
        15.0 + 45.0 * min(w, 1.0),
        error_rate,
        250.0 + 250.0 * max(0.0, w - 1.0),
    )


def maia_equivalent(value: float) -> str:
    """Equivalência aproximada medida contra as redes Maia (docs/benchmarks/bots/ladder.md)."""
    v = round(value)
    if v >= 100:
        return "força máxima"
    if v < 25:
        return "abaixo do Maia 1100"
    if v < 40:
        return "≈ Maia 1100"
    if v < 55:
        return "≈ Maia 1500"
    if v < 70:
        return "≈ Maia 1500–1900"
    return "acima do Maia 1900"


def strength_from_value(value: float) -> StrengthLevel:
    """Força contínua: 0 = muito fraco, 100 = Super inteligente (sempre a melhor linha)."""
    v = max(0, min(100, round(value)))
    if v >= 100:
        return replace(LEVELS["super"], key="forca-100", label="Força 100 (Super inteligente)")
    return strength_from_weakness(weakness(v), f"forca-{v}", f"Força {v}")


# --------------------------------------------------------- dificuldade da posição
class Difficulty(enum.StrEnum):
    OBVIOUS = "lance óbvio"  # recaptura ou única jogada boa: quase nunca erra
    NORMAL = "normal"
    COMPLEX = "posição complexa"  # várias jogadas parecidas: erra mais
    TACTICAL = "tática escondida"  # só um lance forte e não é óbvio: erra mais


DIFFICULTY_FACTOR = {
    Difficulty.OBVIOUS: 0.25,
    Difficulty.NORMAL: 1.0,
    Difficulty.COMPLEX: 1.4,
    Difficulty.TACTICAL: 1.3,
}


def position_difficulty(board: chess.Board, scored: list[tuple[str, int]]) -> Difficulty:
    """``scored``: (uci, valor para quem joga) das linhas do motor, a melhor primeiro ou não."""
    if board.legal_moves.count() == 1 or len(scored) < 2:
        return Difficulty.OBVIOUS if board.legal_moves.count() == 1 else Difficulty.NORMAL
    ordered = sorted(scored, key=lambda x: -x[1])
    best_uci, best = ordered[0]
    gap = best - ordered[1][1]
    best_move = chess.Move.from_uci(best_uci)
    last = board.peek() if board.move_stack else None
    recapture = False
    if last is not None and board.is_capture(best_move) and best_move.to_square == last.to_square:
        prev = board.copy()
        prev.pop()
        recapture = prev.is_capture(last)
    if gap >= 150 and (recapture or board.is_check()):
        return Difficulty.OBVIOUS
    if gap >= 150:
        return Difficulty.TACTICAL
    close = sum(1 for _, v in ordered if best - v <= 40)
    if close >= 4:
        return Difficulty.COMPLEX
    return Difficulty.NORMAL


def time_pressure_factor(remaining_s: float | None) -> float:
    """Relógio do laboratório: menos tempo, mais erros (só afeta a escolha, nunca atrasa)."""
    if remaining_s is None:
        return 1.0
    if remaining_s < 15:
        return 1.6
    if remaining_s < 45:
        return 1.25
    return 1.0


class HumanReplies(Protocol):
    def human_replies(self, board: chess.Board) -> list[tuple[str, int, float]]:
        """Seus lances já vistos nesta posição: (uci, vezes, perda média em cp)."""
        ...


def rival_bonus(board_after: chess.Board, rival: HumanReplies | None) -> float:
    """Desconto para levar a partida a posições onde você costuma errar."""
    if rival is None:
        return 0.0
    replies = rival.human_replies(board_after)
    if not replies:
        return 0.0
    _uci, count, avg_loss = max(replies, key=lambda r: r[1])
    return min(80.0, avg_loss) * min(1.0, count / 3.0) * 0.6


def _personality_bonus(
    board: chess.Board,
    uci: str,
    tags: set[Tag],
    value: int,
    wdl: tuple[float, float, float] | None,
    pers: Personality,
    known: dict[str, KnownMove],
    rival: HumanReplies | None,
) -> float:
    bonus = sum(pers.tag_bonus.get(t, 0.0) for t in tags)
    km = known.get(uci)
    if km is not None:
        bonus += pers.book_bonus
        # só o lance que É o gambito (nome da posição resultante), não linhas que passam por ele
        if pers.gambit_bonus and km.named is not None and "Gambit" in km.named.name:
            bonus += pers.gambit_bonus
    if wdl is not None:
        _w, d, lo = wdl
        bonus -= pers.safety_weight * lo
        bonus += pers.chaos_weight * (1.0 - d)
    if pers.trade_when_ahead and value >= 150 and Tag.TRADE in tags:
        bonus += pers.trade_when_ahead
    if pers.rival:
        after = board.copy(stack=False)
        after.push(chess.Move.from_uci(uci))
        bonus += rival_bonus(after, rival)
    return bonus


def weigh_candidates(
    board: chess.Board,
    analysis: EngineAnalysis,
    strength: StrengthLevel,
    book: MoveBook | None = None,
    style: PlayStyle = PlayStyle.BALANCED,
    pers: Personality | None = None,
    openings: OpeningBook | None = None,
    rival: HumanReplies | None = None,
    natural: bool = False,
    remaining_s: float | None = None,
    extra_bonus: Mapping[str, float] | None = None,
) -> list[Candidate]:
    """Candidatos aceitos pelo nível com o peso de sorteio de cada um (vazio se não houver linha).

    ``natural``: a temperatura varia com a dificuldade da posição (erra pouco em lances óbvios,
    mais em posições complexas/táticas) e com o relógio (``remaining_s``).
    ``extra_bonus``: descontos extras por lance (cp), ex.: chances práticas do Armadilheiro — somados aos
    da personalidade, com o mesmo limite e a mesma escala; nunca liberam lance fora do teto.
    """
    color = board.turn
    scored: list[tuple[str, int]] = []
    wdls: dict[str, tuple[float, float, float] | None] = {}
    for line in analysis.lines:
        if not line.moves_uci:
            continue
        uci = line.moves_uci[0]
        if chess.Move.from_uci(uci) not in board.legal_moves or any(u == uci for u, _ in scored):
            continue
        v = line_value(line, color)
        if v is not None:
            scored.append((uci, v))
            if line.wdl is not None:
                w, d, lo = (x / 1000.0 for x in line.wdl)
                wdls[uci] = (w, d, lo) if color == chess.WHITE else (lo, d, w)
            else:
                wdls[uci] = None
    if not scored:
        return []
    best = max(v for _, v in scored)
    known: dict[str, KnownMove] = {}
    if openings is not None and pers is not None:
        known = {k.move_uci: k for k in openings.known_moves(board)}
    pool = [(u, v, best - v) for u, v in scored if best - v <= strength.max_loss_cp]
    stats = book.move_stats(board) if book is not None and strength.learning_bonus_cp > 0 else {}
    temperature = strength.temperature_cp
    err_rate = strength.error_rate
    err_temp = strength.error_temperature_cp
    if natural and temperature > 0:
        factor = DIFFICULTY_FACTOR[position_difficulty(board, scored)] * time_pressure_factor(remaining_s)
        temperature *= factor
        err_temp *= factor
        err_rate = min(0.9, err_rate * factor)
    # quanto o estilo pesa: bots fortes têm estilo, mas ele pesa menos que a avaliação
    style_scale = min(
        1.0, (strength.temperature_cp + strength.error_rate * strength.error_temperature_cp) / 60.0
    )
    effs: list[tuple[str, int, float, float]] = []  # uci, perda, bônus aprendido, perda efetiva
    for uci, value, loss in pool:
        bonus = learned_bonus(stats.get(uci), strength.learning_bonus_cp)
        extra = 0.0
        if temperature > 0 and (style != PlayStyle.BALANCED or pers is not None or extra_bonus):
            tags = set(move_tags(board, chess.Move.from_uci(uci)))
            extra += _style_bonus(tags, style)
            if pers is not None:
                extra += _personality_bonus(board, uci, tags, value, wdls.get(uci), pers, known, rival)
            if extra_bonus:
                extra += extra_bonus.get(uci, 0.0)
            extra = max(-MAX_BONUS_CP, min(MAX_BONUS_CP, extra)) * style_scale  # limite evita exageros
        # sem corte em zero: um bônus maior que a perda continua aumentando a preferência
        effs.append((uci, loss, bonus, loss - bonus - extra))
    if temperature <= 0:
        return [Candidate(u, loss, b, 1.0 if loss == 0 else 0.0) for u, loss, b, _ in effs]
    base = min(e for *_, e in effs)  # estabilidade numérica

    def dist(temp: float) -> list[float]:
        ws = [math.exp(-(e - base) / temp) for *_, e in effs]
        total = sum(ws)
        return [w / total for w in ws]

    weights = dist(temperature)
    if err_rate > 0 and err_temp > 0:
        # mistura: (1 − taxa) × "jogando bem" + taxa × "lance com erro possível"
        weights = [(1 - err_rate) * a + err_rate * b for a, b in zip(weights, dist(err_temp), strict=True)]
    return [Candidate(u, loss, b, w) for (u, loss, b, _), w in zip(effs, weights, strict=True)]


def pick_probabilities(cands: list[Candidate]) -> dict[str, float]:
    """Chance de cada candidato ser sorteado pelo nível."""
    total = sum(c.weight for c in cands)
    if total <= 0:
        return {}
    return {c.move_uci: c.weight / total for c in cands}


def choose_move(
    board: chess.Board,
    analysis: EngineAnalysis,
    strength: StrengthLevel,
    rng: random.Random,
    book: MoveBook | None = None,
    style: PlayStyle = PlayStyle.BALANCED,
    **kw: Any,
) -> MoveChoice | None:
    """Escolhe o lance do nível a partir das linhas MultiPV (None se não houver linha legal)."""
    cands = weigh_candidates(board, analysis, strength, book, style, **kw)
    if not cands:
        return None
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
    """Política de lance de um jogador do laboratório (nível + sorteio + livro aprendido).

    ``personality`` / ``openings`` / ``rival`` / ``natural`` deixam o jogo mais variado e humano;
    ``clock`` (opcional) informa o tempo restante de quem joga (erros sob pressão de tempo).
    """

    def __init__(
        self,
        strength: StrengthLevel,
        book: MoveBook | None = None,
        seed: int | None = None,
        style: PlayStyle = PlayStyle.BALANCED,
        personality: Personality | None = None,
        openings: OpeningBook | None = None,
        rival: HumanReplies | None = None,
        natural: bool = False,
        clock: Callable[[chess.Color], float | None] | None = None,
    ) -> None:
        self.strength = strength
        self.book = book
        self.style = style
        self.personality = personality
        self.openings = openings
        self.rival = rival
        self.natural = natural
        self.clock = clock
        self.rng = random.Random(seed)
        self.last_choice: MoveChoice | None = None
        self.last_difficulty: Difficulty | None = None

    @property
    def label(self) -> str:
        p = f" · {self.personality.label}" if self.personality is not None else ""
        return f"{self.strength.label}{p}"

    def move_bonus(self, board: chess.Board, analysis: EngineAnalysis) -> Mapping[str, float] | None:
        """Descontos extras por lance (cp); subclasses usam (ex.: ``traps.TrapPolicy``)."""
        return None

    def choose(self, board: chess.Board, analysis: EngineAnalysis) -> MoveChoice | None:
        remaining = self.clock(board.turn) if self.clock is not None else None
        choice = choose_move(
            board,
            analysis,
            self.strength,
            self.rng,
            self.book,
            self.style,
            pers=self.personality,
            openings=self.openings,
            rival=self.rival,
            natural=self.natural,
            remaining_s=remaining,
            extra_bonus=self.move_bonus(board, analysis),
        )
        if self.natural:
            scored = [
                (ln.moves_uci[0], v)
                for ln in analysis.lines
                if ln.moves_uci
                and (v := line_value(ln, board.turn)) is not None
                and chess.Move.from_uci(ln.moves_uci[0]) in board.legal_moves
            ]
            self.last_difficulty = position_difficulty(board, scored)
        self.last_choice = choice
        return choice
