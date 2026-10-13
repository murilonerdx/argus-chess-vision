"""Executor padrão: análise apenas. Nunca age."""

from __future__ import annotations

from argus.execution.base import ExecutionRequest, ExecutionResult, ExecutionStatus


class NoOpExecutor:
    name = "no-op"
    acts_on_screen = False

    def execute(self, request: ExecutionRequest, current_position_id: str | None) -> ExecutionResult:
        return ExecutionResult(
            ExecutionStatus.NOT_SUPPORTED, request.move_id, ("modo somente análise: execução desabilitada",)
        )

    def cancel(self) -> None:
        pass
