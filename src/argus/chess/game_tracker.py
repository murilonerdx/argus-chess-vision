"""Rastreamento de partida: estado completo do python-chess alimentado por observações visuais.

Separa explicitamente:
* colocação visual (o que a imagem mostra);
* estado completo do motor (lado da vez, roque, en passant, contadores) — só é
  ``metadata_verified=True`` quando parte da posição inicial ou de metadados confirmados
  pelo usuário e evolui apenas por lances legais reconciliados.
"""

from __future__ import annotations

import enum
import hashlib
import itertools
import threading
from dataclasses import dataclass, field

import chess

from argus.chess.fen import FenMetadata, compose_fen
from argus.chess.legal_reconciler import LegalReconciler, ReconcileKind, ReconcileResult
from argus.domain.types import BoardObservation, ChessPosition


class SyncStatus(enum.StrEnum):
    UNSYNCED = "unsynced"  # sem estado inicial confiável
    SYNCED = "synced"
    UNCERTAIN = "uncertain"  # última observação ambígua; aguardando estabilizar
    LOST = "lost"  # tela diverge de qualquer sequência legal — requer intervenção


@dataclass(frozen=True)
class TrackerEvent:
    status: SyncStatus
    position: ChessPosition | None
    new_moves_san: tuple[str, ...] = ()
    new_moves_uci: tuple[str, ...] = ()
    reconcile: ReconcileResult | None = None
    message: str = ""


_game_counter = itertools.count(1)


@dataclass
class GameTracker:
    reconciler: LegalReconciler = field(default_factory=LegalReconciler)
    min_observation_confidence: float = 0.55

    def __post_init__(self) -> None:
        self._lock = threading.RLock()
        self._board: chess.Board | None = None
        self._verified = False
        self._status = SyncStatus.UNSYNCED
        self._game_id = 0
        self._last_frame = -1
        self._start_fen: str | None = None

    # --------------------------------------------------------------- estado
    @property
    def status(self) -> SyncStatus:
        return self._status

    @property
    def board(self) -> chess.Board | None:
        """Cópia do estado atual (nunca a instância interna)."""
        with self._lock:
            return self._board.copy() if self._board is not None else None

    @property
    def start_fen(self) -> str | None:
        return self._start_fen

    def reset_to_start(self) -> ChessPosition:
        return self.reset(chess.Board(), verified=True)

    def reset_from_placement(self, placement: str, meta: FenMetadata) -> ChessPosition:
        """Início no meio da partida: metadados fornecidos pelo usuário (``meta.verified``)."""
        board = chess.Board(compose_fen(placement, meta))
        verified = meta.verified
        fixable = chess.STATUS_BAD_CASTLING_RIGHTS | chess.STATUS_INVALID_EP_SQUARE
        if board.status() & fixable:
            # Metadados impossíveis para esta colocação: remove e rebaixa para não verificado.
            board.castling_rights = board.clean_castling_rights()
            if board.ep_square is not None and not board.has_legal_en_passant():
                board.ep_square = None
            verified = False
        if not board.is_valid():
            raise ValueError(f"Posição inválida para o motor: {board.status()!r}")
        return self.reset(board, verified=verified)

    def reset(self, board: chess.Board, verified: bool) -> ChessPosition:
        with self._lock:
            self._board = board.copy()
            self._verified = verified
            self._status = SyncStatus.SYNCED
            self._game_id = next(_game_counter)
            self._start_fen = board.fen()
            return self._snapshot(-1, None)

    def mark_lost(self, reason: str) -> TrackerEvent:
        with self._lock:
            self._status = SyncStatus.LOST
            return TrackerEvent(SyncStatus.LOST, self.position(), message=reason)

    def position(self) -> ChessPosition | None:
        with self._lock:
            return self._snapshot(self._last_frame, None) if self._board is not None else None

    def _snapshot(self, frame_id: int, last_move: chess.Move | None) -> ChessPosition:
        assert self._board is not None
        fen = self._board.fen()
        ply = len(self._board.move_stack)
        digest = hashlib.sha1(f"{self._game_id}|{ply}|{fen}".encode()).hexdigest()[:12]
        if last_move is None and self._board.move_stack:
            last_move = self._board.peek()
        return ChessPosition(
            position_id=f"g{self._game_id}-p{ply}-{digest}",
            fen=fen,
            metadata_verified=self._verified,
            source_frame_id=frame_id,
            move_number=self._board.fullmove_number,
            last_move_uci=last_move.uci() if last_move else None,
        )

    def apply_external_move(self, move: chess.Move) -> ChessPosition:
        """Aplica um lance conhecido por outra fonte confiável (ex.: replay/PGN). Valida legalidade."""
        with self._lock:
            if self._board is None:
                raise RuntimeError("Tracker sem estado")
            if move not in self._board.legal_moves:
                raise ValueError(f"Lance ilegal {move.uci()} em {self._board.fen()}")
            self._board.push(move)
            return self._snapshot(self._last_frame, move)

    # ------------------------------------------------------------ atualização
    def update(self, obs: BoardObservation) -> TrackerEvent:
        with self._lock:
            self._last_frame = obs.frame_id
            if self._board is None:
                return TrackerEvent(SyncStatus.UNSYNCED, None, message="Defina o estado inicial")
            if obs.probs is None:
                return TrackerEvent(self._status, self.position(), message="observação sem probabilidades")
            if obs.is_occluded or obs.confidence < self.min_observation_confidence:
                self._status = SyncStatus.UNCERTAIN if self._status != SyncStatus.LOST else self._status
                return TrackerEvent(
                    self._status,
                    self.position(),
                    message=f"observação de baixa confiança ({obs.confidence:.2f}); aguardando",
                )
            res = self.reconciler.reconcile(self._board, obs.probs)
            if res.kind == ReconcileKind.UNCHANGED:
                # A tela voltou a coincidir exatamente com o último estado verificado.
                self._status = SyncStatus.SYNCED
                return TrackerEvent(self._status, self.position(), reconcile=res)
            if res.kind == ReconcileKind.MOVES:
                sans: list[str] = []
                for m in res.moves:
                    sans.append(self._board.san(m))
                    self._board.push(m)
                self._status = SyncStatus.SYNCED
                return TrackerEvent(
                    SyncStatus.SYNCED,
                    self._snapshot(obs.frame_id, res.moves[-1]),
                    tuple(sans),
                    tuple(m.uci() for m in res.moves),
                    res,
                )
            if res.kind == ReconcileKind.UNCERTAIN:
                if self._status != SyncStatus.LOST:
                    self._status = SyncStatus.UNCERTAIN
                return TrackerEvent(self._status, self.position(), reconcile=res, message=res.detail)
            self._status = SyncStatus.LOST
            return TrackerEvent(
                SyncStatus.LOST,
                self.position(),
                reconcile=res,
                message="A tela não corresponde a nenhuma sequência legal; ressincronize",
            )
