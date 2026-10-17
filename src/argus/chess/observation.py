"""Aprendizado por observação: o ARGUS aprende a jogar como VOCÊ e como os adversários que ele viu.

Nada aqui vem de repositórios (livro de aberturas, redes Maia): só das partidas observadas — o
Monitor, o Laboratório e PGNs que você importar. São três peças:

1. **Estudo** (``study_game``): cada lance do jogador observado vira uma *decisão* — as opções que
   o Stockfish via na posição (MultiPV, com valor e tipo de lance) e a que a pessoa escolheu.
2. **Ajuste** (``fit_profile``): estimativa de máxima verossimilhança (MAP, com prior gaussiano nos
   descontos) dos parâmetros do MESMO modelo de escolha dos bots do laboratório
   (``strength.weigh_candidates`` com ``natural=True``): a força 0–100 (quantos e quão grandes
   são os erros) e um desconto em cp por tipo de lance (o "estilo": xeques, trocas, roque…).
   Como o modelo é o mesmo, o perfil ajustado vira direto um bot que joga como a pessoa
   (``MirrorPolicy``); ``probabilities`` reproduz exatamente as contas de ``weigh_candidates``
   (há teste de equivalência).
3. **Repertório observado** (``ObservedBook`` / ``ObservedModel``): o que a pessoa jogou em cada
   posição. O espelho repete as aberturas dela com a frequência observada, e os modelos humanos
   (armadilhas, treino de repertório) podem usar o adversário observado em vez da Maia.

Fair play: perfis e espelhos servem para treinar no Laboratório (jogar contra um bot que imita o
adversário é como estudar as partidas dele). Nada disso aparece no Monitor durante uma partida.
"""

from __future__ import annotations

import heapq
import itertools
import json
import logging
import math
import random
import threading
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from typing import Protocol

import chess
import numpy as np

from argus.chess.analysis import AnalysisProfile
from argus.chess.coach import MATE_CP
from argus.chess.move_tags import Tag, move_tags
from argus.chess.openings import KnownMove
from argus.chess.personality import Personality
from argus.chess.strength import (
    DIFFICULTY_FACTOR,
    MAX_BONUS_CP,
    Difficulty,
    MoveChoice,
    MovePolicy,
    line_value,
    maia_equivalent,
    position_difficulty,
    strength_from_value,
)
from argus.domain.types import EngineAnalysis

log = logging.getLogger(__name__)

# Tipos de lance cujo gosto é aprendido (xeque-mate fica de fora: a avaliação já o favorece).
LEARNED_TAGS: tuple[Tag, ...] = (
    Tag.CHECK,
    Tag.CAPTURE,
    Tag.TRADE,
    Tag.SACRIFICE,
    Tag.HANGS,
    Tag.PROMOTION,
    Tag.CASTLE,
    Tag.KING_ATTACK,
    Tag.DEVELOPMENT,
    Tag.PAWN_PUSH,
    Tag.PASSED_PAWN,
    Tag.QUIET,
    Tag.FORK,
    Tag.PIN,
)
_TAG_INDEX = {t.value: i for i, t in enumerate(LEARNED_TAGS)}

# "Prefere …" / "Evita …" (frases do perfil)
TAG_PHRASES: dict[Tag, str] = {
    Tag.CHECK: "dar xeques",
    Tag.CAPTURE: "capturar",
    Tag.TRADE: "trocar peças",
    Tag.SACRIFICE: "sacrificar material",
    Tag.HANGS: "deixar peças atacadas",
    Tag.PROMOTION: "promover",
    Tag.CASTLE: "rocar",
    Tag.KING_ATTACK: "atacar o rei",
    Tag.DEVELOPMENT: "desenvolver peças",
    Tag.PAWN_PUSH: "avançar peões",
    Tag.PASSED_PAWN: "empurrar peões passados",
    Tag.QUIET: "lances tranquilos",
    Tag.FORK: "garfos",
    Tag.PIN: "cravadas",
}

