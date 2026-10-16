"""Rating de táticas (Glicko-2) e seleção adaptativa dos exercícios.

* ``glicko2_update``: o algoritmo de Glickman (2013) completo para um período de rating — a
  volatilidade é resolvida pelo método de Illinois. Aqui cada exercício resolvido (ou errado) é um
  período com UMA "partida": você contra o exercício (score 1 = resolveu, 0,5 = resolveu com dica,
  0 = errou ou pediu a solução) e o exercício contra você (score oposto).
* Simplificações (ADR 0015): a volatilidade dos exercícios não é guardada (fixa em
  ``PUZZLE_VOL``); o desvio (RD) tem piso (``MIN_RD`` / ``MIN_PUZZLE_RD``) e cresce com os dias
  sem treinar (``inflate_rd``), como um período vazio por dia.
* ``choose_puzzle``: revisões vencidas primeiro (errados voltam após 1, 3 e 7 dias); depois o
  exercício não resolvido de rating mais próximo do seu, preferindo a janela de ±150.
* ``record_attempt``: aplica tudo isso a um banco (``ProgressStore``, bloco "táticas"). Só a 1ª
  tentativa de cada exercício mexe nos ratings (repetir um exercício conhecido não "fabrica" pontos);
  a fila de revisão muda na 1ª tentativa e quando uma revisão vencida é feita.
"""

from __future__ import annotations

import math
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, TypeVar

TACTICS_NAME = "Você (táticas)"  # nome do seu rating de táticas na tabela de ratings
GLICKO_SCALE = 173.7178  # 400 / ln(10)
DEFAULT_RATING = 1500.0
DEFAULT_RD = 350.0
DEFAULT_VOL = 0.06
PUZZLE_VOL = 0.06
TAU = 0.5  # restrição da variação da volatilidade (Glickman sugere 0,3–1,2)
MIN_RD = 45.0
MIN_PUZZLE_RD = 60.0
MAX_RD = 350.0
DAY_S = 86_400.0
REVIEW_DAYS = (1, 3, 7)  # errou: volta em 1 dia; acertou a revisão: 3 dias; de novo: 7 dias
WINDOW = 150.0
HINT_SCORE = 0.5


@dataclass(frozen=True)
class Glicko:
    rating: float = DEFAULT_RATING
    rd: float = DEFAULT_RD
    vol: float = DEFAULT_VOL


def _g(phi: float) -> float:
    return 1.0 / math.sqrt(1.0 + 3.0 * phi * phi / (math.pi * math.pi))


def _e(mu: float, mu_j: float, phi_j: float) -> float:
    return 1.0 / (1.0 + math.exp(-_g(phi_j) * (mu - mu_j)))


def expected_score(player: Glicko, opponent: Glicko) -> float:
    """Probabilidade de ``player`` vencer ``opponent`` (modelo Glicko-2)."""
    mu = (player.rating - DEFAULT_RATING) / GLICKO_SCALE
    mu_j = (opponent.rating - DEFAULT_RATING) / GLICKO_SCALE
    return _e(mu, mu_j, opponent.rd / GLICKO_SCALE)


def _new_volatility(sigma: float, phi: float, v: float, delta: float, tau: float, eps: float) -> float:
    """Passo 5 de Glickman (2013): raiz de f(x) pelo método de Illinois (regula falsi)."""
    a = math.log(sigma * sigma)

    def f(x: float) -> float:
        ex = math.exp(x)
        num = ex * (delta * delta - phi * phi - v - ex)
        den = 2.0 * (phi * phi + v + ex) ** 2
        return num / den - (x - a) / (tau * tau)

    big_a = a
    if delta * delta > phi * phi + v:
        big_b = math.log(delta * delta - phi * phi - v)
    else:
        k = 1
        while f(a - k * tau) < 0:
            k += 1
        big_b = a - k * tau
    f_a, f_b = f(big_a), f(big_b)
    for _ in range(100):
        if abs(big_b - big_a) <= eps:
            break
        big_c = big_a + (big_a - big_b) * f_a / (f_b - f_a)
        f_c = f(big_c)
        if f_c * f_b <= 0:
            big_a, f_a = big_b, f_b
        else:
            f_a /= 2.0
        big_b, f_b = big_c, f_c
    return math.exp(big_a / 2.0)


