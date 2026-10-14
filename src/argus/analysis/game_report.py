"""Análise de UMA partida: avaliação, qualidade, fase e categoria de erro de cada lance.

Cada posição da linha principal é analisada uma vez (a análise da posição depois do lance N é a
de antes do lance N+1) e o lance é julgado por ``coach.review_move``.

**Perda efetiva.** As avaliações são limitadas a ±1000 cp antes da subtração (convenção do ACPL):
passar de +25 para +12 não é erro. Mates seguem a regra do Lichess: perder um mate forçado e ficar
acima de +10 conta 100 cp (imprecisão), acima de +7 conta 200 (erro), senão erro grave; permitir um
mate a partir de −10/−7 é simétrico. A qualidade exibida é ``coach.classify_loss`` dessa perda (ou
"melhor lance" quando o lance jogado é o do motor) — idêntica à de ``review_move`` sempre que as
duas avaliações ficam dentro de ±10 peões. A precisão (fórmula do Lichess em ``chess.summary``)
continua calculada com as avaliações brutas de ``review_move``. Se a linha MultiPV do próprio lance
jogado já prova um mate forçado, vale esse valor (a análise da posição seguinte só não o enxergou).

**Fases** (na posição ANTES do lance): abertura se a posição ainda está no livro de aberturas;
senão final se o material de peças (sem reis e peões; cavalo/bispo 3, torre 5, dama 9) somar
≤ 13 pontos nos dois lados juntos ou se CADA lado tiver ≤ 2 peças maiores/menores; senão abertura
até o 20º meio-lance da partida; senão meio-jogo.

**Categorias de erro** (só para perda efetiva ≥ 80 cp), na ordem de prioridade:

1. ``mate perdido`` — havia mate forçado para quem jogou e o lance o deixou escapar;
2. ``tática perdida`` — perda ≥ 150 e o melhor lance era garfo, cravada, mate, sacrifício
   (``move_tags``), captura que ganha material (SEE ≥ 1 peão) ou a linha do motor ganha ≥ 2 peões
   de material (pega ataques descobertos e espetos que as etiquetas não veem); não conta se o lance
   jogado captura na mesma casa que o melhor (achou a tática, errou a peça);
3. ``peça pendurada`` — a melhor resposta do adversário é uma captura e o saldo do lance mais essa
   captura (com as recapturas, SEE) é ≤ −200 cp para quem jogou;
4. ``erro de abertura`` / ``erro de final`` / ``imprecisão posicional`` — pela fase.
"""

from __future__ import annotations

import enum
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Protocol

import chess
import chess.pgn

from argus.analysis.tactics import (
    best_capture_see,
    immediate_gain,
    line_material_gain,
    piece_count,
    piece_material,
    see,
)
from argus.chess.analysis import AnalysisProfile
from argus.chess.coach import MATE_CP, MoveQuality, MoveReview, classify_loss, line_cp_white, pov, review_move
from argus.chess.move_tags import Tag, move_tags
from argus.chess.openings import Opening, OpeningBook, default_book
from argus.chess.strength import line_value
from argus.chess.summary import GameSummary, move_accuracy, summarize, win_pct
from argus.domain.types import EngineAnalysis

ERROR_MIN_CP = 80  # perda mínima para receber categoria de erro
TACTIC_MIN_CP = 150  # "tática perdida" e exercícios
HANGING_MIN_CP = 200  # saldo de material da "peça pendurada"
TACTIC_GAIN_CP = 200  # ganho de material na linha do motor que caracteriza tática
OPENING_MAX_PLY = 20
ENDGAME_MAX_POINTS = 13
ENDGAME_MAX_PIECES = 2
EVAL_CAP_CP = 1000
MATE_ZONE = MATE_CP - 1000  # |valor| acima disso = mate forçado

ProgressFn = Callable[[int, int, str], None]
CancelFlag = threading.Event | Callable[[], bool] | None


class Phase(enum.StrEnum):
    OPENING = "abertura"
    MIDDLEGAME = "meio-jogo"
    ENDGAME = "final"


