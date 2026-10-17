"""Mistura de lances dos bots do laboratório: muito bons + aprendidos + razoáveis.

Em vez de jogar sempre o melhor lance, a cada lance o bot sorteia primeiro a FONTE e depois o
lance dentro dela:

* **Muito bom** — linhas do motor que perdem no máximo ``VERY_GOOD_MAX_LOSS`` (25 cp) para a melhor.
* **Aprendido** — lances que o ARGUS aprendeu, não os de um catálogo: os que viu pessoas jogarem
  (você e os adversários, ``storage.observation_store``) e os que deram vitória ou empate nas
  partidas do próprio laboratório (``storage.learning``: experiência) — na mesma posição ou, com peso
  menor, na mesma ESTRUTURA DE PEÕES (mesma peça, mesmas casas; estrutura completa 0,5, centro c–f
  0,3, centro d–e 0,15 — ``LearningStore.structure_moves``). Só entram se o motor os tiver
  entre as linhas da posição e a perda for ≤ ``LEARNED_MAX_LOSS`` (150 cp, o mesmo teto dos razoáveis): aprender não é repetir
  um erro grave.
* **Razoável** — linhas do motor entre 25 e ``REASONABLE_MAX_LOSS`` (150 cp): lances jogáveis que
  não são os melhores. É assim que o bot experimenta lances novos; o resultado de cada partida vai
  para a experiência e os que funcionam passam a ser "aprendidos" nas partidas seguintes.

Os pesos das fontes são configuráveis (padrão 50/30/20). Se uma fonte não tem lance na posição,
o peso dela é dividido entre as outras. Dentro de cada fonte de motor o sorteio favorece a menor
perda (e os tipos de lance da personalidade); dentro dos aprendidos, quem foi mais visto/teve
melhor resultado. Escopo: só o laboratório e os torneios locais.
"""

from __future__ import annotations

import enum
import math
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Protocol

import chess

from argus.chess.move_tags import move_tags
from argus.chess.personality import Personality
from argus.chess.strength import (
    MAX_BONUS_CP,
    Candidate,
    MoveChoice,
    MovePolicy,
    StrengthLevel,
    line_value,
)
from argus.domain.types import EngineAnalysis

VERY_GOOD_MAX_LOSS = 25
REASONABLE_MAX_LOSS = 150
LEARNED_MAX_LOSS = 150  # = razoável: aprender não é repetir um erro grave (nem de um adversário observado)
MIN_MULTIPV = 12  # linhas pedidas ao motor: precisa de opções razoáveis e de avaliar os aprendidos
VERY_GOOD_TEMP = 12.0  # cp: entre os muito bons, a melhor linha pesa mais
REASONABLE_TEMP = 70.0  # cp: entre os razoáveis, perdas menores pesam mais, mas todos aparecem
PERSONALITY_SHARE = 0.5  # a personalidade pesa metade do que pesa no modo normal (dentro da fonte)


class Source(enum.StrEnum):
    VERY_GOOD = "muito bom"
    LEARNED = "aprendido"
    REASONABLE = "razoável"


PLURAL = {Source.VERY_GOOD: "muito bons", Source.LEARNED: "aprendidos", Source.REASONABLE: "razoáveis"}
SOURCE_COLORS = {Source.VERY_GOOD: "#3fb950", Source.LEARNED: "#bc8cff", Source.REASONABLE: "#e6b450"}


@dataclass(frozen=True)
class MoveMix:
    """Pesos das fontes (qualquer escala; normalizados no sorteio)."""

    very_good: float = 50.0
    learned: float = 30.0
    reasonable: float = 20.0

    def weights(self) -> dict[Source, float]:
        raw = {
            Source.VERY_GOOD: self.very_good,
            Source.LEARNED: self.learned,
            Source.REASONABLE: self.reasonable,
        }
        return {k: max(0.0, v) for k, v in raw.items()}

    @property
    def label(self) -> str:
        w = self.weights()
        total = sum(w.values()) or 1.0
        return " · ".join(f"{s.value} {100 * v / total:.0f}%" for s, v in w.items())

    def to_dict(self) -> dict[str, float]:
        return {"very_good": self.very_good, "learned": self.learned, "reasonable": self.reasonable}

    @classmethod
    def from_dict(cls, d: Mapping[str, object] | None) -> MoveMix:
        d = d or {}
        return cls(
            float(d.get("very_good", 50.0)),  # type: ignore[arg-type]
            float(d.get("learned", 30.0)),  # type: ignore[arg-type]
            float(d.get("reasonable", 20.0)),  # type: ignore[arg-type]
        )