STUDY_MULTIPV = 20  # opções por posição no estudo (os bots fracos sorteiam entre até ~20 linhas)
STUDY_TIME_S = 0.1
OUTSIDE_RANK = 999  # o lance jogado não estava entre as linhas do motor
MIN_DECISIONS = 12  # menos que isso não dá para ajustar nada
PRIOR_SIGMA_CP = 20.0  # prior dos descontos com poucos dados: sem dados, o estilo fica neutro
SIGMA_GRID = (0.0, 10.0, 25.0, 50.0, 100.0)  # candidatos da validação cruzada (cp)
CV_MIN_DECISIONS = 120  # abaixo disso, prior fixo
CV_FOLDS = 3
P_FLOOR = 1e-4  # probabilidade mínima de um lance (o modelo do bot não alcançaria o lance jogado)
MIN_SUPPORT = 10  # decisões em que o tipo de lance fazia diferença, para mostrar o gosto
SHOWN_MIN_CP = 10.0  # gostos menores que isso não aparecem (ruído; ver docs/benchmarks/observation)
STRENGTH_GRID = tuple(range(0, 101, 2))
YOU = "Você"  # mesmo nome do ProgressStore
OPPONENTS = "Adversários"  # adversário sem nome no Monitor


class Analyzer(Protocol):
    def analyse(self, board: chess.Board, position_id: str, profile: AnalysisProfile) -> EngineAnalysis: ...


@dataclass(frozen=True)
class Option:
    uci: str
    value_cp: int  # valor para quem joga
    rank: int  # posição no MultiPV (OUTSIDE_RANK = fora das linhas)
    tags: tuple[str, ...]  # Tag.value dos tipos de lance


@dataclass(frozen=True)
class Decision:
    fen: str  # posição antes do lance
    played: str
    options: tuple[Option, ...]
    ply: int  # meio-lance da partida (1 = primeiro lance das Brancas)
    phase: str  # abertura / meio-jogo / final
    difficulty: str  # Difficulty.value

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> Decision:
        d = json.loads(text)
        opts = tuple(
            Option(o["uci"], int(o["value_cp"]), int(o["rank"]), tuple(o["tags"])) for o in d["options"]
        )
        return cls(d["fen"], d["played"], opts, int(d["ply"]), d["phase"], d["difficulty"])

    @property
    def played_option(self) -> Option | None:
        return next((o for o in self.options if o.uci == self.played), None)

    def loss_of(self, opt: Option) -> int:
        best = max((o.value_cp for o in self.options if o.rank != OUTSIDE_RANK), default=opt.value_cp)
        return max(0, best - opt.value_cp)


def game_phase(board: chess.Board) -> str:
    if board.fullmove_number <= 12:
        return "abertura"
    weights = {chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}
    material = sum(len(board.pieces(p, c)) * v for p, v in weights.items() for c in chess.COLORS)
    return "final" if material <= 26 else "meio-jogo"


def _outcome_value(board: chess.Board, color: chess.Color) -> int:
    """Valor para ``color`` de uma posição terminal (depois do lance)."""
    if board.is_checkmate():
        return MATE_CP if board.turn != color else -MATE_CP
    return 0


def study_position(
    board: chess.Board,
    played: chess.Move,
    engine: Analyzer,
    time_s: float = STUDY_TIME_S,
    multipv: int = STUDY_MULTIPV,
    ply: int = 0,
) -> Decision | None:
    """Uma decisão: opções do motor (MultiPV) + o lance jogado (avaliado à parte se estiver fora)."""
    color = board.turn
    if board.legal_moves.count() < 2 or played not in board.legal_moves:
        return None
    a = engine.analyse(board, f"estudo-{ply}", AnalysisProfile("estudo", time_s, multipv))
    options: list[Option] = []
    seen: set[str] = set()
    for rank, line in enumerate(a.lines):
        if not line.moves_uci or line.moves_uci[0] in seen:
            continue
        mv = chess.Move.from_uci(line.moves_uci[0])
        v = line_value(line, color)
        if v is None or mv not in board.legal_moves:
            continue
        seen.add(mv.uci())
        options.append(Option(mv.uci(), v, rank, tuple(t.value for t in move_tags(board, mv))))
    if not options:
        return None
    if played.uci() not in seen:
        after = board.copy(stack=False)
        after.push(played)
        if after.is_game_over(claim_draw=False):
            v_played = _outcome_value(after, color)
        else:
            b = engine.analyse(after, f"estudo-{ply}-jogado", AnalysisProfile("estudo", time_s, 1))
            vals = [line_value(ln, color) for ln in b.lines]
            v_played = next((v for v in vals if v is not None), None)  # type: ignore[assignment]
            if v_played is None:
                return None
        options.append(
            Option(
                played.uci(), int(v_played), OUTSIDE_RANK, tuple(t.value for t in move_tags(board, played))
            )
        )
    scored = [(o.uci, o.value_cp) for o in options if o.rank != OUTSIDE_RANK]
    return Decision(
        board.fen(),
        played.uci(),
        tuple(options),
        ply,
        game_phase(board),
        position_difficulty(board, scored).value,
    )


