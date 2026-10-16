"""Repetição espaçada SM-2 (SuperMemo 2, Woźniak) para os cartões do repertório.

Um cartão é uma posição do repertório em que é a SUA vez, com o lance preparado. A nota vai de
0 a 5 (o treinador usa 5 = acerto de primeira, 3 = acerto após dica, 1 = erro):

* nota ≥ 3: repetições + 1; intervalo 1 dia, depois 6 dias, depois ``⌈intervalo × facilidade⌉``;
* nota < 3: repetições voltam a 0 e o intervalo a 1 dia (um **lapso** se o cartão estava aprendido,
  isto é, com repetições ≥ 1 — errar de novo antes de reaprender não conta outro; com 4 lapsos ou
  mais o cartão é uma "sanguessuga");
* facilidade ``EF ← EF + 0,1 − (5 − q)(0,08 + (5 − q)·0,02)``, nunca abaixo de 1,3.

O tempo é sempre passado explicitamente (``now``, segundos desde a época) para que os testes
possam injetar datas. "Vencido" é por dia do calendário local (como no Anki): um cartão que vence
hoje às 18 h já aparece de manhã. O vencimento soma dias do calendário (a mesma hora, N dias
depois), não N × 24 h, então o horário de verão não muda o dia. Ver
``docs/decisions/0014-opening-repertoire-spaced-repetition.md``.
"""

from __future__ import annotations

import datetime as _dt
import math
from collections.abc import Iterable
from dataclasses import dataclass, replace

DAY = 86_400.0
DEFAULT_EASE = 2.5
MIN_EASE = 1.3
LEECH_LAPSES = 4  # "sanguessuga": esquecido 4 vezes ou mais
MATURE_DAYS = 21.0  # intervalo a partir do qual o cartão é considerado maduro

GRADE_FIRST_TRY = 5
GRADE_AFTER_HINT = 3
GRADE_WRONG = 1


def day_start(now: float) -> float:
    """Meia-noite (hora local) do dia de ``now``."""
    d = _dt.datetime.fromtimestamp(now).date()
    return _dt.datetime.combine(d, _dt.time()).timestamp()


def day_end(now: float) -> float:
    """Meia-noite (hora local) do dia SEGUINTE a ``now`` (fim exclusivo do dia)."""
    d = _dt.datetime.fromtimestamp(now).date() + _dt.timedelta(days=1)
    return _dt.datetime.combine(d, _dt.time()).timestamp()


def add_days(now: float, days: float) -> float:
    """``now`` mais ``days`` dias do CALENDÁRIO local (mesma hora do relógio): num dia de 23 h ou
    25 h (horário de verão) o vencimento continua caindo no dia certo."""
    whole = math.floor(days)
    t = _dt.datetime.fromtimestamp(now)
    later = _dt.datetime.combine(t.date() + _dt.timedelta(days=whole), t.time())
    return later.timestamp() + (days - whole) * DAY


@dataclass(frozen=True)
class Card:
    key: str  # EPD da posição (transposições compartilham o cartão)
    move_uci: str  # o lance preparado
    ease: float = DEFAULT_EASE
    interval: float = 0.0  # dias
    due: float = 0.0  # instante (época) em que vence
    reps: int = 0  # acertos seguidos desde o último lapso
    lapses: int = 0
    last_review: float | None = None
    first_review: float | None = None
    created: float = 0.0

    @property
    def is_new(self) -> bool:
        """Nunca revisado."""
        return self.first_review is None

    @property
    def leech(self) -> bool:
        return self.lapses >= LEECH_LAPSES

    @property
    def mature(self) -> bool:
        return self.interval >= MATURE_DAYS

    def is_due(self, now: float) -> bool:
        """Vence hoje ou já venceu (dia do calendário local)."""
        return self.due < day_end(now)

    def days_until_due(self, now: float) -> int:
        """0 = vence hoje (ou atrasado); 1 = amanhã, ..."""
        if self.is_due(now):
            return 0
        return max(1, round((day_start(self.due) - day_start(now)) / DAY))

    def grade(self, quality: int, now: float) -> Card:
        """O cartão depois de uma revisão com nota ``quality`` (0–5) em ``now`` (ver ``sm2``)."""
        return sm2(self, quality, now)


def new_card(key: str, move_uci: str, now: float) -> Card:
    """Cartão novo: vence imediatamente (entra na fila de lances novos)."""
    return Card(key, move_uci, due=now, created=now)


def due(cards: Iterable[Card], now: float) -> list[Card]:
    """Cartões vencidos até o fim do dia de ``now``: o mais atrasado primeiro."""
    return sorted((c for c in cards if c.is_due(now)), key=lambda c: (c.due, c.key))


def sm2(card: Card, quality: int, now: float) -> Card:
    """Aplica uma revisão com nota ``quality`` (0–5) em ``now`` e devolve o cartão atualizado.

    Variante "de livro-texto" (a mesma das descrições usuais do SM-2): o intervalo novo usa a
    facilidade ANTERIOR à revisão e a facilidade é atualizada em toda nota, inclusive < 3. Lapso só
    quando o cartão estava aprendido (``reps`` ≥ 1), como no Anki: um cartão novo ou ainda não
    reaprendido que erra de novo não soma outro."""
    q = max(0, min(5, int(quality)))
    if q >= 3:
        reps = card.reps + 1
        if reps == 1:
            interval = 1.0
        elif reps == 2:
            interval = 6.0
        else:
            # SuperMemo: "se o intervalo for fracionário, arredonde para cima"
            interval = float(math.ceil(card.interval * card.ease))
        lapses = card.lapses
    else:
        reps = 0
        interval = 1.0
        lapses = card.lapses + (1 if card.reps > 0 else 0)
    ease = max(MIN_EASE, card.ease + 0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    return replace(
        card,
        ease=round(ease, 4),
        interval=interval,
        due=add_days(now, interval),
        reps=reps,
        lapses=lapses,
        last_review=now,
        first_review=card.first_review if card.first_review is not None else now,
    )