class StructureLike(Protocol):
    level: str
    weight: float
    wins: int
    draws: int
    losses: int


class LearnedSource(Protocol):
    def learned_moves(self, board: chess.Board) -> dict[str, tuple[float, str]]:
        """uci -> (peso > 0, motivo legível) dos lances aprendidos nesta posição."""
        ...


class LearnedMoves:
    """Lances aprendidos = observados (pessoas) + experiência própria do laboratório.

    ``observed``: ``board -> [(uci, vezes, perda média)]`` (ex.: ``ObservationStore.replies_of(None)``).
    ``experience``: ``board -> {uci: (vitórias, empates, derrotas)}`` de quem jogou o lance
    (``LearningStore.move_stats``); ``structure``: o mesmo por estrutura de peões
    (``LearningStore.structure_moves``: nível e peso de cada lance), só para lances sem experiência
    na posição exata. Da experiência só entram lances com placar ≥ 50%.
    """

    def __init__(
        self,
        observed: Callable[[chess.Board], list[tuple[str, int, float]]] | None = None,
        experience: Callable[[chess.Board], dict[str, tuple[int, int, int]]] | None = None,
        structure: Callable[[chess.Board], Mapping[str, StructureLike]] | None = None,
    ) -> None:
        self._observed = observed
        self._experience = experience
        self._structure = structure

    def learned_moves(self, board: chess.Board) -> dict[str, tuple[float, str]]:
        out: dict[str, tuple[float, list[str]]] = {}

        def add(uci: str, weight: float, why: str) -> None:
            w, whys = out.get(uci, (0.0, []))
            out[uci] = (w + weight, [*whys, why])

        if self._observed is not None:
            for uci, count, _loss in self._observed(board):
                if count > 0:
                    add(uci, float(count), f"visto {count}× em partidas observadas")
        exact: set[str] = set()
        if self._experience is not None:
            for uci, (w, d, lo) in self._experience(board).items():
                exact.add(uci)
                n = w + d + lo
                score = (w + 0.5 * d) / n if n else 0.0
                if n and score >= 0.5:
                    add(uci, n * score, f"laboratório: {w}V {d}E {lo}D")
        if self._structure is not None:
            for uci, st in self._structure(board).items():
                n = st.wins + st.draws + st.losses
                score = (st.wins + 0.5 * st.draws) / n if n else 0.0
                if uci not in exact and n and score >= 0.5:
                    add(
                        uci,
                        st.weight * n * score,
                        f"mesma estrutura de peões ({st.level}): {st.wins}V {st.draws}E {st.losses}D",
                    )
        return {u: (w, "; ".join(whys)) for u, (w, whys) in out.items()}


@dataclass(frozen=True)
class MixOption:
    uci: str
    source: Source
    loss_cp: int
    weight: float  # peso DENTRO da fonte
    note: str = ""


