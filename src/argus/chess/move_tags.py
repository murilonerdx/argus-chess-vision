"""Tipos de lance ("xeque", "sacrifício", "desenvolvimento"…) por regras simples de python-chess.

São heurísticas determinísticas e explicáveis, não um modelo: ``SACRIFICE`` olha só a casa de
destino (atacada por peça de menor valor ou indefesa) e não enxerga cravadas nem raios-X — a
avaliação do motor continua sendo a referência de qualidade.
"""

from __future__ import annotations

import enum

import chess

PIECE_VALUE = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
    chess.KING: 0,
}
PIECE_NAME = {
    chess.PAWN: "peão",
    chess.KNIGHT: "cavalo",
    chess.BISHOP: "bispo",
    chess.ROOK: "torre",
    chess.QUEEN: "dama",
    chess.KING: "rei",
}


class Tag(enum.StrEnum):
    MATE = "xeque-mate"
    CHECK = "xeque"
    CAPTURE = "captura"
    TRADE = "troca"
    SACRIFICE = "sacrifício"
    HANGS = "deixa peça atacada"
    PROMOTION = "promoção"
    CASTLE = "roque"
    KING_ATTACK = "ataque ao rei"
    DEVELOPMENT = "desenvolvimento"
    PAWN_PUSH = "avanço de peão"
    PASSED_PAWN = "peão passado"
    QUIET = "lance tranquilo"
    BOOK = "jogada conhecida"  # segue uma linha nomeada do livro de aberturas
    FORK = "garfo"  # a peça movida ataca duas peças valiosas (ou rei + peça)
    PIN = "cravada"  # a peça movida crava uma peça adversária no rei


AGGRESSIVE_TAGS = frozenset(
    {Tag.MATE, Tag.CHECK, Tag.CAPTURE, Tag.SACRIFICE, Tag.KING_ATTACK, Tag.PROMOTION, Tag.FORK, Tag.PIN}
)
POSITIONAL_TAGS = frozenset({Tag.QUIET, Tag.DEVELOPMENT, Tag.CASTLE, Tag.PAWN_PUSH, Tag.PASSED_PAWN})


def _captured_piece(board: chess.Board, move: chess.Move) -> chess.PieceType | None:
    if board.is_en_passant(move):
        return chess.PAWN
    piece = board.piece_at(move.to_square)
    return piece.piece_type if piece is not None and board.is_capture(move) else None


def _min_attacker_value(board: chess.Board, color: chess.Color, square: int) -> int | None:
    values = [
        PIECE_VALUE[p.piece_type]
        for sq in board.attackers(color, square)
        if (p := board.piece_at(sq)) is not None
    ]
    return min(values) if values else None


def _is_passed(board: chess.Board, square: int, color: chess.Color) -> bool:
    f, r = chess.square_file(square), chess.square_rank(square)
    for sq in board.pieces(chess.PAWN, not color):
        ef, er = chess.square_file(sq), chess.square_rank(sq)
        ahead = er > r if color == chess.WHITE else er < r
        if abs(ef - f) <= 1 and ahead:
            return False
    return True


def move_tags(board: chess.Board, move: chess.Move) -> tuple[Tag, ...]:
    """Tipos do lance ``move`` (legal) na posição ``board``; ordem estável, sem repetição."""
    tags: list[Tag] = []
    color = board.turn
    mover = board.piece_at(move.from_square)
    if mover is None:
        return ()
    captured = _captured_piece(board, move)
    after = board.copy(stack=False)
    after.push(move)
    if after.is_checkmate():
        tags.append(Tag.MATE)
    elif after.is_check():
        tags.append(Tag.CHECK)
    if move.promotion:
        tags.append(Tag.PROMOTION)
    if board.is_castling(move):
        tags.append(Tag.CASTLE)
    moved_type = move.promotion or mover.piece_type
    mv = PIECE_VALUE[moved_type]
    cv = PIECE_VALUE[captured] if captured is not None else 0
    if captured is not None:
        tags.append(Tag.TRADE if cv == mv and not after.is_checkmate() else Tag.CAPTURE)
    if moved_type != chess.KING and Tag.MATE not in tags:
        attacker = _min_attacker_value(after, not color, move.to_square)
        defended = after.is_attacked_by(color, move.to_square)
        if attacker is not None and (attacker < mv or not defended) and mv - cv >= 2:
            tags.append(Tag.SACRIFICE)  # o chamador troca por HANGS se a avaliação despencar
    king = after.king(not color)
    if king is not None and moved_type != chess.KING and Tag.MATE not in tags:
        zone = chess.SquareSet(chess.BB_KING_ATTACKS[king]) | chess.SquareSet.from_square(king)
        if len(after.attacks(move.to_square) & zone) >= 2:
            tags.append(Tag.KING_ATTACK)
    if moved_type != chess.KING and Tag.MATE not in tags:
        # garfo: ataca ≥ 2 alvos que valem mais que a peça movida (ou o rei)
        targets = 0
        for sq in after.attacks(move.to_square):
            victim = after.piece_at(sq)
            if victim is None or victim.color == color:
                continue
            if victim.piece_type == chess.KING or PIECE_VALUE[victim.piece_type] > mv:
                targets += 1
            elif not after.is_attacked_by(not color, sq) and PIECE_VALUE[victim.piece_type] >= 3:
                targets += 1  # peça indefesa também conta
        if targets >= 2:
            tags.append(Tag.FORK)
        # cravada nova criada pela peça movida
        for sq in chess.SquareSet(after.occupied_co[not color]):
            if after.piece_type_at(sq) == chess.KING:
                continue
            if (
                after.is_pinned(not color, sq)
                and not board.is_pinned(not color, sq)
                and move.to_square in after.pin(not color, sq)
            ):
                tags.append(Tag.PIN)
                break
    back_rank = 0 if color == chess.WHITE else 7
    if (
        mover.piece_type in (chess.KNIGHT, chess.BISHOP)
        and chess.square_rank(move.from_square) == back_rank
        and board.fullmove_number <= 15
    ):
        tags.append(Tag.DEVELOPMENT)
    if mover.piece_type == chess.PAWN and captured is None and not move.promotion:
        tags.append(Tag.PASSED_PAWN if _is_passed(after, move.to_square, color) else Tag.PAWN_PUSH)
    if not any(t in tags for t in (Tag.MATE, Tag.CHECK, Tag.CAPTURE, Tag.TRADE, Tag.PROMOTION, Tag.CASTLE)):
        tags.append(Tag.QUIET)
    return tuple(tags)
