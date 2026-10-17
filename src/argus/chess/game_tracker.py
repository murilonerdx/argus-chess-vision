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


# (cor, casa de destino do rei no roque) -> casa inicial da torre
_ROOK_HOME = {
    (chess.WHITE, chess.G1): chess.H1,
    (chess.WHITE, chess.C1): chess.A1,
    (chess.BLACK, chess.G8): chess.H8,
    (chess.BLACK, chess.C8): chess.A8,
}


@dataclass
class GameTracker:
    reconciler: LegalReconciler = field(default_factory=LegalReconciler)
    min_observation_confidence: float = 0.55
    recover_max_depth: int = 4  # meios-lances perdidos que a busca restrita tenta reconstruir
    recover_min_confidence: float = 0.7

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
            if obs.confidence >= self.recover_min_confidence and not obs.is_occluded:
                path = self.reconciler.find_path(self._board, obs.raw_piece_placement, self.recover_max_depth)
                if path:
                    sans = []
                    for m in path:
                        sans.append(self._board.san(m))
                        self._board.push(m)
                    self._status = SyncStatus.SYNCED
                    return TrackerEvent(
                        SyncStatus.SYNCED,
                        self._snapshot(obs.frame_id, path[-1]),
                        tuple(sans),
                        tuple(m.uci() for m in path),
                        res,
                        message=f"recuperados {len(path)} meio(s)-lance(s) não vistos: {' '.join(sans)}",
                    )
            castle = self._castling_on_screen(obs.raw_piece_placement) if obs.reliable else None
            if castle is not None:
                done, mv = castle
                if not done:
                    # animação do roque: rei (ou torre) já andou e a outra peça ainda não — esperar
                    if self._status != SyncStatus.LOST:
                        self._status = SyncStatus.UNCERTAIN
                    return TrackerEvent(
                        self._status, self.position(), reconcile=res, message="roque em andamento"
                    )
                rook_from = _ROOK_HOME[(self._board.turn, mv.to_square)]
                self._board.castling_rights |= chess.BB_SQUARES[rook_from]  # a tela prova o direito
                self._board.castling_rights = self._board.clean_castling_rights()
                san = self._board.san(mv)
                self._board.push(mv)
                self._status = SyncStatus.SYNCED
                return TrackerEvent(
                    SyncStatus.SYNCED,
                    self._snapshot(obs.frame_id, mv),
                    (san,),
                    (mv.uci(),),
                    res,
                    message=f"roque {san} reconhecido (o direito de roque não estava marcado)",
                )
            self._status = SyncStatus.LOST
            return TrackerEvent(
                SyncStatus.LOST,
                self.position(),
                reconcile=res,
                message="A tela não corresponde a nenhuma sequência legal; ressincronize",
            )

    def _castling_on_screen(self, placement: str) -> tuple[bool, chess.Move] | None:
        """O que está na tela é um roque de quem joga? ``(True, lance)`` se o roque está completo
        (mesmo sem o direito marcado: rei e torre nas casas iniciais provam que ele existia),
        ``(False, lance)`` se só o rei ou só a torre já andou (animação), ``None`` se não é roque."""
        assert self._board is not None
        color = self._board.turn
        rank = 0 if color == chess.WHITE else 7
        king_from = chess.square(4, rank)
        if self._board.piece_at(king_from) != chess.Piece(chess.KING, color):
            return None
        for king_to, rook_from, rook_to in (
            (chess.square(6, rank), chess.square(7, rank), chess.square(5, rank)),
            (chess.square(2, rank), chess.square(0, rank), chess.square(3, rank)),
        ):
            if self._board.piece_at(rook_from) != chess.Piece(chess.ROOK, color):
                continue
            test = self._board.copy(stack=False)
            test.castling_rights |= chess.BB_SQUARES[rook_from]
            test.castling_rights = test.clean_castling_rights()
            mv = chess.Move(king_from, king_to)
            if not test.is_castling(mv) or mv not in test.legal_moves:
                continue
            after = test.copy(stack=False)
            after.push(mv)
            if after.board_fen() == placement:
                return True, mv
            shown = chess.Board(None)
            try:
                shown.set_board_fen(placement)
            except ValueError:
                return None
            diff = {sq for sq in chess.SQUARES if shown.piece_at(sq) != after.piece_at(sq)}
            if diff and (diff <= {rook_from, rook_to} or diff <= {king_from, king_to}):
                return False, mv
        return None

    def reanchor(self, placement: str) -> ChessPosition | None:
        """Último recurso depois de LOST: adota a colocação da tela e DEDUZ os metadados.

        Vez: as peças que chegaram às casas alteradas são de uma cor só → joga a outra cor.
        Roque: mantém só os direitos cujas peças continuam nas casas originais. En passant: nenhum.
        Devolve None se a vez for ambígua ou a posição for inválida (aí o usuário confirma).
        O estado fica ``metadata_verified=False``.
        """
        with self._lock:
            prev = self._board
            if prev is None:
                return None
            target = chess.Board(None)
            target.set_board_fen(placement)
            cur, new = prev.piece_map(), target.piece_map()
            arrived = {new[sq].color for sq in chess.SQUARES if sq in new and cur.get(sq) != new[sq]}
            if len(arrived) != 1:
                return None
            mover = arrived.pop()
            board = chess.Board(None)
            board.set_board_fen(placement)
            board.turn = not mover
            board.castling_rights = prev.castling_rights
            board.castling_rights = board.clean_castling_rights()
            board.fullmove_number = prev.fullmove_number + (1 if mover == chess.BLACK else 0)
            if not board.is_valid():
                return None
            self._board = board
            self._verified = False
            self._status = SyncStatus.SYNCED
            self._game_id = next(_game_counter)
            self._start_fen = board.fen()
            return self._snapshot(self._last_frame, None)