def study_game(
    board: chess.Board,
    color: chess.Color,
    engine: Analyzer,
    time_s: float = STUDY_TIME_S,
    multipv: int = STUDY_MULTIPV,
    stop: threading.Event | None = None,
) -> list[Decision]:
    """Decisões de ``color`` numa partida (``board`` com os lances). Roda em thread de trabalho."""
    replay = board.root()
    out: list[Decision] = []
    for ply, mv in enumerate(board.move_stack, start=1):
        if stop is not None and stop.is_set():
            break
        if replay.turn == color:
            d = study_position(replay, mv, engine, time_s, multipv, ply)
            if d is not None:
                out.append(d)
        replay.push(mv)
    return out


# ------------------------------------------------------------------ modelo vetorizado
@dataclass
class Features:
    """Decisões em matrizes (N decisões × K opções × T tipos de lance)."""

    loss: np.ndarray  # (N, K) perda vs. a melhor linha, em cp
    rank: np.ndarray  # (N, K)
    valid: np.ndarray  # (N, K) bool
    tags: np.ndarray  # (N, K, T)
    factor: np.ndarray  # (N,) fator de dificuldade da posição (modo natural)
    played: np.ndarray  # (N,) índice da opção jogada

    def __len__(self) -> int:
        return int(self.loss.shape[0])


def featurize(decisions: Iterable[Decision]) -> Features:
    rows = [d for d in decisions if d.played_option is not None and d.options]
    n = len(rows)
    k = max((len(d.options) for d in rows), default=1)
    t = len(LEARNED_TAGS)
    loss = np.zeros((n, k))
    rank = np.full((n, k), OUTSIDE_RANK + 1)
    valid = np.zeros((n, k), dtype=bool)
    tags = np.zeros((n, k, t))
    factor = np.ones(n)
    played = np.zeros(n, dtype=int)
    for i, d in enumerate(rows):
        for j, o in enumerate(d.options):
            loss[i, j] = d.loss_of(o)
            rank[i, j] = o.rank
            valid[i, j] = True
            for tag in o.tags:
                ti = _TAG_INDEX.get(tag)
                if ti is not None:
                    tags[i, j, ti] = 1.0
            if o.uci == d.played:
                played[i] = j
        try:
            factor[i] = DIFFICULTY_FACTOR[Difficulty(d.difficulty)]
        except ValueError:
            factor[i] = 1.0
    return Features(loss, rank, valid, tags, factor, played)


@dataclass(frozen=True)
class _Level:
    temperature: float
    err_rate: float
    err_temp: float
    max_loss: float
    multipv: int
    style_scale: float


def _level(value: float) -> _Level:
    s = strength_from_value(value)
    scale = min(1.0, (s.temperature_cp + s.error_rate * s.error_temperature_cp) / 60.0)
    return _Level(s.temperature_cp, s.error_rate, s.error_temperature_cp, s.max_loss_cp, s.multipv, scale)


def _softmax(eff: np.ndarray, pool: np.ndarray, temp: np.ndarray) -> np.ndarray:
    masked = np.where(pool, eff, np.inf)
    base = masked.min(axis=1, keepdims=True)
    base = np.where(np.isfinite(base), base, 0.0)
    z = np.where(pool, np.exp(-(np.where(pool, eff, base) - base) / temp[:, None]), 0.0)
    total = z.sum(axis=1, keepdims=True)
    return np.divide(z, total, out=np.zeros_like(z), where=total > 0)