def glicko2_update(
    player: Glicko, results: Sequence[tuple[Glicko, float]], tau: float = TAU, eps: float = 1e-6
) -> Glicko:
    """Novo rating de ``player`` após um período com ``results`` = [(adversário, score 0..1)].

    Sem partidas no período, só o RD cresce (passo 6 do algoritmo).
    """
    mu = (player.rating - DEFAULT_RATING) / GLICKO_SCALE
    phi = player.rd / GLICKO_SCALE
    if not results:
        phi_star = math.sqrt(phi * phi + player.vol * player.vol)
        return Glicko(player.rating, phi_star * GLICKO_SCALE, player.vol)
    inv_v = 0.0
    acc = 0.0
    for opp, score in results:
        mu_j = (opp.rating - DEFAULT_RATING) / GLICKO_SCALE
        phi_j = opp.rd / GLICKO_SCALE
        g = _g(phi_j)
        e = _e(mu, mu_j, phi_j)
        inv_v += g * g * e * (1.0 - e)
        acc += g * (score - e)
    v = 1.0 / inv_v
    delta = v * acc
    sigma = _new_volatility(player.vol, phi, v, delta, tau, eps)
    phi_star = math.sqrt(phi * phi + sigma * sigma)
    phi_new = 1.0 / math.sqrt(1.0 / (phi_star * phi_star) + 1.0 / v)
    mu_new = mu + phi_new * phi_new * acc
    return Glicko(mu_new * GLICKO_SCALE + DEFAULT_RATING, phi_new * GLICKO_SCALE, sigma)


def inflate_rd(state: Glicko, idle_days: float) -> Glicko:
    """RD depois de ``idle_days`` dias sem exercícios (um período vazio por dia, teto ``MAX_RD``)."""
    if idle_days <= 0:
        return state
    phi = state.rd / GLICKO_SCALE
    phi = math.sqrt(phi * phi + idle_days * state.vol * state.vol)
    return Glicko(state.rating, min(MAX_RD, phi * GLICKO_SCALE), state.vol)


def attempt_score(solved: bool, hint: bool) -> float:
    """1 = resolveu sozinho; 0,5 = resolveu depois de pedir dica; 0 = errou ou viu a solução."""
    if not solved:
        return 0.0
    return HINT_SCORE if hint else 1.0


@dataclass(frozen=True)
class RatedAttempt:
    user_before: Glicko
    user_after: Glicko
    puzzle_before: Glicko
    puzzle_after: Glicko
    score: float

    @property
    def delta(self) -> float:
        return self.user_after.rating - self.user_before.rating


def rate_attempt(user: Glicko, puzzle: Glicko, score: float) -> RatedAttempt:
    """Atualiza você e o exercício (cada um contra o outro, num período só)."""
    new_user = glicko2_update(user, [(puzzle, score)])
    new_user = Glicko(new_user.rating, max(MIN_RD, min(MAX_RD, new_user.rd)), new_user.vol)
    pz = Glicko(puzzle.rating, puzzle.rd, PUZZLE_VOL)
    new_pz = glicko2_update(pz, [(user, 1.0 - score)])
    new_pz = Glicko(new_pz.rating, max(MIN_PUZZLE_RD, min(MAX_RD, new_pz.rd)), PUZZLE_VOL)
    return RatedAttempt(user, new_user, puzzle, new_pz, score)


# ------------------------------------------------------------------ revisões espaçadas
@dataclass(frozen=True)
class ReviewState:
    stage: int  # índice em REVIEW_DAYS do intervalo que levou a ``due``
    due: float  # instante (epoch s) a partir do qual o exercício volta


def schedule_review(state: ReviewState | None, solved: bool, now: float) -> ReviewState | None:
    """Próxima revisão depois de uma tentativa. ``None`` = sem revisão pendente.

    Errou (em qualquer momento) → volta em 1 dia. Acertou uma revisão → próximo intervalo
    (3 e depois 7 dias); acertou a de 7 dias → sai da fila. Acertou de primeira → nunca entra.
    """
    if not solved:
        return ReviewState(0, now + REVIEW_DAYS[0] * DAY_S)
    if state is None:
        return None
    nxt = state.stage + 1
    if nxt >= len(REVIEW_DAYS):
        return None
    return ReviewState(nxt, now + REVIEW_DAYS[nxt] * DAY_S)


class RatedPuzzle(Protocol):
    @property
    def id(self) -> int: ...

    @property
    def rating(self) -> float: ...

    @property
    def solved(self) -> bool: ...


P = TypeVar("P", bound=RatedPuzzle)


