"""Modelo do tabuleiro do laboratório local (sem Qt).

``SandboxGame`` mantém a partida da sandbox (o "site" de testes do próprio aplicativo).
``SandboxBoardModel`` implementa a interação clique-clique com seleção e escolha de
promoção — a MESMA lógica usada pelo widget Qt (cliques do usuário ou sintéticos do
executor) e pelo alvo headless dos testes.

O agente NÃO lê este estado para decidir: ele observa os pixels renderizados, como em
qualquer tela. Este estado é a verdade de referência para medir acertos.
"""

from __future__ import annotations

import enum
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import chess
import chess.pgn

from argus.domain.types import Orientation
from argus.sandbox.clock import ChessClock

PROMOTION_CHOICES = (chess.QUEEN, chess.KNIGHT, chess.ROOK, chess.BISHOP)


class OpponentKind(enum.StrEnum):
    STOCKFISH = "stockfish"
    HUMAN = "human"


@dataclass
class SandboxStats:
    games_started: int = 0
    games_finished: int = 0
    agent_wins: int = 0
    agent_losses: int = 0
    draws: int = 0
    agent_moves: int = 0
    rejected_actions: int = 0  # ações bloqueadas pela sandbox (ilegais, turno errado)
    results: list[str] = field(default_factory=list)


class SandboxGame:
    def __init__(self, agent_color: chess.Color = chess.WHITE) -> None:
        self._lock = threading.RLock()
        self.board = chess.Board()
        self.agent_color = agent_color
        self.stats = SandboxStats()
        self.history: list[chess.pgn.Game] = []
        self._listeners: list[Callable[[], None]] = []
        # (tabuleiro final, cor do agente) — chamado na thread que fez o último lance
        self._finish_listeners: list[Callable[[chess.Board, chess.Color], None]] = []
        self.last_move: chess.Move | None = None
        self.version = 0
        self.started_at = time.time()
        self.stats.games_started = 1
        self.start_board = chess.Board()
        self.clock: ChessClock | None = None
        self.flag: chess.Color | None = None  # quem perdeu por tempo

    def add_listener(self, fn: Callable[[], None]) -> None:
        self._listeners.append(fn)

    def add_finish_listener(self, fn: Callable[[chess.Board, chess.Color], None]) -> None:
        self._finish_listeners.append(fn)

    def _changed(self) -> None:
        self.version += 1
        for fn in list(self._listeners):
            fn()

    def snapshot(self) -> tuple[chess.Board, chess.Move | None, int]:
        with self._lock:
            return self.board.copy(), self.last_move, self.version

    def new_game(
        self,
        agent_color: chess.Color | None = None,
        start: chess.Board | None = None,
        time_control: tuple[float, float] | None = None,
    ) -> None:
        with self._lock:
            if agent_color is not None:
                self.agent_color = agent_color
            if start is not None:
                self.start_board = start.copy(stack=False)
            self.board = self.start_board.copy(stack=False)
            self.last_move = None
            self.flag = None
            self.clock = ChessClock(*time_control) if time_control is not None else None
            self.stats.games_started += 1
            self.started_at = time.time()
        self._changed()

    def remaining(self, color: chess.Color) -> float | None:
        clock = self.clock
        return clock.remaining(color) if clock is not None else None

    def check_flag(self) -> bool:
        """Verifica queda de bandeira (chamar periodicamente). True se a partida acabou agora."""
        with self._lock:
            clock = self.clock
            if clock is None or self.flag is not None or self.board.is_game_over(claim_draw=True):
                return False
            if not self.board.move_stack:
                return False  # o relógio só corre depois do 1º lance
            flagged = clock.flagged()
            if flagged is None:
                return False
            self.flag = flagged
            clock.stop()
            self._finish()
        self._changed()
        return True

    def load(self, board: chess.Board) -> None:
        """Coloca uma posição arbitrária (com seus lances), usada pelo Planejador."""
        with self._lock:
            self.board = board.copy()
            self.last_move = self.board.peek() if self.board.move_stack else None
        self._changed()

    def undo(self) -> chess.Move | None:
        """Desfaz o último lance (Planejador). Devolve o lance desfeito ou None."""
        with self._lock:
            if not self.board.move_stack:
                return None
            mv = self.board.pop()
            self.last_move = self.board.peek() if self.board.move_stack else None
        self._changed()
        return mv

    def push(self, move: chess.Move, by_agent: bool) -> bool:
        """Aplica um lance se legal. Devolve False (e contabiliza) se rejeitado."""
        with self._lock:
            if move not in self.board.legal_moves:
                self.stats.rejected_actions += 1
                return False
            mover = self.board.turn
            self.board.push(move)
            self.last_move = move
            if self.clock is not None:
                self.clock.switch(mover)
            if by_agent:
                self.stats.agent_moves += 1
            if self.board.is_game_over(claim_draw=True):
                self._finish()
        self._changed()
        return True

    def outcome(self) -> tuple[str, chess.Color | None]:
        """(resultado, vencedor) incluindo derrota por tempo."""
        if self.flag is not None:
            winner = not self.flag
            if not self.board.has_insufficient_material(winner):
                return ("1-0" if winner == chess.WHITE else "0-1"), winner
            return "1/2-1/2", None
        outcome = self.board.outcome(claim_draw=True)
        if outcome is None:
            return "*", None
        return outcome.result(), outcome.winner

    def _finish(self) -> None:
        if self.clock is not None:
            self.clock.stop()
        result, winner = self.outcome()
        self.stats.games_finished += 1
        self.stats.results.append(result)
        if winner is None:
            self.stats.draws += 1
        elif winner == self.agent_color:
            self.stats.agent_wins += 1
        else:
            self.stats.agent_losses += 1
        game = chess.pgn.Game.from_board(self.board)
        game.headers["Event"] = "ARGUS laboratório local"
        game.headers["White"] = "ARGUS agente" if self.agent_color == chess.WHITE else "Adversário"
        game.headers["Black"] = "ARGUS agente" if self.agent_color == chess.BLACK else "Adversário"
        game.headers["Result"] = result
        if self.flag is not None:
            game.headers["Termination"] = "time forfeit"
        self.history.append(game)
        for fn in list(self._finish_listeners):
            fn(self.board.copy(), self.agent_color)

    @property
    def is_over(self) -> bool:
        with self._lock:
            return self.flag is not None or self.board.is_game_over(claim_draw=True)