class ErrorCategory(enum.StrEnum):
    MISSED_MATE = "mate perdido"
    MISSED_TACTIC = "tática perdida"
    HANGING_PIECE = "peça pendurada"
    OPENING_ERROR = "erro de abertura"
    ENDGAME_ERROR = "erro de final"
    POSITIONAL = "imprecisão posicional"


PHASE_ERROR = {
    Phase.OPENING: ErrorCategory.OPENING_ERROR,
    Phase.MIDDLEGAME: ErrorCategory.POSITIONAL,
    Phase.ENDGAME: ErrorCategory.ENDGAME_ERROR,
}
_TACTIC_TAGS = frozenset({Tag.MATE, Tag.FORK, Tag.PIN, Tag.SACRIFICE})


class AnalysisEngine(Protocol):
    """O que a análise precisa do motor (``StockfishClient`` cumpre; testes usam motores falsos)."""

    def analyse(self, board: chess.Board, position_id: str, profile: AnalysisProfile) -> EngineAnalysis: ...


# ================================================================== regras
def game_ply(board: chess.Board) -> int:
    """Número (1 = 1º lance das Brancas) do meio-lance que será jogado em ``board``."""
    return 2 * (board.fullmove_number - 1) + (1 if board.turn == chess.WHITE else 2)


def is_endgame(board: chess.Board) -> bool:
    total = piece_material(board, chess.WHITE) + piece_material(board, chess.BLACK)
    few = all(piece_count(board, c) <= ENDGAME_MAX_PIECES for c in (chess.WHITE, chess.BLACK))
    return total <= ENDGAME_MAX_POINTS or few


def classify_phase(board: chess.Board, in_book: bool = False) -> Phase:
    """Fase da posição ``board`` (antes do lance); ``in_book``: posição ainda no livro."""
    if in_book:
        return Phase.OPENING
    if is_endgame(board):
        return Phase.ENDGAME
    if game_ply(board) <= OPENING_MAX_PLY:
        return Phase.OPENING
    return Phase.MIDDLEGAME


def _cap(v: int) -> int:
    return max(-EVAL_CAP_CP, min(EVAL_CAP_CP, v))


def effective_loss(before_pov: int, after_pov: int) -> int:
    """Perda (cp) de quem jogou com avaliações limitadas a ±1000 e regras de mate (ver módulo)."""
    loss = max(0, _cap(before_pov) - _cap(after_pov))
    if before_pov >= MATE_ZONE > after_pov:  # tinha mate forçado e deixou escapar
        loss = max(loss, 100 if after_pov > 999 else 200 if after_pov > 700 else 301)
    if after_pov <= -MATE_ZONE < before_pov:  # permitiu um mate forçado
        loss = max(loss, 100 if before_pov < -999 else 200 if before_pov < -700 else 301)
    return loss


def _missed_tactic(board: chess.Board, played: chess.Move, best: chess.Move, pv: tuple[str, ...]) -> bool:
    if best == played:
        return False
    tags = set(move_tags(board, best))
    motif = bool(tags & _TACTIC_TAGS)
    wins_capture = board.is_capture(best) and see(board, best) >= 100
    line_gain = line_material_gain(board, pv, board.turn) >= TACTIC_GAIN_CP if pv else False
    if not (motif or wins_capture or line_gain):
        return False
    # Capturou na mesma casa com outra peça: viu a tática, escolheu mal a execução.
    return not (board.is_capture(best) and board.is_capture(played) and played.to_square == best.to_square)


def _hangs_material(board: chess.Board, move: chess.Move, after: EngineAnalysis | None) -> bool:
    board_after = board.copy(stack=False)
    board_after.push(move)
    if board_after.is_game_over():
        return False
    if after is not None and after.best_move_uci:
        reply = chess.Move.from_uci(after.best_move_uci)
        if reply not in board_after.legal_moves or not board_after.is_capture(reply):
            return False
        reply_gain = see(board_after, reply)
    else:  # sem análise da resposta: a captura de maior saldo
        _mv, reply_gain = best_capture_see(board_after)
    return immediate_gain(board, move) - reply_gain <= -HANGING_MIN_CP


