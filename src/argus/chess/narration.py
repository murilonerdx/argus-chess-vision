"""Narração em português dos lances ("Garfo de cavalo!", "Peão passado avançando!").

Usa os tipos de ``argus.chess.move_tags``, a avaliação do lance (se houver) e, opcionalmente, uma
frase da personalidade do bot. Só texto — a interface decide onde mostrar.
"""

from __future__ import annotations

import random

import chess

from argus.chess.coach import MoveQuality, MoveReview
from argus.chess.move_tags import PIECE_NAME, Tag, move_tags
from argus.chess.personality import Personality


def narrate(
    board_before: chess.Board,
    move: chess.Move,
    review: MoveReview | None = None,
    pers: Personality | None = None,
    rng: random.Random | None = None,
    opening: str | None = None,
) -> str:
    """Frase curta para o lance ``move`` jogado em ``board_before``."""
    piece = board_before.piece_at(move.from_square)
    name = PIECE_NAME[piece.piece_type] if piece else "peça"
    tags = set(move_tags(board_before, move))
    san = board_before.san(move)
    parts: list[str] = []
    if Tag.MATE in tags:
        parts.append("Xeque-mate!")
    elif Tag.FORK in tags:
        parts.append(f"Garfo de {name}!")
    elif Tag.PIN in tags:
        parts.append(f"Cravada com o {name}!")
    elif Tag.SACRIFICE in tags and (
        review is None or review.quality not in (MoveQuality.MISTAKE, MoveQuality.BLUNDER)
    ):
        parts.append(f"Sacrifício de {name}!")
    elif move.promotion:
        parts.append(f"Promoção a {PIECE_NAME[move.promotion]}!")
    elif Tag.CASTLE in tags:
        parts.append("Roque pequeno." if chess.square_file(move.to_square) == 6 else "Roque grande.")
    elif Tag.PASSED_PAWN in tags:
        parts.append("Peão passado avançando!")
    elif Tag.CHECK in tags:
        parts.append("Xeque!")
    elif board_before.is_capture(move):
        victim = board_before.piece_at(move.to_square)
        if victim is not None and victim.piece_type == chess.QUEEN:
            parts.append("Captura a dama!")
        else:
            parts.append(f"{name.capitalize()} captura.")
    elif Tag.KING_ATTACK in tags:
        parts.append("Pressão sobre o rei.")
    elif Tag.DEVELOPMENT in tags:
        parts.append(f"Desenvolve o {name}.")
    if review is not None:
        if review.quality == MoveQuality.BLUNDER:
            parts.append("Erro grave!")
        elif review.quality == MoveQuality.MISTAKE:
            parts.append("Erro.")
        elif review.quality == MoveQuality.BEST and parts:
            parts.append("Precisão de motor.")
    if opening:
        parts.append(f"Teoria: {opening}.")
    if pers is not None and pers.phrases and rng is not None and rng.random() < 0.25:
        parts.append(f"{pers.label}: “{rng.choice(pers.phrases)}”")
    return f"{san} — " + " ".join(parts) if parts else san
