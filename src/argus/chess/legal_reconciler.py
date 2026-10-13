"""Reconciliação de observações visuais com sucessores legais de um ``chess.Board`` confiável.

Regra fundamental (spec §5): dado um estado prévio confiável, gera-se cada sucessor
legal (profundidade 1 e, se necessário, 2 para lances perdidos) e escolhe-se aquele cuja
colocação melhor explica as probabilidades por casa. Captura, roque, en passant e
promoção saem naturalmente do gerador de lances do python-chess. Nada é aceito sem
margem sobre o segundo melhor candidato; sem margem -> "incerto" (nunca adivinhar).
"""

from __future__ import annotations

import enum
import math
from dataclasses import dataclass

import chess
import numpy as np

from argus.domain.types import PIECE_LABELS

_LABEL_INDEX = {c: i for i, c in enumerate(PIECE_LABELS)}
_EPS = 1e-6


class ReconcileKind(enum.StrEnum):
    UNCHANGED = "unchanged"
    MOVES = "moves"  # 1 ou 2 lances legais explicam a observação
    UNCERTAIN = "uncertain"  # candidatos próximos demais ou observação de baixa qualidade
    NO_MATCH = "no_match"  # nenhuma sequência legal (até profundidade 2) explica a imagem


@dataclass(frozen=True)
class ReconcileResult:
    kind: ReconcileKind
    moves: tuple[chess.Move, ...]
    cost: float  # -log verossimilhança relativa ao argmax (0 = explica perfeitamente)
    margin: float  # diferença de custo para o segundo melhor candidato
    detail: str = ""


def board_label_indices(board: chess.Board) -> np.ndarray:
    """[64] índices de classe na ordem a1..h8."""
    out = np.zeros(64, dtype=np.int64)
    for sq, piece in board.piece_map().items():
        out[sq] = _LABEL_INDEX[piece.symbol()]
    return out


@dataclass(frozen=True)
class ReconcilerConfig:
    accept_cost: float = 4.0  # nats: custo máximo para aceitar o candidato
    min_margin: float = 3.0  # nats: vantagem mínima sobre o 2º candidato
    max_depth: int = 2


class LegalReconciler:
    def __init__(self, config: ReconcilerConfig | None = None) -> None:
        self.config = config or ReconcilerConfig()

    @staticmethod
    def _costs(logp: np.ndarray, best_ll: float, labels: np.ndarray) -> np.ndarray:
        """labels [N,64] -> custo [N] = ll(argmax) - ll(candidato)."""
        ll = logp[np.arange(64)[None, :], labels].sum(axis=1)
        return np.asarray(best_ll - ll)

    def reconcile(self, board: chess.Board, probs: np.ndarray) -> ReconcileResult:
        """``probs`` [64,13] em ordem canônica a1..h8."""
        cfg = self.config
        logp = np.log(np.clip(probs.astype(np.float64), _EPS, 1.0))
        best_ll = float(logp.max(axis=1).sum())

        seqs: list[tuple[chess.Move, ...]] = [()]
        labels = [board_label_indices(board)]
        for m in board.legal_moves:
            board.push(m)
            seqs.append((m,))
            labels.append(board_label_indices(board))
            board.pop()
        costs = self._costs(logp, best_ll, np.stack(labels))
        result = self._decide(seqs, costs)
        if result.kind != ReconcileKind.NO_MATCH or cfg.max_depth < 2:
            return result

        # Profundidade 2: dois meios-lances perdidos (ex.: lance + resposta rápida).
        seqs2: list[tuple[chess.Move, ...]] = []
        labels2: list[np.ndarray] = []
        for m1 in list(board.legal_moves):
            board.push(m1)
            for m2 in board.legal_moves:
                board.push(m2)
                seqs2.append((m1, m2))
                labels2.append(board_label_indices(board))
                board.pop()
            board.pop()
        if not seqs2:
            return result
        costs2 = self._costs(logp, best_ll, np.stack(labels2))
        all_seqs = seqs + seqs2
        all_costs = np.concatenate([costs, costs2])
        r2 = self._decide(all_seqs, all_costs)
        return r2 if r2.kind != ReconcileKind.NO_MATCH else result

    def _decide(self, seqs: list[tuple[chess.Move, ...]], costs: np.ndarray) -> ReconcileResult:
        cfg = self.config
        order = np.argsort(costs, kind="stable")
        best = int(order[0])
        best_cost = float(costs[best])
        second_cost = float(costs[order[1]]) if len(order) > 1 else math.inf
        margin = second_cost - best_cost
        if best_cost > cfg.accept_cost:
            return ReconcileResult(
                ReconcileKind.NO_MATCH,
                (),
                best_cost,
                margin,
                f"melhor custo {best_cost:.1f} > {cfg.accept_cost}",
            )
        if margin < cfg.min_margin:
            return ReconcileResult(
                ReconcileKind.UNCERTAIN, seqs[best], best_cost, margin, f"margem {margin:.2f} insuficiente"
            )
        kind = ReconcileKind.UNCHANGED if not seqs[best] else ReconcileKind.MOVES
        return ReconcileResult(kind, seqs[best], best_cost, margin)
