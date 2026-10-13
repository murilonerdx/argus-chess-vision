"""Travas de segurança avaliadas ANTES de qualquer execução local.

Bloqueia: alvo não autorizado, posição desatualizada (``position_id`` velho), turno
errado, baixa confiança visual, metadados não verificados, lance ilegal, partida
encerrada, sistema pausado/parado e repetição do mesmo ``move_id``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import chess

from argus.execution.base import ExecutionRequest


@dataclass(frozen=True)
class SafetyConfig:
    min_observation_confidence: float = 0.7
    require_verified_metadata: bool = True


class SafetyGuard:
    def __init__(self, config: SafetyConfig | None = None) -> None:
        self.config = config or SafetyConfig()
        self._executed: set[str] = set()
        self._lock = threading.Lock()
        self._armed = threading.Event()  # desarmado = nada executa (pausa/parada)

    def arm(self) -> None:
        self._armed.set()

    def disarm(self) -> None:
        self._armed.clear()

    @property
    def armed(self) -> bool:
        return self._armed.is_set()

    def was_executed(self, move_id: str) -> bool:
        with self._lock:
            return move_id in self._executed

    def mark_executed(self, move_id: str) -> None:
        with self._lock:
            self._executed.add(move_id)

    def check(
        self,
        request: ExecutionRequest,
        current_position_id: str | None,
        target_authorized: bool,
        metadata_verified: bool,
    ) -> list[str]:
        reasons: list[str] = []
        if not self._armed.is_set():
            reasons.append("executor desarmado (pausado/parado)")
        if not target_authorized:
            reasons.append("alvo não autorizado: autoplay só no laboratório local do ARGUS")
        if current_position_id is None or request.position_id != current_position_id:
            reasons.append("position_id desatualizado")
        if request.observation_confidence < self.config.min_observation_confidence:
            reasons.append(f"confiança visual baixa ({request.observation_confidence:.2f})")
        if self.config.require_verified_metadata and not metadata_verified:
            reasons.append("metadados da posição não verificados")
        try:
            board = chess.Board(request.fen)
        except ValueError:
            reasons.append("FEN inválido")
            return reasons
        if board.is_game_over():
            reasons.append("partida encerrada")
        if board.turn != request.agent_color:
            reasons.append("não é a vez do agente")
        if request.move not in board.legal_moves:
            reasons.append(f"lance ilegal {request.move.uci()}")
        return reasons