@dataclass
class MixReport:
    """Opções por fonte e a probabilidade final de cada lance (para a interface e os testes)."""

    options: dict[Source, list[MixOption]] = field(default_factory=dict)
    source_prob: dict[Source, float] = field(default_factory=dict)  # já redistribuído

    def move_probabilities(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for src, opts in self.options.items():
            total = sum(o.weight for o in opts)
            if total <= 0:
                continue
            for o in opts:
                out[o.uci] = out.get(o.uci, 0.0) + self.source_prob.get(src, 0.0) * o.weight / total
        return out


def _bonus(board: chess.Board, uci: str, pers: Personality | None) -> float:
    if pers is None or not pers.tag_bonus:
        return 0.0
    tags = move_tags(board, chess.Move.from_uci(uci))
    b = sum(pers.tag_bonus.get(t, 0.0) for t in tags)
    return max(-MAX_BONUS_CP, min(MAX_BONUS_CP, b)) * PERSONALITY_SHARE


def mix_report(
    board: chess.Board,
    analysis: EngineAnalysis,
    mix: MoveMix,
    learned: LearnedSource | None = None,
    pers: Personality | None = None,
) -> MixReport:
    """Classifica os lances da posição nas três fontes e calcula as probabilidades do sorteio."""
    color = board.turn
    values: dict[str, int] = {}
    for line in analysis.lines:
        if not line.moves_uci:
            continue
        uci = line.moves_uci[0]
        v = line_value(line, color)
        if v is None or uci in values or chess.Move.from_uci(uci) not in board.legal_moves:
            continue
        values[uci] = v
    report = MixReport()
    if not values:
        return report
    best = max(values.values())
    very: list[MixOption] = []
    reasonable: list[MixOption] = []
    for uci, v in values.items():
        loss = best - v
        if loss <= VERY_GOOD_MAX_LOSS:
            w = math.exp(-(loss - _bonus(board, uci, pers)) / VERY_GOOD_TEMP)
            very.append(MixOption(uci, Source.VERY_GOOD, loss, w))
        elif loss <= REASONABLE_MAX_LOSS:
            w = math.exp(-(loss - VERY_GOOD_MAX_LOSS - _bonus(board, uci, pers)) / REASONABLE_TEMP)
            reasonable.append(MixOption(uci, Source.REASONABLE, loss, w))
    learned_opts: list[MixOption] = []
    if learned is not None:
        for uci, (weight, why) in learned.learned_moves(board).items():
            v = values.get(uci)
            if v is None or weight <= 0 or best - v > LEARNED_MAX_LOSS:
                continue  # sem avaliação do motor ou erro grave: não é "aprendido", é um risco
            learned_opts.append(MixOption(uci, Source.LEARNED, best - v, weight, why))
    report.options = {
        s: opts
        for s, opts in (
            (Source.VERY_GOOD, very),
            (Source.LEARNED, learned_opts),
            (Source.REASONABLE, reasonable),
        )
        if opts
    }
    weights = {s: w for s, w in mix.weights().items() if s in report.options}
    total = sum(weights.values())
    if total <= 0:  # todos os pesos das fontes disponíveis são 0: fica com o melhor que houver
        weights = {next(iter(report.options)): 1.0}
        total = 1.0
    report.source_prob = {s: w / total for s, w in weights.items()}
    return report


def _draw(rng: random.Random, items: list[tuple[object, float]]) -> object:
    total = sum(w for _, w in items)
    r = rng.random() * total
    acc = 0.0
    for item, w in items:
        acc += w
        if r < acc:
            return item
    return items[-1][0]


class MixPolicy(MovePolicy):
    """Bot que mistura lances muito bons, aprendidos e razoáveis (ver o módulo).

    Pede ao motor pelo menos ``MIN_MULTIPV`` linhas. Sem nenhuma linha utilizável, cai na política
    normal da força escolhida. ``counts`` guarda quantos lances de cada fonte foram jogados.
    """

    def __init__(
        self,
        strength: StrengthLevel,
        mix: MoveMix,
        learned: LearnedSource | None = None,
        seed: int | None = None,
        personality: Personality | None = None,
        **kw: object,
    ) -> None:
        super().__init__(
            replace(strength, multipv=max(MIN_MULTIPV, strength.multipv)),
            seed=seed,
            personality=personality,
            **kw,  # type: ignore[arg-type]
        )
        self.mix = mix
        self.learned = learned
        self.counts: dict[Source, int] = {s: 0 for s in Source}
        self.losses: dict[Source, list[int]] = {s: [] for s in Source}  # perda de cada lance jogado
        self.last_report: MixReport | None = None

    @property
    def label(self) -> str:
        return f"{super().label} · mistura ({self.mix.label})"

    def choose(self, board: chess.Board, analysis: EngineAnalysis) -> MoveChoice | None:
        report = mix_report(board, analysis, self.mix, self.learned, self.personality)
        self.last_report = report
        if not report.options:
            return super().choose(board, analysis)
        src = _draw(self.rng, list(report.source_prob.items()))
        assert isinstance(src, Source)
        opts = report.options[src]
        pick = _draw(self.rng, [(o, o.weight) for o in opts])
        assert isinstance(pick, MixOption)
        probs = report.move_probabilities()
        losses = {o.uci: o.loss_cp for os_ in report.options.values() for o in os_}
        cands = tuple(Candidate(u, losses.get(u, 0), 0.0, p) for u, p in probs.items())
        self.counts[src] += 1
        self.losses[src].append(pick.loss_cp)
        choice = MoveChoice(
            chess.Move.from_uci(pick.uci), pick.loss_cp, cands, src == Source.LEARNED, src.value, pick.note
        )
        self.last_choice = choice
        return choice

    def reset_counts(self) -> None:
        self.counts = {s: 0 for s in Source}
        self.losses = {s: [] for s in Source}

    def summary(self) -> str:
        total = sum(self.counts.values())
        if not total:
            return ""
        return "Mistura: " + ", ".join(
            f"{n} {s.value if n == 1 else PLURAL[s]}" for s, n in self.counts.items()
        )