def categorize(
    board: chess.Board,
    move: chess.Move,
    phase: Phase,
    loss_cp: int | None,
    before_pov: int | None,
    after_pov: int | None,
    before: EngineAnalysis | None,
    after: EngineAnalysis | None,
) -> ErrorCategory | None:
    """Categoria do erro (``None`` abaixo de 80 cp ou sem análise). Regras no docstring do módulo."""
    if loss_cp is None or loss_cp < ERROR_MIN_CP or before_pov is None or after_pov is None:
        return None
    if before_pov >= MATE_ZONE > after_pov:
        return ErrorCategory.MISSED_MATE
    if before is not None and before.best_move_uci and loss_cp >= TACTIC_MIN_CP:
        best = chess.Move.from_uci(before.best_move_uci)
        pv = before.lines[0].moves_uci if before.lines else ()
        if best in board.legal_moves and _missed_tactic(board, move, best, pv):
            return ErrorCategory.MISSED_TACTIC
    if _hangs_material(board, move, after):
        return ErrorCategory.HANGING_PIECE
    return PHASE_ERROR[phase]


# =================================================================== cache
class AnalysisCache:
    """Cache de análises por posição (FEN sem relógios), seguro entre threads.

    Uma análise guardada serve para pedidos com tempo e MultiPV menores ou iguais. Posições
    repetidas e com relógio de 50 lances alto têm chave própria (o motor as avalia diferente).
    """

    def __init__(self, max_entries: int = 100_000) -> None:
        self.max_entries = max_entries
        self._data: dict[str, tuple[float, int, EngineAnalysis]] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def key(board: chess.Board) -> str:
        k = board.epd()
        if board.is_repetition(2):
            k += " rep"
        if board.halfmove_clock >= 80:
            k += f" hm{board.halfmove_clock}"
        return k

    def get(self, board: chess.Board, time_s: float, multipv: int) -> EngineAnalysis | None:
        need = min(multipv, board.legal_moves.count())
        with self._lock:
            entry = self._data.get(self.key(board))
            if entry is not None and entry[0] >= time_s - 1e-9 and entry[1] >= need:
                self.hits += 1
                return entry[2]
            self.misses += 1
        return None

    def put(self, board: chess.Board, time_s: float, multipv: int, analysis: EngineAnalysis) -> None:
        if not analysis.complete:
            return  # análise interrompida nunca entra no cache
        key = self.key(board)
        with self._lock:
            cur = self._data.get(key)
            if cur is not None and (cur[0] > time_s or cur[1] > multipv):
                return
            self._data[key] = (time_s, multipv, analysis)
            while len(self._data) > self.max_entries:
                self._data.pop(next(iter(self._data)))

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.hits = self.misses = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


# ============================================================== resultados
@dataclass(frozen=True)
class MoveAnalysis:
    ply: int  # 1 = primeiro meio-lance da partida analisada
    move_uci: str
    san: str
    color: chess.Color  # quem jogou
    fen_before: str
    fullmove: int
    phase: Phase
    eval_before: int | None  # perspectiva de quem jogou (mate -> ±MATE_CP ajustado)
    eval_after: int | None
    best_uci: str | None
    best_san: str | None
    best_pv_san: tuple[str, ...]
    best_pv_uci: tuple[str, ...]
    candidates: tuple[tuple[str, int], ...]  # (lance, valor para quem jogou) das linhas MultiPV
    loss_cp: int | None  # perda efetiva (ver módulo)
    raw_loss_cp: int | None  # perda de ``review_move`` sem limite
    quality: MoveQuality
    tags: tuple[Tag, ...]
    category: ErrorCategory | None
    accuracy: float | None  # precisão do lance (0–100)
    win_drop: float | None  # queda da chance de vitória de quem jogou (pontos percentuais)
    in_book: bool

    @property
    def is_error(self) -> bool:
        return self.category is not None

    def move_text(self) -> str:
        dots = "." if self.color == chess.WHITE else "…"
        return f"{self.fullmove}{dots}{self.san}"

    def accepted_moves(self, accept_cp: int = 50) -> list[str]:
        """Melhor lance + linhas MultiPV a até ``accept_cp`` dele (para exercícios)."""
        if not self.best_uci:
            return []
        out = [self.best_uci]
        best_v = self.candidates[0][1] if self.candidates else None
        for uci, v in self.candidates[1:]:
            if best_v is not None and best_v - v <= accept_cp and uci not in out:
                out.append(uci)
        return out


