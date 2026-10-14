"""Plano de treino a partir de um relatório: recomendações pelos pontos fracos e exercícios.

* **Fase mais fraca**: maior perda efetiva média por lance entre as fases com pelo menos
  ``MIN_PHASE_MOVES`` lances do jogador.
* **Erro mais frequente**: categoria com mais ocorrências (empate: maior perda média).
* **Abertura**: a família com ≥ 2 partidas e pior aproveitamento (pontos), se abaixo de 50 %.
* **Exercícios**: cada lance do jogador com perda efetiva ≥ 150 cp vira um exercício em
  ``ProgressStore`` (``source="análise"``, ``theme`` = categoria). Valem o melhor lance e as linhas
  MultiPV a até 50 cp dele; num mate perdido, a sequência de mate do motor vai em ``solution``.

**Dificuldade (rating) do exercício** — estimativa, não medição:

* com modelos humanos (``HumanModel``, ex.: Maia 1100/1500/1900): para cada rating ``r`` a
  probabilidade ``p`` de a rede jogar um lance aceito é tratada como a chance de um jogador ``r``
  resolver; pela fórmula do Elo, ``R = r + 400·log10((1 − p)/p)`` (``p`` limitado a 3–97 %), e o
  rating é a média dessas estimativas;
* sem modelo: ``1900 − 300·log2(perda/150)`` limitado a 900–1900 (erro de 1,5 peão ≈ 1900; quanto
  maior o tropeço, mais "visível" a solução). É um chute inicial; o treino ajusta depois.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import chess

from argus.analysis.batch import BatchReport
from argus.analysis.game_report import (
    TACTIC_MIN_CP,
    CancelFlag,
    ErrorCategory,
    GameReport,
    MoveAnalysis,
    Phase,
    is_cancelled,
)
from argus.chess.human_model import HumanModel
from argus.storage.progress import ProgressStore

log = logging.getLogger(__name__)

SOURCE = "análise"
ACCEPT_CP = 50
MIN_PHASE_MOVES = 4
RATING_MIN, RATING_MAX = 900.0, 1900.0

PHASE_TIPS = {
    Phase.OPENING: (
        "Revise as linhas que você joga no Planejador (livro de aberturas) e priorize desenvolver as "
        "peças e rocar antes de partir para o ataque."
    ),
    Phase.MIDDLEGAME: (
        "A cada lance, procure primeiro xeques, capturas e ameaças — suas e do adversário — e compare "
        "pelo menos dois candidatos antes de jogar."
    ),
    Phase.ENDGAME: (
        "Treine finais básicos (rei ativo, peão passado, oposição, torre atrás do peão) e calcule até "
        "o fim as trocas que simplificam a posição."
    ),
}
CATEGORY_TIPS = {
    ErrorCategory.MISSED_MATE: (
        "Em posições de ataque, verifique todos os xeques antes de qualquer outro lance: o mate estava lá."
    ),
    ErrorCategory.MISSED_TACTIC: (
        "Antes de um lance tranquilo, procure garfos, cravadas e capturas que ganham material — os "
        "exercícios criados abaixo são exatamente essas posições."
    ),
    ErrorCategory.HANGING_PIECE: (
        "Antes de soltar a peça, confira se a casa de destino (e as peças que ela defendia) continua "
        "protegida: conte atacantes e defensores."
    ),
    ErrorCategory.OPENING_ERROR: (
        "Estude os planos típicos das suas aberturas em vez de decorar lances; evite mover a mesma "
        "peça duas vezes e sair cedo com a dama."
    ),
    ErrorCategory.ENDGAME_ERROR: (
        "No final, ative o rei, crie peões passados e calcule as corridas de peão com calma — "
        "pratique posições de final no Laboratório."
    ),
    ErrorCategory.POSITIONAL: (
        "Pergunte-se qual é a pior peça sua e como melhorá-la; evite enfraquecer a estrutura de peões "
        "sem motivo concreto."
    ),
}


@dataclass(frozen=True)
class Exercise:
    fen: str
    best_uci: str
    accepted: tuple[str, ...]
    played_san: str
    loss_cp: int
    theme: str
    rating: float
    solution: tuple[str, ...]
    game_label: str
    move_text: str
    created: bool  # False = a posição já existia no banco de exercícios


@dataclass
class TrainingPlan:
    recommendations: list[str]
    exercises: list[Exercise] = field(default_factory=list)
    focus_phase: Phase | None = None
    focus_category: ErrorCategory | None = None
    saved: bool = False  # exercícios gravados no ProgressStore

    @property
    def created(self) -> int:
        return sum(1 for e in self.exercises if e.created)

    def text(self) -> str:
        lines = ["Plano de treino", ""]
        lines += [f"• {r}" for r in self.recommendations]
        if self.exercises:
            lines += ["", "Exercícios:"]
            for e in self.exercises:
                mark = ("novo" if e.created else "já existia") if self.saved else "não gravado"
                loss = f"{e.loss_cp / 100:.1f}".replace(".", ",")
                lines.append(
                    f"  {e.move_text} ({e.game_label}) — {e.theme}, perda {loss}, rating ≈ {e.rating:.0f} [{mark}]"
                )
        return "\n".join(lines)


def _fmt_cp(v: float) -> str:
    return f"{v:.0f} cp"


def _pct(v: float) -> str:
    return f"{v:.0f}%"


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def loss_rating(loss_cp: int) -> float:
    """Chute de dificuldade só pela perda (ver docstring do módulo)."""
    loss = max(TACTIC_MIN_CP, loss_cp)
    return float(round(max(RATING_MIN, min(RATING_MAX, 1900 - 300 * math.log2(loss / TACTIC_MIN_CP)))))


def estimate_rating(
    loss_cp: int,
    board: chess.Board | None = None,
    accepted: tuple[str, ...] | list[str] = (),
    human: Mapping[int, HumanModel] | None = None,
) -> float:
    """Rating estimado do exercício: modelos humanos por rating se houver; senão pela perda."""
    if human and board is not None and accepted:
        estimates: list[float] = []
        for rating, model in sorted(human.items()):
            try:
                dist = model.reply_distribution(board)
            except Exception:  # modelo opcional (lc0) com problema: segue sem ele
                log.exception("Modelo humano falhou")
                continue
            if not dist:
                continue
            p = sum(dist.get(u, 0.0) for u in accepted)
            p = min(0.97, max(0.03, p))
            estimates.append(rating + 400 * math.log10((1 - p) / p))
        if estimates:
            return float(round(max(400.0, min(2800.0, sum(estimates) / len(estimates)))))
    return loss_rating(loss_cp)


def _as_batch(report: GameReport | BatchReport) -> BatchReport:
    if isinstance(report, BatchReport):
        return report
    return BatchReport([report], report.player_name, report.player_color)


def _mate_solution(move: MoveAnalysis) -> tuple[str, ...]:
    """Sequência de mate do motor (lances alternados) se ela termina mesmo em xeque-mate."""
    board = chess.Board(move.fen_before)
    for uci in move.best_pv_uci:
        mv = chess.Move.from_uci(uci)
        if mv not in board.legal_moves:
            return ()
        board.push(mv)
    return move.best_pv_uci if board.is_checkmate() else ()


def _recommendations(batch: BatchReport) -> tuple[list[str], Phase | None, ErrorCategory | None]:
    recs: list[str] = []
    moves = [m for _i, m in batch.player_moves() if m.loss_cp is not None]
    who = batch.player_label()
    if not moves:
        return [f"Nenhum lance de {who} foi analisado — nada para recomendar ainda."], None, None
    n_games = len(batch.games)
    acc = batch.mean_accuracy
    head = f"{_plural(n_games, 'partida', 'partidas')} e {_plural(len(moves), 'lance', 'lances')} de {who}"
    head += " analisado" if len(moves) == 1 else " analisados"
    if acc is not None:
        head += f"; precisão média {_pct(acc)}"
    recs.append(head + f"; {batch.trend_text()}.")

    stats = batch.phase_stats()
    eligible = [s for s in stats.values() if s.moves >= MIN_PHASE_MOVES and s.mean_loss is not None]
    focus_phase: Phase | None = None
    if eligible:
        worst = max(eligible, key=lambda s: s.mean_loss or 0.0)
        focus_phase = worst.phase
        others = ", ".join(
            f"{s.phase.value} {_fmt_cp(s.mean_loss or 0.0)}" for s in eligible if s.phase != worst.phase
        )
        text = (
            f"Fase mais fraca: {worst.phase.value} — perda média de {_fmt_cp(worst.mean_loss or 0.0)} por "
            f"lance em {_plural(worst.moves, 'lance', 'lances')}, com {_plural(worst.errors, 'erro', 'erros')}"
        )
        text += f" (compare: {others})." if others else "."
        recs.append(text + " " + PHASE_TIPS[worst.phase])

    counts = batch.category_counts()
    focus_cat: ErrorCategory | None = None
    if counts:
        losses = batch.category_mean_loss()
        total = sum(counts.values())
        ranked = sorted(counts, key=lambda c: (-counts[c], -losses.get(c, 0.0), c.value))
        focus_cat = ranked[0]
        n = counts[focus_cat]
        recs.append(
            f"Erro mais frequente: {focus_cat.value} — {n} de {total} erros ({_pct(100 * n / total)}), "
            f"perda média de {_fmt_cp(losses.get(focus_cat, 0.0))}. {CATEGORY_TIPS[focus_cat]}"
        )
        if len(ranked) > 1 and counts[ranked[1]] >= 0.7 * n:
            second = ranked[1]
            recs.append(
                f"Logo atrás: {second.value} ({_plural(counts[second], 'erro', 'erros')}, perda média "
                f"{_fmt_cp(losses.get(second, 0.0))}). {CATEGORY_TIPS[second]}"
            )
    else:
        recs.append("Nenhum erro de 0,8 peão ou mais nos lances analisados — continue assim.")

    openings = [o for o in batch.opening_stats() if o.games >= 2 and o.score_pct is not None]
    if openings:
        worst_op = min(openings, key=lambda o: (o.score_pct or 0.0, o.accuracy or 0.0))
        if (worst_op.score_pct or 0.0) < 50:
            acc_txt = f", precisão média {_pct(worst_op.accuracy)}" if worst_op.accuracy is not None else ""
            pts = f"{worst_op.points:g}".replace(".", ",")
            recs.append(
                f"Abertura a revisar: {worst_op.name} — {pts} de {worst_op.scored_games} pontos em "
                f"{worst_op.games} partidas ({_pct(worst_op.score_pct or 0.0)}{acc_txt})."
            )
    return recs, focus_phase, focus_cat


def training_plan(
    report: GameReport | BatchReport,
    store: ProgressStore | None,
    human: Mapping[int, HumanModel] | None = None,
    min_loss_cp: int = TACTIC_MIN_CP,
    accept_cp: int = ACCEPT_CP,
    cancel: CancelFlag = None,
    on_exercise: Callable[[int, int], None] | None = None,
) -> TrainingPlan:
    """Recomendações e exercícios (gravados em ``store`` se houver) para os lances do jogador.

    ``human``: modelos humanos por rating para estimar a dificuldade (opcional; ver módulo).
    ``on_exercise(feitos, total)`` acompanha a criação dos exercícios.
    """
    batch = _as_batch(report)
    recs, focus_phase, focus_cat = _recommendations(batch)
    plan = TrainingPlan(recs, [], focus_phase, focus_cat, saved=store is not None)
    todo = [
        (i, m)
        for i, m in batch.player_moves()
        if m.loss_cp is not None and m.loss_cp >= min_loss_cp and m.best_uci and m.category is not None
    ]
    for k, (i, m) in enumerate(todo):
        if is_cancelled(cancel):
            break
        assert m.best_uci is not None and m.category is not None and m.loss_cp is not None
        accepted = tuple(m.accepted_moves(accept_cp))
        board = chess.Board(m.fen_before)
        rating = estimate_rating(m.loss_cp, board, accepted, human)
        solution = _mate_solution(m) if m.category == ErrorCategory.MISSED_MATE else ()
        created = False
        if store is not None:
            created = store.add_puzzle(
                m.fen_before,
                m.best_uci,
                list(accepted),
                m.san,
                m.loss_cp,
                SOURCE,
                theme=m.category.value,
                rating=rating,
                solution=list(solution),
            )
        plan.exercises.append(
            Exercise(
                m.fen_before,
                m.best_uci,
                accepted,
                m.san,
                m.loss_cp,
                m.category.value,
                rating,
                solution,
                batch.games[i].label(),
                m.move_text(),
                created,
            )
        )
        if on_exercise is not None:
            on_exercise(k + 1, len(todo))
    if plan.exercises:
        themes = sorted({e.theme for e in plan.exercises})
        limit = f"{min_loss_cp / 100:.1f}".replace(".", ",")
        stored = _plural(plan.created, "novo", "novos") if plan.saved else "não gravados"
        plan.recommendations.append(
            f"{_plural(len(plan.exercises), 'exercício', 'exercícios')} dos erros de {limit} peão ou mais "
            f"({stored}; temas: {', '.join(themes)}): treine em Jogar & Treinar › Treino dos seus erros."
        )
    return plan
