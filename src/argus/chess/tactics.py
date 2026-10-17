"""Táticas de vários lances: detecção com o motor, solução, temas e dificuldade estimada.

* ``find_tactic``: a posição tem um lance ÚNICO (MultiPV 2: o melhor fica ``gap_cp`` acima do 2º,
  ou é o único que mantém um mate forçado) que é forçante ou ganha material, e quem joga fica
  claramente melhor? Se sim, monta a solução: lance do jogador, melhor resposta do adversário,
  próximo lance do jogador SÓ se também for único — senão a solução termina ali. Passos finais
  forçados (um só lance legal) são cortados: não há o que achar neles.
* ``tactic_themes``: mate em N, garfo, cravada, sacrifício, peça pendurada, promoção, ataque
  descoberto, o resultado (ganho de material / vantagem) e o tipo de final.
* ``estimate_rating``: com um modelo humano (Maia 1500), a chance ``p`` de um jogador ~1500 achar o
  1º lance vira rating pela fórmula do Elo; sem modelo, heurística pelo tipo do 1º lance (ADR 0015).
* ``harvest_game``: varre as posições de uma partida e devolve as táticas (sem repetir a mesma
  combinação quando a partida seguiu a solução).

Avaliações em centipeões do ponto de vista de quem resolve; mates viram ±``MATE_CP`` ajustado e são
limitadas a ±10 peões antes de comparar (convenção do ADR 0013: +15 contra +12 não é "lance único").
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

import chess

from argus.analysis.tactics import PIECE_CP, line_material_gain, piece_count, piece_material, see
from argus.chess.analysis import AnalysisProfile
from argus.chess.coach import MATE_CP
from argus.chess.human_model import HumanModel
from argus.chess.move_tags import Tag, move_tags
from argus.chess.strength import line_value
from argus.domain.types import EngineAnalysis, EngineLine

log = logging.getLogger(__name__)

CLAMP_CP = 1000  # avaliações limitadas a ±10 peões antes de comparar
MATE_SCORE = MATE_CP - 1000  # a partir daqui o valor é mate
MIN_ADVANTAGE_CP = 200  # depois do 1º lance quem resolve precisa estar claramente melhor
MATERIAL_GAIN_CP = 200  # lance não forçante só conta se a linha ganhar ≥ 2 peões de material
# posição que já estava decidida antes do lance do adversário (≥ +5 para quem resolve) não vira
# exercício: a "virada" ali é só oscilação da análise curta (revisão adversarial, ADR 0015)
DECIDED_CP = 500
RATING_MIN, RATING_MAX = 600.0, 2600.0
EXTRA_MOVE_RATING = 150.0  # cada lance a mais do jogador na solução
RATER_RATING = 1500  # rating do modelo humano usado na estimativa (Maia 1500)
# Heurística sem Maia ficava, em mediana, 361 abaixo da estimativa pela Maia (31 táticas, ADR 0015)
HEURISTIC_SHIFT = 350.0
FORCING_TAGS = frozenset({Tag.CAPTURE, Tag.CHECK, Tag.FORK, Tag.PIN, Tag.MATE, Tag.SACRIFICE, Tag.PROMOTION})


class TacticEngine(Protocol):
    """O que a detecção precisa do motor (``StockfishClient`` serve; os testes usam um falso)."""

    def analyse(self, board: chess.Board, position_id: str, profile: AnalysisProfile) -> EngineAnalysis: ...


@dataclass(frozen=True)
class Tactic:
    fen: str
    solution: tuple[str, ...]  # UCI, lances alternados: jogador, resposta, jogador, …
    themes: tuple[str, ...]
    rating: float
    value_cp: int  # avaliação depois do 1º lance (perspectiva de quem resolve)
    gap_cp: int  # vantagem do 1º lance sobre o 2º melhor (limitada a ±10 peões)
    accepted: tuple[str, ...]  # lances aceitos no 1º passo (mate em 1: todos os mates)
    rating_by: str = "heurística"  # "Maia 1500" quando estimado pelo modelo humano
    ply: int | None = None  # meio-lance da partida colhida (0 = posição inicial)
    played_uci: str | None = None  # o que foi jogado na partida nesta posição

    @property
    def player_moves(self) -> int:
        return (len(self.solution) + 1) // 2

    @property
    def theme(self) -> str:
        return ",".join(self.themes)

    @property
    def mate_in(self) -> int | None:
        board = chess.Board(self.fen)
        for uci in self.solution:
            board.push(chess.Move.from_uci(uci))
        return self.player_moves if board.is_checkmate() else None

    def san_line(self) -> str:
        board = chess.Board(self.fen)
        return board.variation_san([chess.Move.from_uci(u) for u in self.solution])


@dataclass(frozen=True)
class _Step:
    best: EngineLine
    value: int  # valor do melhor lance para quem joga
    gap: int
    unique: bool
    forced: bool  # só havia um lance legal


def _clamp(v: int) -> int:
    return max(-CLAMP_CP, min(CLAMP_CP, v))


def _step(board: chess.Board, analysis: EngineAnalysis, gap_cp: int) -> _Step | None:
    """O melhor lance desta posição é único? (MultiPV 2 em ``analysis``)."""
    if not analysis.lines or not analysis.lines[0].moves_uci:
        return None
    best = analysis.lines[0]
    v1 = line_value(best, board.turn)
    if v1 is None:
        return None
    if board.legal_moves.count() == 1:
        return _Step(best, v1, 2 * CLAMP_CP, True, True)
    second = analysis.lines[1] if len(analysis.lines) > 1 else None
    v2 = line_value(second, board.turn) if second is not None and second.moves_uci else None
    if v2 is None:  # sem a 2ª linha não dá para provar que o lance é único
        return _Step(best, v1, 0, False, False)
    gap = _clamp(v1) - _clamp(v2)
    if v1 >= MATE_SCORE:
        # mate: no mate em 1 qualquer mate vale (o exercício aceita todos), então sempre conta;
        # senão a alternativa precisa NÃO manter o mate E ficar ``gap_cp`` atrás pelo valor
        # limitado — "mate contra +12" não é lance único (a análise mais funda costuma achar
        # mate nos dois)
        unique = (best.mate is not None and abs(best.mate) == 1) or (v2 < MATE_SCORE and gap >= gap_cp)
    else:
        unique = gap >= gap_cp
    return _Step(best, v1, gap, unique, False)


def _gives_mate(board: chess.Board, move: chess.Move) -> bool:
    board.push(move)
    try:
        return board.is_checkmate()
    finally:
        board.pop()


def mating_moves(board: chess.Board) -> list[str]:
    """Todos os lances que dão xeque-mate imediato (o exercício aceita qualquer um)."""
    return [m.uci() for m in board.legal_moves if board.gives_check(m) and _gives_mate(board, m)]


def _hanging_capture(board: chess.Board, move: chess.Move) -> bool:
    """Captura de peça (não peão) que fica de graça: nenhuma recaptura compensa (SEE = valor)."""
    if not board.is_capture(move) or board.is_en_passant(move):
        return False
    victim = board.piece_type_at(move.to_square)
    if victim is None or victim in (chess.PAWN, chess.KING):
        return False
    return see(board, move) >= PIECE_CP[victim]


def _discovered_attack(board: chess.Board, move: chess.Move) -> bool:
    """O lance abre a linha de OUTRA peça (bispo, torre, dama) contra rei ou peça adversária."""
    color = board.turn
    after = board.copy(stack=False)
    after.push(move)
    for sq in chess.SquareSet(after.occupied_co[not color]):
        if after.piece_type_at(sq) == chess.PAWN:
            continue
        before = board.attackers(color, sq)
        for a in after.attackers(color, sq):
            if a == move.to_square or a in before:
                continue
            if after.piece_type_at(a) in (chess.BISHOP, chess.ROOK, chess.QUEEN) and (
                chess.BB_SQUARES[move.from_square] & chess.between(a, sq)
            ):
                return True
    return False


def _backward(board: chess.Board, move: chess.Move) -> bool:
    """Lance de peça "para trás" (rumo ao próprio campo): reconhecidamente difícil de enxergar."""
    if board.piece_type_at(move.from_square) in (chess.PAWN, chess.KING, None):
        return False
    df = chess.square_rank(move.to_square) - chess.square_rank(move.from_square)
    return df < 0 if board.turn == chess.WHITE else df > 0


def endgame_theme(board: chess.Board) -> str:
    """ "final de peões/torre/dama/peças menores" (ou "final") se a posição já é um final.

    Final pela regra do ADR 0013: material de peças (sem reis e peões; C/B 3, T 5, D 9) ≤ 13 nos
    dois lados, ou cada lado com ≤ 2 peças maiores/menores.
    """
    kinds = {
        pt
        for pt in (chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN)
        if board.pieces(pt, chess.WHITE) or board.pieces(pt, chess.BLACK)
    }
    if not kinds:
        return "final de peões"
    by_material = all(piece_material(board, c) <= 13 for c in chess.COLORS)
    by_count = all(piece_count(board, c) <= 2 for c in chess.COLORS)
    if not (by_material or by_count):
        return ""
    if kinds == {chess.ROOK}:
        return "final de torre"
    if kinds == {chess.QUEEN}:
        return "final de dama"
    if kinds <= {chess.KNIGHT, chess.BISHOP}:
        return "final de peças menores"
    return "final"


def tactic_themes(board: chess.Board, solution: Sequence[str]) -> tuple[str, ...]:
    """Temas da solução (lances do jogador nas posições pares de ``solution``)."""
    themes: list[str] = []

    def add(t: str) -> None:
        if t and t not in themes:
            themes.append(t)

    color = board.turn
    b = board.copy(stack=False)
    for i, uci in enumerate(solution):
        mv = chess.Move.from_uci(uci)
        if i % 2 == 0:
            tags = move_tags(b, mv)
            if i == 0 and _hanging_capture(b, mv):
                add("peça pendurada")
            if Tag.SACRIFICE in tags:
                add("sacrifício")
            if Tag.FORK in tags:
                add("garfo")
            if Tag.PIN in tags:
                add("cravada")
            if _discovered_attack(b, mv):
                add("ataque descoberto")
            if mv.promotion:
                add("promoção")
        b.push(mv)
    if b.is_checkmate():
        themes.insert(0, f"mate em {(len(solution) + 1) // 2}")
    else:
        n = len(solution)
        gain = line_material_gain(board, list(solution), color, min_plies=n, max_plies=n)
        add("ganho de material" if gain >= MATERIAL_GAIN_CP else "vantagem")
    add(endgame_theme(board))
    return tuple(themes)


def _heuristic_rating(board: chess.Board, move: chess.Move) -> float:
    """Sem modelo humano: dificuldade pelo tipo do 1º lance.

    A ordem (mate em 1 < peça de graça < captura < xeque < lance tranquilo; +200 sacrifício, +100
    lance para trás) é heurística; o deslocamento ``HEURISTIC_SHIFT`` põe a escala na da estimativa
    pela Maia 1500 (medido em 31 táticas da fábrica, ver ADR 0015). Não validada contra pessoas.
    """
    if _gives_mate(board, move):
        base = 900.0  # mate em 1: o padrão mais visível
    elif _hanging_capture(board, move):
        base = 1000.0  # peça de graça
    elif board.is_capture(move):
        base = 1250.0
    elif board.gives_check(move):
        base = 1400.0
    else:
        base = 1650.0  # lance tranquilo: o mais difícil de ver
    if Tag.SACRIFICE in move_tags(board, move):
        base += 200.0
    if _backward(board, move):
        base += 100.0
    return base + HEURISTIC_SHIFT


def estimate_rating(
    board: chess.Board,
    solution: Sequence[str],
    accepted: Sequence[str] = (),
    rater: HumanModel | None = None,
    rater_rating: int = RATER_RATING,
) -> tuple[float, str]:
    """(rating, método). Com ``rater``: p = chance de o modelo jogar um lance aceito no 1º passo,
    rating = ``rater_rating`` + 400·log10((1−p)/p) limitado a 600–2600; +150 por lance extra."""
    extra = EXTRA_MOVE_RATING * ((len(solution) + 1) // 2 - 1)
    good = set(accepted) | {solution[0]}
    if rater is not None:
        try:
            dist = rater.reply_distribution(board)
        except Exception:  # modelo opcional (lc0) com problema: segue com a heurística
            log.exception("Modelo humano falhou na estimativa do exercício")
            dist = {}
        if dist:
            p = min(0.999, max(0.001, sum(dist.get(u, 0.0) for u in good)))
            base = rater_rating + 400.0 * math.log10((1.0 - p) / p)
            return round(max(RATING_MIN, min(RATING_MAX, base)) + extra), rater.name
    base = _heuristic_rating(board, chess.Move.from_uci(solution[0]))
    return round(max(RATING_MIN, min(RATING_MAX, base)) + extra), "heurística"


def find_tactic(
    board: chess.Board,
    engine: TacticEngine,
    time_s: float = 0.2,
    gap_cp: int = 150,
    max_solver_moves: int = 4,
    rater: HumanModel | None = None,
    prev_value_cp: int | None = None,
    analysis: EngineAnalysis | None = None,
    position_id: str = "tatica",
    verify_time_s: float | None = None,
) -> Tactic | None:
    """Tática a partir de ``board`` (quem joga resolve) ou ``None``.

    ``prev_value_cp``: avaliação (perspectiva de quem joga agora) ANTES do último lance do
    adversário. Se dada, exige uma virada de ≥ ``gap_cp`` — a oportunidade nasceu do lance dele;
    isso descarta recapturas óbvias e posições que já estavam ganhas. ``analysis``: análise MultiPV 2
    já feita desta posição (evita repeti-la ao varrer uma partida).

    ``verify_time_s``: confere cada candidato com análises mais longas antes de aceitá-lo (análises
    curtas oscilam: na revisão, ~15% dos exercícios da fábrica a 0,15 s não eram únicos a 5 s). O 1º
    lance precisa continuar o melhor e único, a posição anterior não pode já estar decidida, e a
    solução é cortada no primeiro passo que deixar de ser único. Candidatos são raros, então o custo
    é pequeno.
    """
    if board.is_game_over() or board.legal_moves.count() < 2:
        return None
    profile = AnalysisProfile("tatica", time_s, 2)
    first = analysis
    if first is None or len(first.lines) < 2:
        first = engine.analyse(board, f"{position_id}-0", profile)
    step = _step(board, first, gap_cp)
    if step is None or not step.unique or step.forced or step.value < MIN_ADVANTAGE_CP:
        return None
    if prev_value_cp is not None and (
        _clamp(step.value) - _clamp(prev_value_cp) < gap_cp or prev_value_cp >= DECIDED_CP
    ):
        return None
    color = board.turn
    move = chess.Move.from_uci(step.best.moves_uci[0])
    if move not in board.legal_moves:
        return None
    if not FORCING_TAGS.intersection(move_tags(board, move)):
        gain = line_material_gain(board, step.best.moves_uci, color)
        if gain < MATERIAL_GAIN_CP:
            return None

    solution = [move.uci()]
    forced = [False]
    mates = [_gives_mate(board, move)]
    b = board.copy()
    b.push(move)
    pv = list(step.best.moves_uci)
    while len(forced) < max_solver_moves and not b.is_game_over(claim_draw=True):
        reply = _reply(b, pv, engine, time_s, f"{position_id}-r{len(forced)}")
        if reply is None:
            break
        b.push(reply)
        if b.is_game_over(claim_draw=True):
            break
        nxt = _step(b, engine.analyse(b, f"{position_id}-{len(forced)}", profile), gap_cp)
        if nxt is None or not nxt.unique:
            break
        mv = chess.Move.from_uci(nxt.best.moves_uci[0])
        if mv not in b.legal_moves:
            break
        solution += [reply.uci(), mv.uci()]
        forced.append(nxt.forced)
        mates.append(_gives_mate(b, mv))
        b.push(mv)
        pv = list(nxt.best.moves_uci)
    # corta passos finais forçados (um só lance legal, sem ser o mate): nada a achar ali
    while len(forced) > 1 and forced[-1] and not mates[-1]:
        forced.pop()
        mates.pop()
        del solution[-2:]

    if verify_time_s is not None:
        kept = _verify(
            board, solution, mates, engine, verify_time_s, gap_cp, prev_value_cp is not None, position_id
        )
        if kept == 0:
            return None
        solution = solution[: 2 * kept - 1]
        mates = mates[:kept]
    accepted = tuple(mating_moves(board)) if mates[0] else (move.uci(),)
    rating, by = estimate_rating(board, solution, accepted, rater)
    return Tactic(
        board.fen(),
        tuple(solution),
        tactic_themes(board, solution),
        rating,
        step.value,
        step.gap,
        accepted,
        by,
    )


def _verify(
    board: chess.Board,
    solution: list[str],
    mates: list[bool],
    engine: TacticEngine,
    time_s: float,
    gap_cp: int,
    check_prev: bool,
    position_id: str,
) -> int:
    """Quantos lances do jogador da ``solution`` se mantêm com análises de ``time_s`` (0 = descarta).

    Lances que já dão mate não precisam de conferência (o exercício aceita qualquer mate)."""
    color = board.turn
    profile = AnalysisProfile("tatica-conferencia", time_s, 2)
    prev: int | None = None
    if check_prev and board.move_stack:
        before = board.copy()
        before.pop()
        a = engine.analyse(
            before, f"{position_id}-conf-antes", AnalysisProfile("tatica-conferencia", time_s, 1)
        )
        prev = line_value(a.lines[0], color) if a.lines else None
        if prev is not None and _clamp(prev) >= DECIDED_CP:
            return 0
    b = board.copy()
    kept = 0
    for i in range(0, len(solution), 2):
        mv = solution[i]
        if not mates[i // 2]:
            step = _step(b, engine.analyse(b, f"{position_id}-conf-{i}", profile), gap_cp)
            ok = step is not None and step.unique and step.best.moves_uci[0] == mv
            if i == 0:
                if not ok or step is None or step.value < MIN_ADVANTAGE_CP:
                    return 0
                if prev is not None and _clamp(step.value) - _clamp(prev) < gap_cp:
                    return 0
            elif not ok:
                break
        kept += 1
        b.push_uci(mv)
        if i + 1 < len(solution):
            b.push_uci(solution[i + 1])
    return kept


def _reply(
    board: chess.Board, pv: list[str], engine: TacticEngine, time_s: float, position_id: str
) -> chess.Move | None:
    """Melhor resposta do adversário: a da linha principal; se faltar, uma análise curta."""
    if len(pv) >= 2:
        mv = chess.Move.from_uci(pv[1])
        if mv in board.legal_moves:
            return mv
    a = engine.analyse(board, position_id, AnalysisProfile("tatica-resposta", time_s, 1))
    if a.best_move_uci is None:
        return None
    mv = chess.Move.from_uci(a.best_move_uci)
    return mv if mv in board.legal_moves else None


def harvest_game(
    board: chess.Board,
    engine: TacticEngine,
    time_s: float = 0.2,
    gap_cp: int = 150,
    max_solver_moves: int = 4,
    rater: HumanModel | None = None,
    stop: threading.Event | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    min_ply: int = 0,
    verify_time_s: float | None = None,
) -> list[Tactic]:
    """Táticas das posições da partida em ``board`` (seus lances em ``move_stack``).

    Cada posição é analisada uma vez (MultiPV 2); a avaliação dela vira o ``prev_value_cp`` da
    seguinte. Quando a partida seguiu a solução de uma tática achada, as posições do meio da
    combinação não viram exercícios repetidos.
    """
    moves = list(board.move_stack)
    replay = board.root()
    profile = AnalysisProfile("colheita", time_s, 2)
    found: list[Tactic] = []
    prev: int | None = None
    skip_until = -1
    total = len(moves) + 1
    for ply in range(total):
        if stop is not None and stop.is_set():
            break
        if on_progress is not None:
            on_progress(ply, total)
        value: int | None = None
        if not replay.is_game_over(claim_draw=True):
            a = engine.analyse(replay, f"colheita-{ply}", profile)
            value = line_value(a.lines[0], replay.turn) if a.lines else None
            if ply >= min_ply and ply > skip_until:
                t = find_tactic(
                    replay,
                    engine,
                    time_s,
                    gap_cp,
                    max_solver_moves,
                    rater,
                    prev,
                    a,
                    f"colheita-{ply}",
                    verify_time_s=verify_time_s,
                )
                if t is not None:
                    found.append(
                        replace(t, ply=ply, played_uci=moves[ply].uci() if ply < len(moves) else None)
                    )
                    j = 0
                    while (
                        j < len(t.solution) and ply + j < len(moves) and moves[ply + j].uci() == t.solution[j]
                    ):
                        j += 1
                    skip_until = ply + j - 1  # posições já dentro da combinação jogada
        prev = -value if value is not None else None
        if ply < len(moves):
            replay.push(moves[ply])
    return found
