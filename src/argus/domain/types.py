"""Contratos de domínio imutáveis compartilhados entre captura, visão, xadrez, UI e execução.

Todos os snapshots enviados para a UI ou para o motor são ``frozen`` para que nenhuma
thread consiga alterar um estado que outra está lendo.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

# Ordem de classes do classificador fenshot (índice 0 = casa vazia).
PIECE_LABELS: str = "1KQRBNPkqrbnp"
NUM_CLASSES: int = len(PIECE_LABELS)
FILES = "abcdefgh"


def label_to_piece(label: str) -> str | None:
    """'1' -> None, demais rótulos são símbolos FEN de peça."""
    return None if label == "1" else label


class Orientation(enum.StrEnum):
    """Qual lado aparece na parte de baixo da imagem (orientação VISUAL, não lado da vez)."""

    WHITE_BOTTOM = "white"
    BLACK_BOTTOM = "black"


class Color(enum.StrEnum):
    WHITE = "white"
    BLACK = "black"


class AppState(enum.StrEnum):
    IDLE = "idle"
    CALIBRATING = "calibrating"
    WATCHING = "watching"
    RECOGNIZING = "recognizing"
    SYNCING = "syncing"
    THINKING = "thinking"
    PROPOSING = "proposing"
    EXECUTING_LOCAL = "executing-local"
    VERIFYING = "verifying"
    PAUSED = "paused"
    ERROR = "error"
    STOPPED = "stopped"


@dataclass(frozen=True)
class Region:
    """Retângulo em coordenadas FÍSICAS do desktop virtual (pixels reais, podem ser negativos)."""

    monitor_id: str
    left: int
    top: int
    width: int
    height: int

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"Região inválida: {self.width}x{self.height}")

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def as_ltrb(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, self.right, self.bottom)


@dataclass(frozen=True)
class CapturedFrame:
    frame_id: int
    monotonic_ns: int
    region: Region
    rgb: np.ndarray  # HxWx3 uint8, RGB
    capture_ms: float = 0.0
    backend: str = ""


@dataclass(frozen=True)
class BoardCorners:
    """Caixa do tabuleiro em pixels da IMAGEM capturada (x1/y1 exclusivos)."""

    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x1, self.y1)


@dataclass(frozen=True)
class ObservedSquare:
    square: str  # a1 ... h8 no referencial canônico (independe da orientação visual)
    piece: str | None  # símbolo FEN ou None para vazia
    confidence: float
    top_k: tuple[tuple[str | None, float], ...]


@dataclass(frozen=True)
class BoardObservation:
    frame_id: int
    squares: tuple[ObservedSquare, ...]  # 64 casas, ordem a1, b1, ..., h8
    orientation: Orientation
    orientation_confidence: float
    confidence: float  # confiança agregada (mínimo por casa)
    mean_confidence: float
    is_stable: bool
    is_occluded: bool
    raw_piece_placement: str  # campo de colocação FEN lido (sem metadados)
    corners: BoardCorners | None
    probs: np.ndarray | None = field(default=None, compare=False, repr=False)  # [64,13], ordem a1..h8
    timings_ms: tuple[tuple[str, float], ...] = ()
    backend: str = ""
    warnings: tuple[str, ...] = ()
    # Estimativa da tela, SEMPRE calculada (mesmo com a orientação travada): quem está embaixo pelas
    # peças e peões da imagem. Usada para perceber que o lado de baixo mudou.
    screen_orientation: Orientation | None = None
    screen_orientation_confidence: float = 0.0

    @property
    def reliable(self) -> bool:
        return not self.is_occluded and self.confidence >= 0.7

    def piece_at(self, square: str) -> str | None:
        idx = square_index(square)
        return self.squares[idx].piece


@dataclass(frozen=True)
class ChessPosition:
    position_id: str
    fen: str
    metadata_verified: bool  # False se lado da vez/roque/en passant não foram confirmados
    source_frame_id: int
    move_number: int = 1
    last_move_uci: str | None = None


@dataclass(frozen=True)
class EngineLine:
    multipv: int
    moves_uci: tuple[str, ...]
    san: tuple[str, ...]
    score_cp: int | None  # perspectiva das Brancas
    mate: int | None  # perspectiva das Brancas
    depth: int
    # Vitória/empate/derrota em permilagem, perspectiva das Brancas (modelo WDL do Stockfish,
    # ``UCI_ShowWDL``); None se o motor não informar.
    wdl: tuple[int, int, int] | None = None


@dataclass(frozen=True)
class EngineAnalysis:
    position_id: str
    fen: str
    lines: tuple[EngineLine, ...]
    depth: int
    nodes: int
    nps: int
    time_ms: float
    best_move_uci: str | None
    complete: bool  # False = análise parcial (cancelada/interrompida)

    def score_text(self) -> str:
        if not self.lines:
            return "—"
        line = self.lines[0]
        if line.mate is not None:
            return f"#{line.mate}"
        if line.score_cp is None:
            return "—"
        return f"{line.score_cp / 100:+.2f}"


def square_name(index: int) -> str:
    """0 -> a1, 7 -> h1, 63 -> h8."""
    return f"{FILES[index % 8]}{index // 8 + 1}"


def square_index(name: str) -> int:
    return (int(name[1]) - 1) * 8 + FILES.index(name[0])


SQUARE_NAMES: tuple[str, ...] = tuple(square_name(i) for i in range(64))