def choose_puzzle(
    puzzles: Sequence[P],
    user_rating: float,
    reviews: Mapping[int, ReviewState],
    now: float,
    window: float = WINDOW,
    exclude: Collection[int] = (),
) -> P | None:
    """Próximo exercício (ou ``None`` se nada estiver pendente).

    1. revisões vencidas (``due <= now``), a mais antiga primeiro;
    2. não resolvidos e fora da fila de revisão: o de rating mais próximo do seu dentro de
       ±``window``; se nenhum estiver na janela, o mais próximo de todos. Empate: menor id.
    """
    cands = [p for p in puzzles if p.id not in exclude]
    due = [p for p in cands if p.id in reviews and reviews[p.id].due <= now]
    if due:
        return min(due, key=lambda p: (reviews[p.id].due, p.id))
    fresh = [p for p in cands if not p.solved and p.id not in reviews]
    if not fresh:
        return None
    near = [p for p in fresh if abs(p.rating - user_rating) <= window]
    pool = near or fresh
    return min(pool, key=lambda p: (abs(p.rating - user_rating), p.id))


# ------------------------------------------------------------------ persistência
class TacticsStore(Protocol):
    """O que ``record_attempt`` precisa do banco (``ProgressStore`` implementa)."""

    def tactics_player(self, name: str) -> tuple[float, float, float, float, int] | None: ...

    def puzzle_state(self, puzzle_id: int) -> tuple[float, float, int, bool] | None: ...

    def puzzle_reviews(self) -> dict[int, tuple[int, float]]: ...

    def save_puzzle_attempt(
        self,
        puzzle_id: int,
        solved: bool,
        score: float,
        now: float,
        *,
        player: tuple[str, float, float, float] | None = None,
        puzzle_rating: tuple[float, float] | None = None,
        set_review: bool = False,
        review: tuple[int, float] | None = None,
    ) -> None: ...


@dataclass(frozen=True)
class AttemptOutcome:
    score: float
    rated: bool  # False = repetição/revisão: os ratings não mudam
    rating: RatedAttempt | None
    review: ReviewState | None  # revisão pendente depois desta tentativa (None = fora da fila)

    @property
    def delta(self) -> float:
        return self.rating.delta if self.rating is not None else 0.0


def user_rating(store: TacticsStore, now: float | None = None) -> Glicko:
    """Seu rating de táticas, com o RD já inflado pelos dias sem treinar."""
    row = store.tactics_player(TACTICS_NAME)
    if row is None:
        return Glicko()
    rating, rd, vol, updated, _n = row
    now = time.time() if now is None else now
    return inflate_rd(Glicko(rating, rd, vol), (now - updated) / DAY_S)


def pending_reviews(store: TacticsStore) -> dict[int, ReviewState]:
    return {pid: ReviewState(stage, due) for pid, (stage, due) in store.puzzle_reviews().items()}


def record_attempt(
    store: TacticsStore, puzzle_id: int, solved: bool, hint: bool = False, now: float | None = None
) -> AttemptOutcome:
    """Registra o resultado de um exercício (``solved`` = chegou ao fim da solução)."""
    now = time.time() if now is None else now
    state = store.puzzle_state(puzzle_id)
    if state is None:
        raise KeyError(puzzle_id)
    p_rating, p_rd, attempts, _solved = state
    score = attempt_score(solved, hint)
    pending = pending_reviews(store).get(puzzle_id)
    rated = attempts == 0
    due_review = pending is not None and pending.due <= now
    result: RatedAttempt | None = None
    player: tuple[str, float, float, float] | None = None
    pz: tuple[float, float] | None = None
    if rated:
        result = rate_attempt(user_rating(store, now), Glicko(p_rating, p_rd, PUZZLE_VOL), score)
        u = result.user_after
        player = (TACTICS_NAME, u.rating, u.rd, u.vol)
        pz = (result.puzzle_after.rating, result.puzzle_after.rd)
    review = pending
    set_review = rated or due_review
    if set_review:
        # com dica conta como erro para a fila: o exercício volta amanhã
        review = schedule_review(pending if due_review else None, score == 1.0, now)
    store.save_puzzle_attempt(
        puzzle_id,
        solved,
        score,
        now,
        player=player,
        puzzle_rating=pz,
        set_review=set_review,
        review=(review.stage, review.due) if review is not None else None,
    )
    return AttemptOutcome(score, rated, result, review)