class ClickOutcome(enum.StrEnum):
    SELECTED = "selected"
    DESELECTED = "deselected"
    MOVED = "moved"
    PROMOTION_PENDING = "promotion-pending"
    REJECTED = "rejected"
    IGNORED = "ignored"


class SandboxBoardModel:
    """Interação clique-clique sobre ``SandboxGame``. ``controls`` = cores que podem clicar."""

    def __init__(self, game: SandboxGame, orientation: Orientation = Orientation.WHITE_BOTTOM) -> None:
        self.game = game
        self.orientation = orientation
        self.selected: int | None = None
        self.promotion: tuple[int, int] | None = None  # (from, to) aguardando escolha
        self.controls: set[chess.Color] = {chess.WHITE, chess.BLACK}
        self.agent_controlled: chess.Color | None = None  # cor movida pelo executor do agente

    def promotion_squares(self) -> list[tuple[int, chess.PieceType]]:
        """Casas onde o seletor de promoção é desenhado (coluna da casa de destino)."""
        if self.promotion is None:
            return []
        return self.promotion_squares_for(*self.promotion)

    def click(self, square: int, by_agent: bool = False) -> ClickOutcome:
        game = self.game
        board, _, _ = game.snapshot()
        if game.is_over:
            return ClickOutcome.IGNORED
        if self.promotion is not None:
            frm, to = self.promotion
            self.promotion = None
            for sq, pt in self.promotion_squares_for(frm, to):
                if sq == square:
                    ok = game.push(chess.Move(frm, to, promotion=pt), by_agent)
                    self.selected = None
                    return ClickOutcome.MOVED if ok else ClickOutcome.REJECTED
            self.selected = None
            return ClickOutcome.DESELECTED
        if board.turn not in self.controls:
            return ClickOutcome.IGNORED
        if not by_agent and self.agent_controlled is not None and board.turn == self.agent_controlled:
            return ClickOutcome.IGNORED  # humano não move as peças do agente durante o autoplay
        piece = board.piece_at(square)
        if self.selected is None:
            if piece is not None and piece.color == board.turn:
                self.selected = square
                return ClickOutcome.SELECTED
            return ClickOutcome.IGNORED
        frm = self.selected
        if square == frm:
            self.selected = None
            return ClickOutcome.DESELECTED
        if piece is not None and piece.color == board.turn:
            self.selected = square
            return ClickOutcome.SELECTED
        moving = board.piece_at(frm)
        if (
            moving is not None
            and moving.piece_type == chess.PAWN
            and chess.square_rank(square) in (0, 7)
            and chess.Move(frm, square, promotion=chess.QUEEN) in board.legal_moves
        ):
            self.promotion = (frm, square)
            return ClickOutcome.PROMOTION_PENDING
        self.selected = None
        ok = game.push(chess.Move(frm, square), by_agent)
        return ClickOutcome.MOVED if ok else ClickOutcome.REJECTED

    @staticmethod
    def promotion_squares_for(frm: int, to: int) -> list[tuple[int, chess.PieceType]]:
        f, r = chess.square_file(to), chess.square_rank(to)
        step = -1 if r == 7 else 1
        return [(chess.square(f, r + step * i), pt) for i, pt in enumerate(PROMOTION_CHOICES)]

    def clicks_for_move(self, move: chess.Move) -> list[int]:
        """Sequência de cliques (casas) que realiza ``move`` nesta UI."""
        clicks = [move.from_square, move.to_square]
        if move.promotion:
            for sq, pt in self.promotion_squares_for(move.from_square, move.to_square):
                if pt == move.promotion:
                    clicks.append(sq)
        return clicks
