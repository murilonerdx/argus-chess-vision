"""Finais: catálogo, gerador aleatório por material e avaliador de progresso.

* ``CATALOG``: dama × rei, torre × rei, peão × rei (ganho e empatado), Lucena, Philidor e
  bispo + cavalo × rei (opcional, difícil). Cada um com objetivo:
  "vença" = dar mate ou promover com avaliação ≥ +5; "empate" = segurar N lances sem a avaliação
  cair abaixo de −3 (ou chegar a um empate de regra antes disso).
* ``random_position``/``generate_endgame``: posição LEGAL aleatória com a assinatura de material
  pedida (ex.: ``"KRPvKR"``; lado forte primeiro), sem xeque para quem não joga, e classificada
  pelo motor em vitória/empate do lado forte.
* ``EndgameRun``: acompanha uma tentativa (o usuário joga contra o Stockfish em força máxima) e diz
  andamento/sucesso/falha com uma medida de progresso.

As avaliações são do Stockfish em pouco tempo, sem tabelas de finais (o Stockfish 16 conhece
exatamente só R+P × R); por isso a classificação aleatória descarta o que fica "incerto".
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Literal

import chess

from argus.analysis.tactics import best_capture_see
from argus.chess.analysis import AnalysisProfile
from argus.chess.coach import MATE_CP
from argus.chess.strength import line_value
from argus.chess.tactics import TacticEngine

GoalKind = Literal["vença", "empate"]
Outcome = Literal["vitória", "empate", "incerto"]
Status = Literal["andamento", "sucesso", "falha"]

WIN_CLASS_CP = 400  # gerador: ≥ +4 para o lado forte = vitória
DRAW_CLASS_CP = 80  # gerador: |avaliação| ≤ 0,8 = empate
MATE_SCORE = MATE_CP - 1000
PIECE_LETTERS = {
    "K": chess.KING,
    "Q": chess.QUEEN,
    "R": chess.ROOK,
    "B": chess.BISHOP,
    "N": chess.KNIGHT,
    "P": chess.PAWN,
}
PT_LETTERS = {chess.QUEEN: "D", chess.ROOK: "T", chess.BISHOP: "B", chess.KNIGHT: "C", chess.PAWN: "P"}
SIGNATURES = ("KQvK", "KRvK", "KPvK", "KQvKR", "KRPvKR", "KBNvK")


@dataclass(frozen=True)
class EndgameGoal:
    kind: GoalKind
    hold_moves: int = 0  # "empate": lances do usuário a segurar
    win_cp: int = 500  # "vença": promoção conta se a avaliação ficar ≥ +5
    lose_cp: int = -300  # "empate": abaixo de −3 é derrota
    lost_win_cp: int = 100  # "vença": abaixo de +1 a vitória escapou

    def text(self) -> str:
        if self.kind == "vença":
            return "Vença: dê mate ou promova com avaliação de +5 ou mais."
        return f"Empate: segure {self.hold_moves} lances sem a avaliação cair abaixo de −3."


@dataclass(frozen=True)
class EndgameSpec:
    key: str
    title: str
    fen: str
    user: chess.Color  # cor do usuário (o motor joga a outra em força máxima)
    goal: EndgameGoal
    note: str = ""
    optional: bool = False  # difícil/opcional (B + C × R)

    @property
    def board(self) -> chess.Board:
        return chess.Board(self.fen)


WIN = EndgameGoal("vença")
CATALOG: tuple[EndgameSpec, ...] = (
    EndgameSpec(
        "dama",
        "Dama × rei",
        "8/8/8/4k3/8/8/8/3QK3 w - - 0 1",
        chess.WHITE,
        WIN,
        "Encurrale o rei na borda com a dama (a um salto de cavalo dele) e traga o seu rei. Cuidado "
        "com o afogamento.",
    ),
    EndgameSpec(
        "torre",
        "Torre × rei",
        "8/8/8/4k3/8/8/8/4K2R w - - 0 1",
        chess.WHITE,
        WIN,
        "A torre corta o rei numa fileira; o seu rei faz oposição e a torre dá o xeque na borda.",
    ),
    EndgameSpec(
        "peao-ganho",
        "Peão × rei (ganho)",
        "4k3/8/4K3/4P3/8/8/8/8 w - - 0 1",
        chess.WHITE,
        WIN,
        "Seu rei já está na 6ª fileira à frente do peão: ganhe a casa de coroação antes de empurrar.",
    ),
    EndgameSpec(
        "peao-empate",
        "Peão × rei (empatado)",
        "4k3/8/8/8/4P3/4K3/8/8 b - - 0 1",
        chess.BLACK,
        EndgameGoal("empate", hold_moves=15),
        "Você defende com as Pretas: fique na frente do peão e tome a oposição quando o rei branco "
        "chegar perto.",
    ),
    EndgameSpec(
        "lucena",
        "Lucena (torre + peão × torre)",
        "1K1k4/1P6/8/8/8/8/r7/2R5 w - - 0 1",
        chess.WHITE,
        WIN,
        "Corte o rei adversário, leve a torre à 4ª fileira e faça a ponte para o seu rei sair.",
    ),
    EndgameSpec(
        "philidor",
        "Philidor (torre × torre + peão)",
        "4k3/8/7r/4K3/4P3/8/8/R7 b - - 0 1",
        chess.BLACK,
        EndgameGoal("empate", hold_moves=20),
        "Você defende com as Pretas: torre na 6ª fileira até o peão avançar; aí ela vai para trás "
        "dar xeques.",
    ),
    EndgameSpec(
        "bispo-cavalo",
        "Bispo + cavalo × rei",
        "8/8/8/4k3/8/8/8/2B1KN2 w - - 0 1",
        chess.WHITE,
        WIN,
        "O mate só sai no canto da cor do bispo: empurre o rei para lá (≤ 33 lances, regra dos 50).",
        optional=True,
    ),
)


def catalog_spec(key: str) -> EndgameSpec:
    for s in CATALOG:
        if s.key == key:
            return s
    raise KeyError(key)


# ------------------------------------------------------------------ gerador
def parse_signature(signature: str) -> tuple[list[chess.PieceType], list[chess.PieceType]]:
    """``"KRPvKR"`` → ([rei, torre, peão], [rei, torre]). Lado forte primeiro, um rei de cada lado."""
    try:
        strong, weak = signature.upper().split("V")
        sides = ([PIECE_LETTERS[c] for c in strong], [PIECE_LETTERS[c] for c in weak])
    except (ValueError, KeyError):
        raise ValueError(f"Assinatura inválida: {signature!r} (ex.: KRPvKR)") from None
    for side in sides:
        if side.count(chess.KING) != 1 or len(side) > 16 or side.count(chess.PAWN) > 8:
            raise ValueError(f"Assinatura inválida: {signature!r}")
    return sides


def signature_label(signature: str) -> str:
    """``"KRPvKR"`` → ``"T+P × T"`` (sem os reis; lado sem peças = "rei")."""
    strong, weak = parse_signature(signature)

    def side(pts: list[chess.PieceType]) -> str:
        return "+".join(PT_LETTERS[p] for p in pts if p != chess.KING) or "rei"

    return f"{side(strong)} × {side(weak)}"


def random_position(
    signature: str,
    rng: random.Random | None = None,
    turn: chess.Color = chess.WHITE,
    calm: bool = True,
    max_tries: int = 5000,
) -> chess.Board:
    """Posição legal aleatória: lado forte de Brancas, peões fora da 1ª/8ª fileira, sem xeque para
    quem não joga, sem mate/afogamento. ``calm``: quem joga também não está em xeque e não tem
    captura que ganhe material (posição de partida "limpa")."""
    strong, weak = parse_signature(signature)
    rng = rng or random.Random()
    for _ in range(max_tries):
        b = chess.Board(None)
        b.turn = turn
        for color, pieces in ((chess.WHITE, strong), (chess.BLACK, weak)):
            for pt in pieces:
                free = [
                    sq
                    for sq in chess.SQUARES
                    if b.piece_at(sq) is None and (pt != chess.PAWN or 1 <= chess.square_rank(sq) <= 6)
                ]
                b.set_piece_at(rng.choice(free), chess.Piece(pt, color))
        if not b.is_valid() or b.is_game_over():
            continue  # reis colados / xeque para quem não joga / sem lances
        if calm and (b.is_check() or best_capture_see(b)[1] > 0):
            continue
        return b
    raise RuntimeError(f"Não achei posição para {signature} em {max_tries} tentativas")


def classify(
    board: chess.Board, engine: TacticEngine, strong: chess.Color, time_s: float = 0.15
) -> tuple[Outcome, int]:
    """(vitória/empate/incerto do lado ``strong``, avaliação em cp do ponto de vista dele)."""
    a = engine.analyse(board, "final", AnalysisProfile("final", time_s, 1))
    v = line_value(a.lines[0], strong) if a.lines else None
    if v is None:
        return "incerto", 0
    if v >= WIN_CLASS_CP:
        return "vitória", v
    if abs(v) <= DRAW_CLASS_CP:
        return "empate", v
    return "incerto", v


@dataclass(frozen=True)
class GeneratedEndgame:
    board: chess.Board
    signature: str
    outcome: Outcome
    value_cp: int  # perspectiva do lado forte
    strong: chess.Color

    def as_spec(self, hold_moves: int = 15) -> EndgameSpec:
        """Vitória → você joga o lado forte ("vença"); empate → você defende ("empate")."""
        label = signature_label(self.signature)
        if self.outcome == "vitória":
            return EndgameSpec(
                f"aleatorio:{self.signature}", f"Aleatório {label}", self.board.fen(), self.strong, WIN
            )
        return EndgameSpec(
            f"aleatorio:{self.signature}",
            f"Aleatório {label}",
            self.board.fen(),
            not self.strong,
            EndgameGoal("empate", hold_moves=hold_moves),
        )


def generate_endgame(
    signature: str,
    engine: TacticEngine,
    want: Outcome | None = None,
    rng: random.Random | None = None,
    tries: int = 40,
    time_s: float = 0.15,
    flip: bool = False,
) -> GeneratedEndgame | None:
    """Sorteia até achar uma posição da classe ``want`` (``None`` = vitória ou empate).

    Quem joga primeiro é o usuário: o lado forte se ``want="vitória"``, o fraco se ``"empate"``.
    ``flip``: o lado forte fica com as Pretas (tabuleiro espelhado).
    """
    rng = rng or random.Random()
    for _ in range(tries):
        if want == "vitória":
            turn = chess.WHITE
        elif want == "empate":
            turn = chess.BLACK
        else:
            turn = rng.choice(chess.COLORS)
        board = random_position(signature, rng, turn)
        strong = chess.WHITE
        if flip:
            board = board.mirror()
            strong = chess.BLACK
        outcome, v = classify(board, engine, strong, time_s)
        if outcome == "incerto" or (want is not None and outcome != want):
            continue
        return GeneratedEndgame(board, signature, outcome, v, strong)
    return None


# ------------------------------------------------------------------ progresso
@dataclass(frozen=True)
class Assessment:
    status: Status
    message: str
    progress: float  # 0–1


def _draw_reason(board: chess.Board) -> str:
    if board.is_stalemate():
        return "afogamento"
    if board.is_insufficient_material():
        return "material insuficiente"
    if board.can_claim_fifty_moves():
        return "regra dos 50 lances"
    if board.can_claim_threefold_repetition():
        return "repetição"
    return "empate"


def format_value(v: int) -> str:
    if v >= MATE_SCORE:
        return f"mate em {(MATE_CP - v) // 10}"
    if v <= -MATE_SCORE:
        return f"leva mate em {(MATE_CP + v) // 10}"
    return f"{v / 100:+.2f}".replace(".", ",")


@dataclass
class EndgameRun:
    """Uma tentativa de final: chame ``user_moved`` a cada lance seu e ``assess`` com a avaliação
    (seu ponto de vista) da posição depois dele; depois do lance do motor, ``assess`` sem avaliação
    só verifica o fim da partida."""

    spec: EndgameSpec
    user_moves: int = 0
    promoted: bool = False
    values: list[int] = field(default_factory=list)
    worst_mate: int | None = None  # maior distância de mate já vista (referência do progresso)
    result: Assessment | None = None

    def user_moved(self, move: chess.Move) -> None:
        self.user_moves += 1
        if move.promotion:
            self.promoted = True

    def assess(self, board: chess.Board, value_cp: int | None = None) -> Assessment:
        if self.result is not None:
            return self.result
        goal = self.spec.goal
        user = self.spec.user
        verdict: Assessment | None = None
        if board.is_checkmate():
            if board.turn != user:
                verdict = Assessment("sucesso", "Xeque-mate! Final vencido.", 1.0)
            else:
                verdict = Assessment("falha", "Você levou mate.", 0.0)
        elif board.is_game_over(claim_draw=True):
            reason = _draw_reason(board)
            if goal.kind == "empate":
                verdict = Assessment("sucesso", f"Empate garantido ({reason}).", 1.0)
            else:
                verdict = Assessment("falha", f"Empate ({reason}): a vitória escapou.", 0.0)
        elif value_cp is not None:
            self.values.append(value_cp)
            if value_cp >= MATE_SCORE:
                n = (MATE_CP - value_cp) // 10
                self.worst_mate = max(self.worst_mate or 0, n)
            if goal.kind == "vença":
                if self.promoted and value_cp >= goal.win_cp:
                    verdict = Assessment(
                        "sucesso", f"Promoveu com vantagem decisiva ({format_value(value_cp)}).", 1.0
                    )
                elif value_cp < goal.lost_win_cp:
                    verdict = Assessment(
                        "falha", f"A vitória escapou: a avaliação caiu para {format_value(value_cp)}.", 0.0
                    )
            elif value_cp < goal.lose_cp:
                verdict = Assessment(
                    "falha", f"A posição caiu para {format_value(value_cp)} (abaixo de −3).", 0.0
                )
            elif self.user_moves >= goal.hold_moves:
                verdict = Assessment(
                    "sucesso", f"Segurou {goal.hold_moves} lances sem cair abaixo de −3.", 1.0
                )
        if verdict is not None:
            self.result = verdict
            return verdict
        return Assessment("andamento", self._progress_text(value_cp), self.progress(board, value_cp))

    def progress(self, board: chess.Board, value_cp: int | None) -> float:
        goal = self.spec.goal
        if goal.kind == "empate":
            return min(1.0, self.user_moves / max(1, goal.hold_moves))
        if value_cp is not None and value_cp >= MATE_SCORE and self.worst_mate:
            n = (MATE_CP - value_cp) // 10
            return max(0.0, min(1.0, 1.0 - n / (self.worst_mate + 1)))
        pawns = board.pieces(chess.PAWN, self.spec.user)
        if pawns:
            ranks = [
                chess.square_rank(sq) if self.spec.user == chess.WHITE else 7 - chess.square_rank(sq)
                for sq in pawns
            ]
            return max(0.0, min(1.0, (max(ranks) - 1) / 6))
        return 0.0

    def _progress_text(self, value_cp: int | None) -> str:
        goal = self.spec.goal
        ev = f" Avaliação (você): {format_value(value_cp)}." if value_cp is not None else ""
        if goal.kind == "empate":
            return f"Segurando: {self.user_moves}/{goal.hold_moves} lances.{ev}"
        return f"{self.user_moves} lance(s) jogado(s).{ev}"