@dataclass
class GameReport:
    index: int
    headers: dict[str, str]
    player_color: chess.Color | None  # None = os dois lados
    start_fen: str
    moves: list[MoveAnalysis]
    evals_white: list[tuple[int, int]]  # (ply, avaliação das Brancas) — ply 0 = posição inicial
    summary: GameSummary
    opening: Opening | None
    complete: bool
    plies: int  # meios-lances da partida (mesmo que a análise tenha parado antes)
    reviews: dict[int, MoveReview] = field(default_factory=dict, repr=False)

    @property
    def white(self) -> str:
        return self.headers.get("White", "?") or "?"

    @property
    def black(self) -> str:
        return self.headers.get("Black", "?") or "?"

    @property
    def result(self) -> str:
        return self.headers.get("Result", "*") or "*"

    @property
    def date(self) -> str:
        return self.headers.get("Date", "") or ""

    @property
    def player_name(self) -> str | None:
        if self.player_color is None:
            return None
        return self.white if self.player_color == chess.WHITE else self.black

    def label(self) -> str:
        return f"{self.white} × {self.black} ({self.result})"

    @property
    def opening_family(self) -> str:
        if self.opening is None:
            return "Sem abertura identificada"
        return self.opening.name.split(":")[0].strip()

    def player_moves(self) -> list[MoveAnalysis]:
        return [m for m in self.moves if self.player_color is None or m.color == self.player_color]

    def errors(self) -> list[MoveAnalysis]:
        return [m for m in self.player_moves() if m.category is not None]

    @property
    def accuracy(self) -> float | None:
        """Precisão do jogador (ou média dos dois lados quando não há jogador)."""
        if self.player_color is not None:
            return self.summary.accuracy.get(self.player_color)
        vals = [a for a in self.summary.accuracy.values() if a is not None]
        return sum(vals) / len(vals) if vals else None

    @property
    def score(self) -> float | None:
        """Pontos do jogador pelo resultado (1, ½, 0); None sem jogador ou partida sem resultado."""
        if self.player_color is None:
            return None
        res = self.result
        if res == "1/2-1/2":
            return 0.5
        if res == "1-0":
            return 1.0 if self.player_color == chess.WHITE else 0.0
        if res == "0-1":
            return 1.0 if self.player_color == chess.BLACK else 0.0
        return None

    def chart_points(self, perspective: chess.Color | None = None) -> list[tuple[int, int]]:
        """Avaliação por meio-lance na perspectiva de ``perspective`` (padrão: jogador ou Brancas)."""
        color = perspective if perspective is not None else (self.player_color or chess.WHITE)
        return [(ply, pov(cp, color)) for ply, cp in self.evals_white]


# ================================================================ análise
def is_cancelled(cancel: CancelFlag) -> bool:
    if cancel is None:
        return False
    if isinstance(cancel, threading.Event):
        return cancel.is_set()
    return bool(cancel())


