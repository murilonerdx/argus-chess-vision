"""Planos de jogo: uma sequência de lances a partir de uma posição, acompanhada na partida real.

``PlanTracker.update`` compara a partida com o plano e diz se ele está sendo seguido, se o
adversário saiu dele (contra-jogada), se você saiu, ou se foi concluído. ``verdict`` compara a
avaliação atual com o "valor prometido" do plano para responder: o plano ainda vale?
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field

import chess

from argus.chess.coach import MATE_CP


@dataclass(frozen=True)
class Plan:
    start_fen: str
    moves_uci: tuple[str, ...]
    my_color: chess.Color | None  # None = sem lado (analisar a linha inteira)
    label: str = ""
    promised_cp: int | None = None  # avaliação (perspectiva de my_color) que o plano prometia
    source: str = "monitor"  # "monitor" (opção escolhida) | "planejador"

    @property
    def start_key(self) -> str:
        return chess.Board(self.start_fen).epd()

    def san_list(self) -> list[str]:
        b = chess.Board(self.start_fen)
        out: list[str] = []
        for u in self.moves_uci:
            mv = chess.Move.from_uci(u)
            if mv not in b.legal_moves:
                break
            out.append(b.san(mv))
            b.push(mv)
        return out


class PlanStatus(enum.StrEnum):
    WAITING = "aguardando a posição do plano"
    FOLLOWING = "seguindo o plano"
    COMPLETED = "plano concluído"
    OPPONENT_DEVIATED = "o adversário saiu do plano (contra-jogada)"
    I_DEVIATED = "você saiu do plano"
    LINE_CHANGED = "a partida saiu da linha planejada"


@dataclass(frozen=True)
class PlanProgress:
    status: PlanStatus
    start_ply: int | None = None  # ply da partida em que a posição inicial do plano ocorreu
    matched: int = 0  # lances do plano já jogados
    deviation_ply: int | None = None  # ply (1-based) do lance que saiu do plano
    deviation_san: str | None = None
    expected_san: str | None = None  # o que o plano previa naquele lance / o próximo do plano
    remaining: tuple[str, ...] = field(default_factory=tuple)

    def text(self) -> str:
        if self.status == PlanStatus.WAITING:
            return self.status.value
        if self.status in (PlanStatus.OPPONENT_DEVIATED, PlanStatus.I_DEVIATED, PlanStatus.LINE_CHANGED):
            return f"{self.status.value}: jogou {self.deviation_san} em vez de {self.expected_san}"
        if self.status == PlanStatus.COMPLETED:
            return f"{self.status.value} ({self.matched} lances)"
        nxt = f" — próximo: {self.expected_san}" if self.expected_san else ""
        return f"{self.status.value} ({self.matched}/{self.matched + len(self.remaining)}){nxt}"


class PlanTracker:
    def __init__(self, plan: Plan) -> None:
        self.plan = plan
        self._key = plan.start_key

    def update(self, board: chess.Board) -> PlanProgress:
        """``board``: partida acompanhada (com ``move_stack``)."""
        moves = list(board.move_stack)
        replay = board.root()
        starts: list[int] = []
        if replay.epd() == self._key:
            starts.append(0)
        for i, mv in enumerate(moves):
            replay.push(mv)
            if replay.epd() == self._key:
                starts.append(i + 1)
        if not starts:
            return PlanProgress(PlanStatus.WAITING)
        best_start, best_match = starts[-1], -1
        for s in starts:
            m = 0
            while (
                m < len(self.plan.moves_uci)
                and s + m < len(moves)
                and moves[s + m].uci() == self.plan.moves_uci[m]
            ):
                m += 1
            if m >= best_match:
                best_start, best_match = s, m
        s, m = best_start, best_match
        sans = self.plan.san_list()
        if m == len(self.plan.moves_uci):
            return PlanProgress(PlanStatus.COMPLETED, s, m)
        if s + m == len(moves):
            return PlanProgress(
                PlanStatus.FOLLOWING,
                s,
                m,
                expected_san=sans[m] if m < len(sans) else None,
                remaining=tuple(sans[m:]),
            )
        # alguém jogou um lance diferente do plano no ply s+m+1
        dev_board = board.root()
        for mv in moves[: s + m]:
            dev_board.push(mv)
        mover = dev_board.turn
        dev_san = dev_board.san(moves[s + m])
        if self.plan.my_color is None:
            status = PlanStatus.LINE_CHANGED
        elif mover == self.plan.my_color:
            status = PlanStatus.I_DEVIATED
        else:
            status = PlanStatus.OPPONENT_DEVIATED
        return PlanProgress(
            status,
            s,
            m,
            deviation_ply=s + m + 1,
            deviation_san=dev_san,
            expected_san=sans[m] if m < len(sans) else None,
            remaining=tuple(sans[m:]),
        )


class Verdict(enum.StrEnum):
    HOLDS = "o plano ainda vale"
    WEAKER = "o plano perdeu força"
    REFUTED = "o plano foi contrariado"
    BETTER = "melhor do que o plano previa"
    UNKNOWN = "sem avaliação suficiente"


def verdict(current_cp: int | None, promised_cp: int | None) -> tuple[Verdict, int | None]:
    """Compara a avaliação atual (sua perspectiva) com a prometida. Devolve (veredito, diferença)."""
    if current_cp is None or promised_cp is None:
        return Verdict.UNKNOWN, None
    cap = MATE_CP - 1000
    cur = max(-cap, min(cap, current_cp))
    pro = max(-cap, min(cap, promised_cp))
    diff = cur - pro
    if diff >= 100:
        return Verdict.BETTER, diff
    if diff >= -50:
        return Verdict.HOLDS, diff
    if diff >= -150:
        return Verdict.WEAKER, diff
    return Verdict.REFUTED, diff
