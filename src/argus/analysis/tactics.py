"""Material, troca estática (SEE) e ganho de material ao longo de uma linha do motor.

Valores em centipeões: peão 100, cavalo e bispo 300, torre 500, dama 900. A SEE ("static exchange
evaluation") é calculada só com lances LEGAIS (cravadas e xeques contam) e sempre recapturando
com a peça de menor valor; cada lado pode parar de recapturar quando não compensa.
"""

from __future__ import annotations

from collections.abc import Sequence

import chess

PIECE_CP = {
    chess.PAWN: 100,
    chess.KNIGHT: 300,
    chess.BISHOP: 300,
    chess.ROOK: 500,
    chess.QUEEN: 900,
    chess.KING: 20_000,  # só ordena atacantes; o rei nunca é "capturado"
}
_MATERIAL_TYPES = (chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)


def material(board: chess.Board, color: chess.Color) -> int:
    """Saldo de material (cp) de ``color`` menos o do adversário."""
    total = 0
    for pt in _MATERIAL_TYPES:
        total += PIECE_CP[pt] * (len(board.pieces(pt, color)) - len(board.pieces(pt, not color)))
    return total


def piece_material(board: chess.Board, color: chess.Color) -> int:
    """Material de peças (sem reis e peões) de ``color``, em pontos (cavalo 3 … dama 9)."""
    return sum(
        PIECE_CP[pt] // 100 * len(board.pieces(pt, color))
        for pt in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)
    )


def piece_count(board: chess.Board, color: chess.Color) -> int:
    """Quantidade de peças maiores e menores (cavalos, bispos, torres, damas) de ``color``."""
    return sum(len(board.pieces(pt, color)) for pt in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN))


def _victim_cp(board: chess.Board, move: chess.Move) -> int:
    if board.is_en_passant(move):
        return PIECE_CP[chess.PAWN]
    victim = board.piece_type_at(move.to_square)
    return PIECE_CP[victim] if victim is not None and board.is_capture(move) else 0


def _promotion_cp(move: chess.Move) -> int:
    return PIECE_CP[move.promotion] - PIECE_CP[chess.PAWN] if move.promotion else 0


def immediate_gain(board: chess.Board, move: chess.Move) -> int:
    """Material (cp) ganho pelo próprio lance: peça capturada + promoção (sem olhar recapturas)."""
    return _victim_cp(board, move) + _promotion_cp(move)


def _least_valuable_capture(board: chess.Board, square: chess.Square) -> chess.Move | None:
    best: chess.Move | None = None
    best_v = 0
    for mv in board.generate_legal_captures(to_mask=chess.BB_SQUARES[square]):
        if mv.promotion not in (None, chess.QUEEN):
            continue
        attacker = board.piece_type_at(mv.from_square)
        v = PIECE_CP[attacker] if attacker is not None else 0
        if best is None or v < best_v:
            best, best_v = mv, v
    return best


def _exchange(board: chess.Board, square: chess.Square, depth: int = 0) -> int:
    """Ganho (≥ 0) de quem joga ao capturar em ``square`` da melhor forma (ou não capturar)."""
    if depth > 32:
        return 0
    mv = _least_valuable_capture(board, square)
    if mv is None:
        return 0
    gain = _victim_cp(board, mv) + _promotion_cp(mv)
    board.push(mv)
    try:
        value = gain - _exchange(board, square, depth + 1)
    finally:
        board.pop()
    return max(0, value)


def see(board: chess.Board, move: chess.Move) -> int:
    """Saldo (cp) para quem faz ``move`` depois da sequência de recapturas na casa de destino.

    Positivo = ganha material; negativo = perde (a peça fica "pendurada" ou a troca é ruim).
    """
    gain = _victim_cp(board, move) + _promotion_cp(move)
    b = board.copy(stack=False)
    b.push(move)
    return gain - _exchange(b, move.to_square)


def best_capture_see(board: chess.Board) -> tuple[chess.Move | None, int]:
    """Captura de maior SEE disponível para quem joga (``(None, 0)`` se nenhuma ganhar material)."""
    best: chess.Move | None = None
    best_v = 0
    for mv in board.generate_legal_captures():
        v = see(board, mv)
        if v > best_v:
            best, best_v = mv, v
    return best, best_v


def line_material_gain(
    board: chess.Board,
    pv_uci: Sequence[str],
    color: chess.Color,
    min_plies: int = 4,
    max_plies: int = 10,
) -> int:
    """Variação de material (cp) de ``color`` ao seguir a linha ``pv_uci`` a partir de ``board``.

    Segue pelo menos ``min_plies`` meios-lances e continua enquanto o último lance foi captura
    (para fechar a troca), até ``max_plies``. No fim, se quem joga ainda tem captura que ganha
    material (SEE > 0), ela é contada — evita medir no meio de uma troca quando a linha é curta.
    """
    b = board.copy(stack=False)
    start = material(b, color)
    for i, uci in enumerate(pv_uci[:max_plies]):
        try:
            mv = chess.Move.from_uci(uci)
        except ValueError:
            break
        if mv not in b.legal_moves:
            break
        was_capture = b.is_capture(mv)
        b.push(mv)
        if i + 1 >= min_plies and not was_capture:
            break
    end = material(b, color)
    if not b.is_game_over():
        _mv, pending = best_capture_see(b)
        end += pending if b.turn == color else -pending
    return end - start
