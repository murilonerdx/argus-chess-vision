"""Contrato ``ActionExecutor``: separação estrita entre recomendar e executar."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import chess


class ExecutionStatus(enum.StrEnum):
    EXECUTED = "executed"
    ALREADY_EXECUTED = "already-executed"  # idempotência por move_id
    BLOCKED = "blocked"  # trava de segurança
    FAILED = "failed"
    NOT_SUPPORTED = "not-supported"  # NoOpExecutor


@dataclass(frozen=True)
class ExecutionRequest:
    move: chess.Move
    position_id: str
    fen: str
    observation_confidence: float
    agent_color: chess.Color

    @property
    def move_id(self) -> str:
        return f"{self.position_id}:{self.move.uci()}"


@dataclass(frozen=True)
class ExecutionResult:
    status: ExecutionStatus
    move_id: str
    reasons: tuple[str, ...] = ()
    latency_ms: float = 0.0


@runtime_checkable
class ActionExecutor(Protocol):
    name: str
    #: True somente para executores que agem em alvos pertencentes ao próprio aplicativo.
    acts_on_screen: bool

    def execute(self, request: ExecutionRequest, current_position_id: str | None) -> ExecutionResult: ...
    def cancel(self) -> None: ...
