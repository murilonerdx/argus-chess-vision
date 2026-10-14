"""Utilitários de FEN: colocação de peças, orientação e composição com metadados explícitos.

Regra fundamental: uma imagem fornece apenas a COLOCAÇÃO das peças. Lado da vez, roque,
en passant e contadores nunca são inventados a partir de pixels; quando não confirmados
pelo usuário ou por rastreamento a partir de um estado confiável, o resultado é marcado
como ``metadata_verified=False``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import chess

from argus.domain.types import Orientation


def labels_to_placement(labels_a1_to_h8: list[str] | str) -> str:
    """64 rótulos ('1' = vazio) em ordem a1..h8 -> campo de colocação FEN (rank 8 primeiro)."""
    labels = list(labels_a1_to_h8)
    if len(labels) != 64:
        raise ValueError("São necessários 64 rótulos")
    ranks = ["".join(labels[r * 8 : r * 8 + 8]) for r in range(7, -1, -1)]
    return re.sub(r"1{2,}", lambda m: str(len(m.group(0))), "/".join(ranks))


def placement_to_labels(placement: str) -> list[str]:
    """Campo de colocação FEN -> 64 rótulos em ordem a1..h8."""
    rows = placement.split("/")
    if len(rows) != 8:
        raise ValueError(f"Colocação inválida: {placement}")
    out: list[str] = []
    for row in reversed(rows):
        cells: list[str] = []
        for ch in row:
            if ch.isdigit():
                cells.extend("1" * int(ch))
            elif ch in "KQRBNPkqrbnp":
                cells.append(ch)
            else:
                raise ValueError(f"Caractere inválido na colocação: {ch!r}")
        if len(cells) != 8:
            raise ValueError(f"Fileira com {len(cells)} casas em {placement}")
        out.extend(cells)
    return out


def flip_placement(placement: str) -> str:
    """Rotação de 180° (reverte fileiras e colunas)."""
    return "/".join(row[::-1] for row in placement.split("/")[::-1])


def _mean_pawn_ranks(labels: list[str]) -> tuple[float | None, float | None]:
    white = [i // 8 + 1 for i, c in enumerate(labels) if c == "P"]
    black = [i // 8 + 1 for i, c in enumerate(labels) if c == "p"]
    mean = lambda xs: sum(xs) / len(xs) if xs else None  # noqa: E731
    return mean(white), mean(black)


@dataclass(frozen=True)
class OrientationGuess:
    orientation: Orientation
    confidence: float  # 0.5 = indecidível (sem sinal)
    reason: str


def guess_orientation(image_order_labels: list[str]) -> OrientationGuess:
    """Estima a orientação visual a partir de rótulos lidos como se as Brancas estivessem embaixo.

    Sinal principal (de fenshot ``resolveOrientation``): peões brancos ficam em fileiras
    mais baixas que os pretos. Sinal secundário: reis tendem a ficar no próprio lado.
    Nunca atinge confiança 1.0; a UI permite corrigir.
    """
    w, b = _mean_pawn_ranks(image_order_labels)
    score = 0.0
    reasons: list[str] = []
    if w is not None and b is not None:
        score += (b - w) / 2.0  # positivo = brancas embaixo
        reasons.append(f"peões (média B={w:.1f}, P={b:.1f})")
    kw = [i // 8 for i, c in enumerate(image_order_labels) if c == "K"]
    kb = [i // 8 for i, c in enumerate(image_order_labels) if c == "k"]
    if len(kw) == 1 and len(kb) == 1 and kw[0] != kb[0]:
        score += 0.5 if kw[0] < kb[0] else -0.5
        reasons.append("reis")
    if score == 0:
        return OrientationGuess(Orientation.WHITE_BOTTOM, 0.5, "sem sinal; padrão Brancas embaixo")
    conf = min(0.99, 0.5 + min(abs(score), 3.0) / 6.0)
    orient = Orientation.WHITE_BOTTOM if score > 0 else Orientation.BLACK_BOTTOM
    return OrientationGuess(orient, conf, ", ".join(reasons))


def rotate_placement(placement: str) -> str:
    """Colocação vista com o tabuleiro girado 180° (orientação trocada)."""
    board = chess.Board(None)
    board.set_board_fen(placement)
    return board.transform(chess.flip_vertical).transform(chess.flip_horizontal).board_fen()


@dataclass(frozen=True)
class FenMetadata:
    turn: chess.Color = chess.WHITE
    castling: str = "-"  # ex.: "KQkq" ou "-"
    en_passant: str = "-"
    halfmove: int = 0
    fullmove: int = 1
    verified: bool = False


def compose_fen(placement: str, meta: FenMetadata) -> str:
    turn = "w" if meta.turn == chess.WHITE else "b"
    return (
        f"{placement} {turn} {meta.castling or '-'} {meta.en_passant or '-'} {meta.halfmove} {meta.fullmove}"
    )


def plausible_castling(placement: str) -> str:
    """Direitos de roque POSSÍVEIS pela colocação (rei/torre nas casas iniciais).

    Isso é um limite superior, não uma confirmação: a UI deve pedir confirmação.
    """
    board = chess.Board(None)
    board.set_board_fen(placement)
    rights = ""
    if board.piece_at(chess.E1) == chess.Piece(chess.KING, chess.WHITE):
        if board.piece_at(chess.H1) == chess.Piece(chess.ROOK, chess.WHITE):
            rights += "K"
        if board.piece_at(chess.A1) == chess.Piece(chess.ROOK, chess.WHITE):
            rights += "Q"
    if board.piece_at(chess.E8) == chess.Piece(chess.KING, chess.BLACK):
        if board.piece_at(chess.H8) == chess.Piece(chess.ROOK, chess.BLACK):
            rights += "k"
        if board.piece_at(chess.A8) == chess.Piece(chess.ROOK, chess.BLACK):
            rights += "q"
    return rights or "-"


def placement_problems(placement: str) -> list[str]:
    """Violações de restrições físicas do xadrez. Usado para SINALIZAR, nunca para corrigir em silêncio."""
    problems: list[str] = []
    try:
        labels = placement_to_labels(placement)
    except ValueError as exc:
        return [str(exc)]
    count = {c: labels.count(c) for c in "KQRBNPkqrbnp"}
    if count["K"] != 1:
        problems.append(f"{count['K']} reis brancos")
    if count["k"] != 1:
        problems.append(f"{count['k']} reis pretos")
    if count["P"] > 8:
        problems.append(f"{count['P']} peões brancos")
    if count["p"] > 8:
        problems.append(f"{count['p']} peões pretos")
    for side, pieces in (("brancas", "KQRBNP"), ("pretas", "kqrbnp")):
        if sum(count[c] for c in pieces) > 16:
            problems.append(f"mais de 16 peças {side}")
    back = labels[0:8] + labels[56:64]
    if "P" in back or "p" in back:
        problems.append("peão na primeira/última fileira")
    if count["K"] == 1 and count["k"] == 1:
        kw = labels.index("K")
        kb = labels.index("k")
        if max(abs(kw % 8 - kb % 8), abs(kw // 8 - kb // 8)) <= 1:
            problems.append("reis adjacentes")
    return problems


START_PLACEMENT = chess.STARTING_BOARD_FEN