def probabilities(
    feat: Features, value: float, bonus: np.ndarray, natural: bool = True
) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Probabilidade (N, K) de o bot de força ``value`` com descontos ``bonus`` (T,) escolher cada
    opção — as mesmas contas de ``strength.weigh_candidates``. Devolve também os termos do gradiente."""
    lv = _level(value)
    pool = feat.valid & (feat.rank < lv.multipv) & (feat.loss <= lv.max_loss)
    if lv.temperature <= 0:  # força 100: sempre a melhor linha
        best = pool & (feat.loss == 0)
        total = best.sum(axis=1, keepdims=True)
        p = np.divide(best.astype(float), total, out=np.zeros(best.shape), where=total > 0)
        return p, {}
    f = feat.factor if natural else np.ones(len(feat))
    t1 = lv.temperature * f
    raw = feat.tags @ bonus
    active = (raw > -MAX_BONUS_CP) & (raw < MAX_BONUS_CP)
    eff = feat.loss - np.clip(raw, -MAX_BONUS_CP, MAX_BONUS_CP) * lv.style_scale
    p1 = _softmax(eff, pool, t1)
    terms = {"p1": p1, "t1": t1, "active": active}
    if lv.err_rate > 0 and lv.err_temp > 0:
        e = np.minimum(0.9, lv.err_rate * f)
        t2 = lv.err_temp * f
        p2 = _softmax(eff, pool, t2)
        terms |= {"p2": p2, "t2": t2, "e": e}
        p = (1 - e)[:, None] * p1 + e[:, None] * p2
    else:
        p = p1
    terms["scale"] = np.array(lv.style_scale)
    return p, terms


def log_likelihood(feat: Features, value: float, bonus: np.ndarray, natural: bool = True) -> float:
    p, _ = probabilities(feat, value, bonus, natural)
    pj = p[np.arange(len(feat)), feat.played]
    return float(np.log(np.maximum(pj, P_FLOOR)).sum())


def _gradient(feat: Features, value: float, bonus: np.ndarray, natural: bool) -> tuple[float, np.ndarray]:
    p, terms = probabilities(feat, value, bonus, natural)
    idx = np.arange(len(feat))
    pj = p[idx, feat.played]
    ll = float(np.log(np.maximum(pj, P_FLOOR)).sum())
    if not terms:
        return ll, np.zeros_like(bonus)
    g = feat.tags * terms["active"][:, :, None]  # d(desconto)/d(bônus), antes da escala
    gp = g[idx, feat.played]  # (N, T)
    scale = float(terms["scale"])

    def part(pk: np.ndarray, tk: np.ndarray) -> np.ndarray:
        mean = np.einsum("nk,nkt->nt", pk, g)
        return pk[idx, feat.played][:, None] * (scale / tk)[:, None] * (gp - mean)

    dp = part(terms["p1"], terms["t1"])
    if "p2" in terms:
        e = terms["e"][:, None]
        dp = (1 - e) * dp + e * part(terms["p2"], terms["t2"])
    ok = pj >= P_FLOOR
    grad = (dp[ok] / pj[ok][:, None]).sum(axis=0)
    return ll, grad


def fit_bonus(
    feat: Features,
    value: float,
    init: np.ndarray | None = None,
    sigma: float = PRIOR_SIGMA_CP,
    iters: int = 300,
    lr: float = 4.0,
    natural: bool = True,
) -> np.ndarray:
    """Descontos MAP por tipo de lance para a força ``value`` (Adam com projeção em ±MAX_BONUS_CP)."""
    b = np.zeros(len(LEARNED_TAGS)) if init is None else init.astype(float).copy()
    m = np.zeros_like(b)
    v = np.zeros_like(b)
    for it in range(1, iters + 1):
        _ll, grad = _gradient(feat, value, b, natural)
        grad = grad - b / sigma**2
        m = 0.9 * m + 0.1 * grad
        v = 0.999 * v + 0.001 * grad**2
        step = lr * (m / (1 - 0.9**it)) / (np.sqrt(v / (1 - 0.999**it)) + 1e-8)
        b = np.clip(b + step, -MAX_BONUS_CP, MAX_BONUS_CP)
    return b


def objective(feat: Features, value: float, bonus: np.ndarray, sigma: float = PRIOR_SIGMA_CP) -> float:
    return log_likelihood(feat, value, bonus) - float((bonus**2).sum()) / (2 * sigma**2)


def fit_strength(feat: Features, bonus: np.ndarray, grid: Iterable[int] = STRENGTH_GRID) -> int:
    return max(grid, key=lambda s: (log_likelihood(feat, s, bonus), -s))


@dataclass
class ObservedProfile:
    """Retrato de um jogador observado — e os parâmetros do bot que joga como ele."""

    player: str
    games: int
    decisions: int
    strength: int
    tag_bonus: dict[str, float] = field(default_factory=dict)  # Tag.value -> cp
    support: dict[str, int] = field(default_factory=dict)  # decisões em que o tipo fazia diferença
    acpl: float = 0.0
    blunder_rate: float = 0.0  # perdas >= 200 cp
    engine_match: float = 0.0  # lance jogado = melhor linha do motor
    phase_acpl: dict[str, float] = field(default_factory=dict)
    tag_rates: dict[str, tuple[float, float]] = field(default_factory=dict)  # (jogador, melhor do motor)
    top1: float = 0.0  # o espelho daria o lance jogado como mais provável
    mean_p: float = 0.0  # probabilidade média que o espelho dá ao lance jogado
    style_gain: float = 0.0  # log-verossimilhança por lance ganha com o estilo (nats)
    style_prior: float = PRIOR_SIGMA_CP  # desvio do prior dos gostos escolhido (0 = sem estilo)

    @property
    def rating(self) -> float:
        return 600.0 + 14.0 * self.strength  # mesma escala de ``progress.initial_bot_rating``

    @property
    def level_text(self) -> str:
        return f"Força {self.strength} ({maia_equivalent(self.strength)})"

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> ObservedProfile:
        d = json.loads(text)
        d["tag_rates"] = {k: (float(a), float(b)) for k, (a, b) in d.get("tag_rates", {}).items()}
        return cls(**d)

    def shown_bonus(self) -> list[tuple[Tag, float]]:
        """Gostos com apoio suficiente nos dados, do mais forte ao mais fraco."""
        out = [
            (Tag(k), v)
            for k, v in self.tag_bonus.items()
            if abs(v) >= SHOWN_MIN_CP and self.support.get(k, 0) >= MIN_SUPPORT
        ]
        return sorted(out, key=lambda kv: -abs(kv[1]))

    def signature(self, limit: int = 4) -> list[str]:
        lines = []
        for tag, v in self.shown_bonus()[:limit]:
            verb = "Prefere" if v > 0 else "Evita"
            lines.append(f"{verb} {TAG_PHRASES.get(tag, tag.value)} ({v:+.0f} cp)")
        return lines

    def personality(self) -> Personality:
        return Personality(
            mirror_key(self.player),
            f"Espelho: {self.player}",
            f"Aprendido observando {self.games} partida(s) ({self.decisions} lances): {self.level_text}.",
            "#9aa4ff",
            tag_bonus={Tag(k): v for k, v in self.tag_bonus.items() if abs(v) >= 1},
            book_bonus=0.0,
            phrases=("Já vi essa posição antes…", "Jogo como você joga.", "Conheço esse caminho."),
        )


MIRROR_PREFIX = "espelho:"


def mirror_key(player: str) -> str:
    return MIRROR_PREFIX + player


def mirror_player(key: str) -> str | None:
    return key[len(MIRROR_PREFIX) :] if key.startswith(MIRROR_PREFIX) else None


def _describe(feat: Features, decisions: list[Decision], value: int, bonus: np.ndarray) -> dict[str, object]:
    idx = np.arange(len(feat))
    p, _ = probabilities(feat, value, bonus)
    pj = p[idx, feat.played]
    masked = np.where(p > 0, p, -1.0)
    top1 = float((masked.argmax(axis=1) == feat.played).mean())
    lv = _level(value)
    pool = feat.valid & (feat.rank < lv.multipv) & (feat.loss <= lv.max_loss)
    support = {}
    for ti, tag in enumerate(LEARNED_TAGS):
        has = (feat.tags[:, :, ti] > 0) & pool
        varies = has.any(axis=1) & ~(has == pool).all(axis=1)
        support[tag.value] = int(varies.sum())
    losses = [min(1000, d.loss_of(d.played_option)) for d in decisions if d.played_option is not None]
    by_phase: dict[str, list[int]] = {}
    for d, loss in zip(decisions, losses, strict=False):
        by_phase.setdefault(d.phase, []).append(loss)
    rates: dict[str, tuple[float, float]] = {}
    n = max(1, len(decisions))
    for tag in LEARNED_TAGS:
        mine = sum(1 for d in decisions if (po := d.played_option) is not None and tag.value in po.tags)
        best = sum(
            1 for d in decisions if d.options and tag.value in min(d.options, key=lambda o: o.rank).tags
        )
        rates[tag.value] = (mine / n, best / n)
    return {
        "top1": top1,
        "mean_p": float(pj.mean()) if len(pj) else 0.0,
        "support": support,
        "acpl": float(np.mean(losses)) if losses else 0.0,
        "blunder_rate": float(np.mean([x >= 200 for x in losses])) if losses else 0.0,
        "engine_match": float(np.mean([x == 0 for x in losses])) if losses else 0.0,
        "phase_acpl": {k: float(np.mean(v)) for k, v in by_phase.items()},
        "tag_rates": rates,
    }


def _subset(feat: Features, idx: np.ndarray) -> Features:
    return Features(
        feat.loss[idx], feat.rank[idx], feat.valid[idx], feat.tags[idx], feat.factor[idx], feat.played[idx]
    )


def choose_sigma(
    feat: Features, value: float, grid: Iterable[float] = SIGMA_GRID, folds: int = CV_FOLDS
) -> float:
    """Força do prior dos gostos por validação cruzada em blocos contíguos (≈ partidas inteiras):
    o estilo fica só tão forte quanto os dados sustentam fora da amostra. 0 = sem estilo."""
    n = len(feat)
    if n < CV_MIN_DECISIONS:
        # poucos lances para validar: sem estilo (na revisão, com < 120 lances o estilo não ganhava de
        # "só a força" fora da amostra — eram gostos inventados)
        return 0.0
    blocks = np.array_split(np.arange(n), folds)
    zero = np.zeros(len(LEARNED_TAGS))
    best_sigma, best_score = 0.0, -math.inf
    for sigma in grid:
        score = 0.0
        for k in range(folds):
            train = np.concatenate([b for j, b in enumerate(blocks) if j != k])
            test = _subset(feat, blocks[k])
            bonus = zero if sigma <= 0 else fit_bonus(_subset(feat, train), value, sigma=sigma, iters=200)
            score += log_likelihood(test, value, bonus)
        if score > best_score + 1e-9:  # empate: fica o prior mais forte (grade em ordem crescente)
            best_sigma, best_score = sigma, score
    return best_sigma


def fit_profile(
    decisions: list[Decision], player: str, games: int, sigma: float | None = None
) -> ObservedProfile | None:
    """Ajusta força + estilo às decisões (subida coordenada: força em grade, descontos por gradiente).

    ``sigma=None``: o prior dos gostos é escolhido por validação cruzada (``choose_sigma``).
    """
    decisions = [d for d in decisions if d.played_option is not None]
    if len(decisions) < MIN_DECISIONS:
        return None
    feat = featurize(decisions)
    zero = np.zeros(len(LEARNED_TAGS))
    value = fit_strength(feat, zero)
    ll0 = log_likelihood(feat, value, zero)
    if sigma is None:
        sigma = choose_sigma(feat, value)
    bonus = zero if sigma <= 0 else fit_bonus(feat, value, sigma=sigma)
    for _ in range(3):
        nv = fit_strength(feat, bonus)
        if nv == value:
            break
        value = nv
        if sigma > 0:
            bonus = fit_bonus(feat, value, init=bonus, sigma=sigma)
    ll = log_likelihood(feat, value, bonus)
    desc = _describe(feat, decisions, value, bonus)
    return ObservedProfile(
        player=player,
        games=games,
        decisions=len(decisions),
        strength=int(value),
        tag_bonus={t.value: round(float(b), 1) for t, b in zip(LEARNED_TAGS, bonus, strict=True)},
        style_gain=(ll - ll0) / len(decisions),
        style_prior=float(sigma),
        **desc,  # type: ignore[arg-type]
    )


# ------------------------------------------------------------- repertório observado
Replies = Callable[[chess.Board], list[tuple[str, int, float]]]  # (uci, vezes, perda média)


def observed_lines(
    mine: Replies,
    theirs: Replies,
    color: chess.Color,
    start: chess.Board | None = None,
    max_plies: int = 16,
    max_branch: int = 3,
    max_lines: int = 40,
) -> list[list[str]]:
    """Linhas de repertório montadas SÓ com o que foi observado: na sua vez, o seu lance mais
    jogado; na vez do adversário, as respostas que adversários reais já deram (até ``max_branch``,
    as mais frequentes). Cada linha termina onde acaba o que se viu (ou em ``max_plies``).

    A expansão é pela FREQUÊNCIA (melhor primeiro): o alcance de um caminho é o produto das
    frequências relativas das respostas do adversário (o seu lance passa 100%), e as
    ``max_lines`` linhas são as de maior alcance — uma resposta comum nunca fica de fora porque
    uma rara, vista antes na ordem dos lances, gastou o limite em sub-variações."""
    out: list[list[str]] = []
    root = start.copy() if start is not None else chess.Board()

    def legal(board: chess.Board, rows: list[tuple[str, int, float]]) -> list[tuple[str, int]]:
        ok = {m.uci() for m in board.legal_moves}
        return sorted(((u, c) for u, c, _ in rows if u in ok and c > 0), key=lambda kv: (-kv[1], kv[0]))

    tie = itertools.count()
    heap: list[tuple[float, int, list[str]]] = [(-1.0, next(tie), [])]  # (-alcance, desempate, caminho)
    while heap and len(out) < max_lines:
        neg, _, path = heapq.heappop(heap)
        board = root.copy(stack=False)
        for uci in path:
            board.push_uci(uci)
        options = legal(board, (mine if board.turn == color else theirs)(board))
        total = sum(c for _, c in options)
        options = options[:1] if board.turn == color else options[:max_branch]
        if not options or len(path) >= max_plies:
            if path:
                out.append(path)
            continue
        for uci, count in options:
            share = 1.0 if board.turn == color else count / total
            heapq.heappush(heap, (neg * share, next(tie), [*path, uci]))
    # só faz sentido se houver ao menos um lance SEU na linha
    first_mine = 0 if root.turn == color else 1
    return [ln for ln in out if len(ln) > first_mine]


class ObservedBook:
    """Livro de aberturas aprendido só com as partidas observadas (sem nomes de repositório).

    Tem a mesma interface que os bots usam do ``OpeningBook`` (``known_moves``), então pode
    substituí-lo nos bots do laboratório.
    """

    def __init__(self, replies: Replies, who: str = "observado") -> None:
        self._replies = replies
        self.who = who

    def distribution(self, board: chess.Board) -> dict[str, int]:
        legal = {m.uci() for m in board.legal_moves}
        return {u: c for u, c, _ in self._replies(board) if u in legal and c > 0}

    def in_book(self, board: chess.Board) -> bool:
        return bool(self.distribution(board))

    def known_moves(self, board: chess.Board, max_examples: int = 3) -> list[KnownMove]:
        out = []
        for uci, count in sorted(self.distribution(board).items(), key=lambda kv: -kv[1]):
            mv = chess.Move.from_uci(uci)
            out.append(KnownMove(uci, board.san(mv), None, count, (f"visto {count}× ({self.who})",)))
        return out


class ObservedModel:
    """``HumanModel`` de um jogador observado: frequência dos lances dele na posição (Laplace)."""

    def __init__(self, replies: Replies, player: str, min_count: int = 1) -> None:
        self._replies = replies
        self.name = f"{player} (observado)"
        self.min_count = min_count

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        from argus.chess.human_model import normalize

        rows = self._replies(board)
        if sum(c for _, c, _ in rows) < self.min_count:
            return {}
        return normalize({u: c + 0.5 for u, c, _ in rows}, board)


class MirrorPolicy(MovePolicy):
    """Bot que joga como o jogador observado.

    Numa posição que a pessoa já enfrentou, repete o que ela jogou (sorteio pela frequência), com
    confiança ``n / (n + 1)`` para ``n`` vezes vista; fora disso, escolhe entre as linhas do motor
    com a força e os gostos ajustados (``fit_profile``).
    """

    def __init__(
        self,
        profile: ObservedProfile,
        book: ObservedBook | None = None,
        seed: int | None = None,
        natural: bool = True,
        clock: Callable[[chess.Color], float | None] | None = None,
    ) -> None:
        strength = strength_from_value(profile.strength)
        super().__init__(strength, seed=seed, personality=profile.personality(), natural=natural, clock=clock)
        self.profile = profile
        self.observed = book
        self.imitated = 0  # lances repetidos do repertório observado (para a interface/testes)

    @property
    def label(self) -> str:
        return f"Espelho: {self.profile.player} ({self.profile.level_text})"

    def _imitate(self, board: chess.Board, analysis: EngineAnalysis | None) -> MoveChoice | None:
        if self.observed is None:
            return None
        dist = self.observed.distribution(board)
        n = sum(dist.values())
        if n == 0 or self.rng.random() >= n / (n + 1.0):
            return None
        r = self.rng.random() * n
        acc = 0.0
        pick = next(iter(dist))
        for uci, c in dist.items():
            acc += c
            if r < acc:
                pick = uci
                break
        loss = -1
        if analysis is not None and analysis.lines:
            vals = {ln.moves_uci[0]: line_value(ln, board.turn) for ln in analysis.lines if ln.moves_uci}
            best = max((v for v in vals.values() if v is not None), default=None)
            mine = vals.get(pick)
            if best is not None and mine is not None:
                loss = best - mine
        self.imitated += 1
        return MoveChoice(chess.Move.from_uci(pick), loss, (), True)

    def choose(self, board: chess.Board, analysis: EngineAnalysis) -> MoveChoice | None:
        choice = self._imitate(board, analysis)
        if choice is not None:
            self.last_choice = choice
            return choice
        return super().choose(board, analysis)


def sample_from(rng: random.Random, probs: dict[str, float]) -> str:
    r = rng.random()
    acc = 0.0
    last = ""
    for uci, p in probs.items():
        acc += p
        last = uci
        if r < acc:
            return uci
    return last


def holdout_report(train: list[Decision], test: list[Decision], player: str = "teste") -> dict[str, float]:
    """Mede o espelho em lances que ele NÃO viu: log-verossimilhança e acerto do 1º palpite
    contra (a) só a força ajustada e (b) "joga a melhor linha do motor"."""
    prof = fit_profile(train, player, 0)
    if prof is None or not test:
        return {}
    feat = featurize(test)
    bonus = np.array([prof.tag_bonus.get(t.value, 0.0) for t in LEARNED_TAGS])
    zero = np.zeros(len(LEARNED_TAGS))
    train_feat = featurize(train)
    v0 = fit_strength(train_feat, zero)

    def top1(value: int, b: np.ndarray) -> float:
        p, _ = probabilities(feat, value, b)
        return float((np.where(p > 0, p, -1).argmax(axis=1) == feat.played).mean())

    n = len(feat)
    engine_top1 = float(
        np.mean([d.played_option is not None and d.loss_of(d.played_option) == 0 for d in test])
    )
    return {
        "n_test": float(n),
        "strength": float(prof.strength),
        "ll_mirror": log_likelihood(feat, prof.strength, bonus) / n,
        "ll_strength_only": log_likelihood(feat, v0, zero) / n,
        "top1_mirror": top1(prof.strength, bonus),
        "top1_strength_only": top1(v0, zero),
        "top1_engine_best": engine_top1,
        "nats_gain": (log_likelihood(feat, prof.strength, bonus) - log_likelihood(feat, v0, zero)) / n,
        "perplexity_mirror": math.exp(-log_likelihood(feat, prof.strength, bonus) / n),
    }