def _norm(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return " ".join(text.casefold().replace(",", " ").split())


def match_player(headers: chess.pgn.Headers | dict[str, str], name: str) -> chess.Color | None:
    """Cor do jogador ``name`` nos cabeçalhos White/Black (igualdade sem acentos/caixa; senão
    contido em exatamente um dos lados). None se não estiver na partida (ou for ambíguo)."""
    want = _norm(name)
    if not want:
        return None
    sides = {
        chess.WHITE: _norm(headers.get("White", "") or ""),
        chess.BLACK: _norm(headers.get("Black", "") or ""),
    }
    exact = [c for c, n in sides.items() if n == want]
    if len(exact) == 1:
        return exact[0]
    partial = [c for c, n in sides.items() if n and (want in n or set(want.split()) <= set(n.split()))]
    return partial[0] if len(partial) == 1 else None


def _empty_analysis(position_id: str, board: chess.Board) -> EngineAnalysis:
    return EngineAnalysis(position_id, board.fen(), (), 0, 0, 0, 0.0, None, True)


def _position_eval_white(board: chess.Board, analysis: EngineAnalysis | None) -> int | None:
    if board.is_checkmate():
        return -MATE_CP if board.turn == chess.WHITE else MATE_CP
    if board.is_game_over(claim_draw=True):
        return 0
    return line_cp_white(analysis) if analysis is not None else None


def _analyse_position(
    engine: AnalysisEngine,
    board: chess.Board,
    position_id: str,
    profile: AnalysisProfile,
    cache: AnalysisCache | None,
) -> EngineAnalysis:
    if board.is_game_over():
        return _empty_analysis(position_id, board)
    if cache is not None:
        hit = cache.get(board, profile.time_s, profile.multipv)
        if hit is not None:
            return hit
    result = engine.analyse(board, position_id, profile)
    if cache is not None:
        cache.put(board, profile.time_s, profile.multipv, result)
    return result


def _book_move(book: OpeningBook | None, board: chess.Board, move: chess.Move, in_book: bool) -> bool:
    if book is None or not in_book:
        return False
    return any(k.move_uci == move.uci() for k in book.known_moves(board, max_examples=1))


def _move_analysis(
    board: chess.Board,
    move: chess.Move,
    ply: int,
    before: EngineAnalysis,
    after: EngineAnalysis | None,
    book: OpeningBook | None,
) -> tuple[MoveAnalysis, MoveReview]:
    color = board.turn
    review = review_move(board, move, ply, before, after)
    before_white = line_cp_white(before)
    after_white = review.eval_after_white
    before_pov = pov(before_white, color) if before_white is not None else None
    after_pov = pov(after_white, color) if after_white is not None else None
    candidates = tuple(
        (line.moves_uci[0], v)
        for line in before.lines
        if line.moves_uci and (v := line_value(line, color)) is not None
    )
    played_v = dict(candidates).get(move.uci())
    if played_v is not None and played_v >= MATE_ZONE and (after_pov is None or after_pov < MATE_ZONE):
        # A linha MultiPV do próprio lance prova um mate forçado: a análise da posição seguinte
        # só não o enxergou (horizonte da busca). O mate não foi perdido.
        after_pov = played_v
    if review.quality == MoveQuality.BEST:
        loss: int | None = 0
        quality = MoveQuality.BEST
    elif before_pov is None or after_pov is None:
        loss, quality = None, MoveQuality.UNKNOWN
    else:
        loss = effective_loss(before_pov, after_pov)
        quality = classify_loss(loss)
    in_book = book.in_book(board) if book is not None else False
    phase = classify_phase(board, in_book)
    category = categorize(board, move, phase, loss, before_pov, after_pov, before, after)
    tags = list(move_tags(board, move))
    if loss is not None and loss >= TACTIC_MIN_CP and Tag.SACRIFICE in tags:
        tags[tags.index(Tag.SACRIFICE)] = Tag.HANGS  # o "sacrifício" só perdeu material
    if category == ErrorCategory.HANGING_PIECE and Tag.HANGS not in tags:
        tags.append(Tag.HANGS)
    if _book_move(book, board, move, in_book):
        tags.insert(0, Tag.BOOK)
    accuracy = win_drop = None
    if before_pov is not None and after_pov is not None:
        # mesma conta de ``summary.summarize`` (melhor lance = 100%)
        wa = win_pct(after_pov)
        wb = wa if quality == MoveQuality.BEST else win_pct(before_pov)
        accuracy = move_accuracy(wb, wa)
        win_drop = wb - wa
    first = before.lines[0] if before.lines else None
    ma = MoveAnalysis(
        ply=ply,
        move_uci=move.uci(),
        san=review.san,
        color=color,
        fen_before=board.fen(),
        fullmove=board.fullmove_number,
        phase=phase,
        eval_before=before_pov,
        eval_after=after_pov,
        best_uci=review.best_uci,
        best_san=review.best_san,
        best_pv_san=first.san[:10] if first else (),
        best_pv_uci=first.moves_uci[:10] if first else (),
        candidates=candidates,
        loss_cp=loss,
        raw_loss_cp=review.loss_cp,
        quality=quality,
        tags=tuple(dict.fromkeys(tags)),
        category=category,
        accuracy=accuracy,
        win_drop=win_drop,
        in_book=in_book,
    )
    # O resumo conta a qualidade ajustada; perda e avaliação brutas mantêm a precisão exata.
    return ma, replace(review, quality=quality)


def resolve_player(
    headers: chess.pgn.Headers | dict[str, str],
    player_color: chess.Color | None,
    player_name: str | None,
) -> chess.Color | None:
    if player_color is not None:
        return player_color
    if player_name:
        color = match_player(headers, player_name)
        if color is None:
            raise ValueError(f"{player_name!r} não joga nesta partida")
        return color
    return None


def analyze_game(
    game: chess.pgn.Game,
    engine: AnalysisEngine,
    player_color: chess.Color | None = None,
    player_name: str | None = None,
    time_s: float = 0.1,
    multipv: int = 2,
    cancel: CancelFlag = None,
    progress: ProgressFn | None = None,
    cache: AnalysisCache | None = None,
    book: OpeningBook | None = None,
    index: int = 0,
) -> GameReport:
    """Analisa a linha principal de ``game``. ``player_color`` ou ``player_name`` (cabeçalhos
    White/Black) escolhem de quem são os lances agregados; sem nenhum, os dois lados contam.

    ``progress(feitos, total, rótulo)`` é chamado a cada posição; ``cancel`` (Event ou função)
    interrompe entre posições — o relatório volta com ``complete=False`` e os lances já julgados.
    ``book``: livro de aberturas (padrão: ``default_book()``, carregado na 1ª chamada).
    """
    headers = dict(game.headers)
    color = resolve_player(game.headers, player_color, player_name)
    if book is None:
        book = default_book()
    live = game.board()  # com o histórico completo: o motor precisa dele para ver repetições
    start_fen = live.fen()
    moves = list(game.mainline_moves())
    positions = [live.copy(stack=False)]
    profile = AnalysisProfile("análise de partida", time_s, max(1, multipv))
    label = f"{headers.get('White', '?')} × {headers.get('Black', '?')}"
    analyses: list[EngineAnalysis | None] = [None] * (len(moves) + 1)
    evals: list[tuple[int, int]] = []
    complete = True
    for i in range(len(moves) + 1):
        if i > 0:
            live.push(moves[i - 1])
            positions.append(live.copy(stack=False))
        if is_cancelled(cancel):
            complete = False
            break
        a = _analyse_position(engine, live.copy(), f"{index}:{i}", profile, cache)
        if not a.complete:  # o motor foi interrompido no meio desta posição
            complete = False
            break
        analyses[i] = a
        v = _position_eval_white(live, a)
        if v is not None:
            evals.append((i, v))
        if progress is not None:
            progress(i + 1, len(moves) + 1, label)
    report_moves: list[MoveAnalysis] = []
    reviews: dict[int, MoveReview] = {}
    for i, mv in enumerate(moves):
        before = analyses[i]
        if before is None:
            break
        ma, rv = _move_analysis(positions[i], mv, i + 1, before, analyses[i + 1], book)
        report_moves.append(ma)
        reviews[i + 1] = rv
    opening = book.identify(game.end().board()) if book is not None else None
    return GameReport(
        index=index,
        headers=headers,
        player_color=color,
        start_fen=start_fen,
        moves=report_moves,
        evals_white=evals,
        summary=summarize(reviews, headers.get("Result", "*")),
        opening=opening,
        complete=complete,
        plies=len(moves),
        reviews=reviews,
    )
