"""Chances práticas: busca expectimax de 2 meios-lances contra um MODELO HUMANO.

O motor responde sempre com o melhor lance; uma pessoa, não. ``practical_chances`` mede, para cada
lance candidato meu, quanto ele vale contra a resposta PERFEITA (minimax) e quanto vale em média
contra as respostas que um humano provavelmente daria (esperança sobre o modelo humano):

1. candidatos = MultiPV ``k`` do motor na posição (os que perdem mais que ``max_own_loss_cp`` em
   relação ao melhor ficam de fora);
2. para cada candidato P1: distribuição de respostas = ``top_p(modelo(P1))``. Se o modelo não
   conhecer a posição (distribuição vazia), as respostas vêm do MultiPV do motor com softmax sobre
   a perda (``fallback_temperature_cp``) — e o resultado é marcado como ``fallback``;
3. cada resposta P2 é avaliada pelo motor (MultiPV 1) na posição resultante, já com a MINHA vez —
   o 1º lance dessa linha é a punição. A melhor resposta é a de menor valor para mim; a melhor
   resposta do motor entra sempre (com probabilidade 0 se o modelo não a considerar);
4. ``engine_cp`` = valor contra a melhor resposta; ``expected_cp`` = esperança contra o modelo;
   ``gain_cp`` = diferença; ``p_error`` = probabilidade de uma resposta que perde ≥ 150 cp;
   ``practical_cp = engine_cp + risk · gain_cp`` (0 = só o motor, 1 = só a esperança).

Complexidade: no pior caso (sem cache) ``1 + k·(1 + max_replies)`` avaliações do motor — a raiz,
mais, por candidato, a posição depois dele e uma por resposta. Com os valores padrão
(k=6, max_replies=8, 60 ms) são até 55 avaliações, ~3–4 s. O cache por FEN evita repetir posições
(desfazer/refazer no Planejador, transposições) e ``max_evals`` limita o total.

Valores de mate entram como ``MATE_CP`` (``strength.line_value``), mas na esperança cada valor
satura em ±``EXPECT_CAP_CP`` (10 peões): ganhar a dama ou dar mate valem o mesmo "ganho decisivo",
e um mate improvável não domina a média. O cache usa só o FEN (ignora o histórico de repetições).

Escopo: Planejador e bots do laboratório/torneio do próprio ARGUS. Nada aqui observa ou joga em
partidas de terceiros — ver ``docs/security_and_fair_play.md``.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable, Collection, MutableMapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

import chess

from argus.chess.analysis import AnalysisProfile
from argus.chess.coach import MATE_CP
from argus.chess.human_model import BlendModel, BookModel, HumanModel, MaiaModel, normalize, top_p
from argus.chess.strength import MoveChoice, MovePolicy, StrengthLevel, line_value, weigh_candidates
from argus.domain.types import EngineAnalysis

log = logging.getLogger(__name__)

ERROR_CP = 150  # uma resposta que perde isso (vs. a melhor) conta como erro
EXPECT_CAP_CP = 1000  # saturação dos valores na esperança (±10 peões)
TRAP_MIN_P_ERROR = 0.25
TRAP_MIN_GAIN_CP = 80
TRAP_MAX_OWN_LOSS_CP = 50


class TrapEngine(Protocol):
    """O que a busca precisa do motor (``StockfishClient`` serve; os testes usam um falso)."""

    def analyse(self, board: chess.Board, position_id: str, profile: AnalysisProfile) -> EngineAnalysis: ...


@dataclass(frozen=True)
class ReplyOutcome:
    """Uma resposta do adversário ao meu lance, avaliada do MEU ponto de vista."""

    uci: str
    san: str
    prob: float  # probabilidade segundo o modelo humano (ou o softmax do fallback)
    value_cp: int  # valor para mim depois da resposta (com a minha melhor continuação)
    loss_cp: float  # quanto a resposta perde para o adversário em relação à melhor (≥ 0)
    punish_uci: str | None  # meu melhor lance depois da resposta
    punish_san: str | None

    @property
    def is_error(self) -> bool:
        return self.loss_cp >= ERROR_CP


@dataclass(frozen=True)
class LikelyMistake:
    reply_uci: str
    reply_san: str
    prob: float
    punish_uci: str | None
    punish_san: str | None
    value_cp: int  # avaliação para mim depois da punição
    gain_cp: float  # quanto a mais do que contra a melhor resposta


@dataclass(frozen=True)
class TrapInfo:
    move_uci: str
    san: str
    engine_cp: int  # valor contra a resposta PERFEITA (minha perspectiva)
    expected_cp: float  # esperança contra o modelo humano
    gain_cp: float  # expected_cp − engine_cp (≥ 0)
    p_error: float  # chance de uma resposta que perde ≥ 150 cp
    likely_mistake: LikelyMistake | None
    practical_cp: float  # engine_cp + risk · gain_cp
    is_trap: bool
    own_loss_cp: int  # quanto o MEU lance perde para o melhor lance do motor
    best_reply_uci: str | None
    best_reply_san: str | None
    explanation: str
    replies: tuple[ReplyOutcome, ...] = ()
    fallback: bool = False  # respostas estimadas pelo motor (o modelo não conhecia a posição)
    partial: bool = False  # orçamento/cancelamento cortou parte das respostas
    root_cp: int | None = None  # valor do lance no MultiPV da raiz (None = lance incluído à parte)


def clip_cp(cp: float) -> float:
    return max(-EXPECT_CAP_CP, min(EXPECT_CAP_CP, cp))


def planned_evals(k: int, max_replies: int) -> int:
    """Teto de avaliações do motor de uma busca sem cache (raiz + k · (1 + respostas))."""
    return 1 + k * (1 + max_replies)


def pawns(cp: float) -> str:
    """Avaliação em peões no formato brasileiro (+2,4) ou "mate em N"."""
    if cp >= MATE_CP - 1000:
        n = round((MATE_CP - cp) / 10)
        return f"mate em {n}" if n > 0 else "mate"
    if cp <= -(MATE_CP - 1000):
        n = round((MATE_CP + cp) / 10)
        return f"leva mate em {n}" if n > 0 else "leva mate"
    return f"{cp / 100:+.1f}".replace(".", ",")


def pct(p: float) -> str:
    return f"{p * 100:.0f}%"


def explain(info: TrapInfo, against_me: bool = False) -> str:
    """Linha explicativa em pt-BR. ``against_me``: quem arma é o adversário e quem responde é você."""
    setter, victim = ("ele", "você") if against_me else ("você", "ele")
    lm = info.likely_mistake
    if lm is not None and lm.punish_san is None:  # a resposta errada encerra a partida (ex.: afogamento)
        text = f"Se {victim} jogar {lm.reply_san} ({pct(lm.prob)}), a partida termina ({pawns(lm.value_cp)})."
    elif lm is not None:
        verb = "ganha" if lm.value_cp >= ERROR_CP else "pune"
        text = (
            f"Se {victim} jogar {lm.reply_san} ({pct(lm.prob)}), {setter} {verb} com {lm.punish_san} "
            f"({pawns(lm.value_cp)})."
        )
    elif info.replies:
        top = max(info.replies, key=lambda r: r.prob)
        text = f"Nenhuma resposta provável perde 1,5 peão; a mais provável é {top.san} ({pct(top.prob)})."
    else:
        text = f"Fim de partida depois de {info.san} ({pawns(info.engine_cp)})."
    if info.best_reply_san and info.replies:
        text += f" Melhor defesa: {info.best_reply_san} ({pawns(info.engine_cp)})."
    if info.fallback:
        text += " Respostas estimadas pelo motor (o modelo humano não conhece a posição)."
    return text


class _Evaluator:
    """Avaliações com cache por FEN, orçamento total e cancelamento."""

    def __init__(
        self,
        engine: TrapEngine,
        time_s: float,
        cache: MutableMapping[str, EngineAnalysis],
        cancel: threading.Event | None,
        max_evals: int | None,
        on_progress: Callable[[int, int], None] | None,
    ) -> None:
        self.engine = engine
        self.time_s = time_s
        self.cache = cache
        self.cancel = cancel
        self.max_evals = max_evals
        self.on_progress = on_progress
        self.evals = 0  # chamadas ao motor
        self.steps = 0  # consultas (motor ou cache), para a barra de progresso
        self.planned = 1
        self.stopped: str | None = None  # "cancelado" | "orçamento" | "interrompido"

    def analyse(self, board: chess.Board, multipv: int) -> EngineAnalysis | None:
        """None = parar a busca (cancelada, sem orçamento ou análise interrompida)."""
        need = max(1, min(multipv, board.legal_moves.count()))
        fen = board.fen()
        hit = self.cache.get(fen)
        if hit is not None and _requested(hit) >= need:
            self._step()
            return hit
        if self.cancel is not None and self.cancel.is_set():
            self.stopped = "cancelado"
            return None
        if self.max_evals is not None and self.evals >= self.max_evals:
            self.stopped = "orçamento"
            return None
        # o position_id registra quantas linhas foram pedidas (o motor pode devolver menos)
        a = self.engine.analyse(board, f"armadilhas:{need}", AnalysisProfile("armadilhas", self.time_s, need))
        self.evals += 1
        if self.cancel is not None and self.cancel.is_set():
            self.stopped = "cancelado"
            return None
        if not a.complete:  # alguém interrompeu o motor (cancel() de outra thread)
            self.stopped = "interrompido"
            return None
        if a.lines and (hit is None or need >= _requested(hit)):
            self.cache[fen] = a
        self._step()
        return a

    def _step(self) -> None:
        self.steps += 1
        if self.on_progress is not None:
            self.on_progress(self.steps, max(self.steps, self.planned))


def _requested(a: EngineAnalysis) -> int:
    """Linhas pedidas na análise em cache (``armadilhas:N``); análises de fora contam as linhas."""
    _, _, n = a.position_id.rpartition("armadilhas:")
    return int(n) if n.isdigit() else len(a.lines)


def _terminal_value(board: chess.Board, me: chess.Color) -> int | None:
    """Valor para ``me`` de uma posição terminal (mate/empate); None se o jogo continua."""
    if not board.is_game_over():
        return None
    if board.is_checkmate():
        return -MATE_CP if board.turn == me else MATE_CP
    return 0


def _safe_distribution(model: HumanModel, board: chess.Board) -> dict[str, float]:
    try:
        return normalize(model.reply_distribution(board), board)
    except Exception:
        log.exception("Modelo humano falhou em %s", board.fen())
        return {}


@dataclass
class _Partial:
    uci: str
    san: str
    root_cp: int | None
    engine_cp: int
    gain_c: float
    p_error: float
    likely: LikelyMistake | None
    best_uci: str | None
    best_san: str | None
    replies: tuple[ReplyOutcome, ...]
    fallback: bool
    partial: bool


def _san(board: chess.Board, uci: str | None) -> str | None:
    if uci is None:
        return None
    mv = chess.Move.from_uci(uci)
    return board.san(mv) if mv in board.legal_moves else None


def practical_chances(
    board: chess.Board,
    engine: TrapEngine,
    human_model: HumanModel,
    k: int = 6,
    max_replies: int = 8,
    time_s: float = 0.06,
    max_own_loss_cp: int = 80,
    risk: float = 0.5,
    cancel: threading.Event | None = None,
    cache: MutableMapping[str, EngineAnalysis] | None = None,
    *,
    max_evals: int | None = None,
    reply_mass: float = 0.95,
    fallback_temperature_cp: float = 100.0,
    fallback_replies: int = 4,
    root: EngineAnalysis | None = None,
    moves: Collection[str] | None = None,
    include: Collection[str] = (),
    on_progress: Callable[[int, int], None] | None = None,
) -> list[TrapInfo]:
    """Um ``TrapInfo`` por lance candidato de quem joga em ``board``, do melhor ``practical_cp``
    para o pior. Bloqueante — chamar fora da thread da interface.

    ``root``: análise MultiPV já feita desta posição (evita reavaliar a raiz); ``moves``: restringe
    os candidatos (ex.: lances aceitos pelo nível de um bot); ``include``: lances avaliados mesmo
    fora do MultiPV e do teto de perda. Cancelada (``cancel``) ou sem orçamento (``max_evals``),
    devolve só os candidatos já calculados (os incompletos vêm com ``partial=True``).
    """
    if board.is_game_over():
        return []
    me = board.turn
    k = max(1, k)
    max_replies = max(1, max_replies)
    ev = _Evaluator(engine, time_s, {} if cache is None else cache, cancel, max_evals, on_progress)

    # ------------------------------------------------------------- candidatos
    if root is None:
        root = ev.analyse(board, k)
        if root is None:
            return []
    scored: list[tuple[str, int]] = []
    for line in root.lines:
        if not line.moves_uci:
            continue
        uci = line.moves_uci[0]
        if chess.Move.from_uci(uci) not in board.legal_moves or any(u == uci for u, _ in scored):
            continue
        v = line_value(line, me)
        if v is not None:
            scored.append((uci, v))
    scored.sort(key=lambda s: -s[1])
    best_root = clip_cp(scored[0][1]) if scored else 0.0
    pool = [s for s in scored if moves is None or s[0] in moves]
    cands: list[tuple[str, int | None]] = []
    for u, v in pool:
        if best_root - clip_cp(v) <= max_own_loss_cp and len(cands) < k:
            cands.append((u, v))
    for uci in include:
        if chess.Move.from_uci(uci) in board.legal_moves and all(u != uci for u, _ in cands):
            cands.append((uci, next((v for u, v in scored if u == uci), None)))
    ev.planned = ev.steps + len(cands) * (1 + max_replies)

    # ------------------------------------------------- respostas de cada candidato
    done: list[_Partial] = []
    for uci, root_cp in cands:
        res = _evaluate_candidate(
            board,
            me,
            uci,
            root_cp,
            ev,
            human_model,
            max_replies,
            reply_mass,
            fallback_temperature_cp,
            fallback_replies,
        )
        if res is not None:
            done.append(res)
        if ev.stopped is not None:
            break

    # ------------------------------------------------------------- resultado
    if not done:
        return []
    best_engine = max(clip_cp(p.engine_cp) for p in done)
    out: list[TrapInfo] = []
    for p in done:
        own_loss = round(best_engine - clip_cp(p.engine_cp))
        info = TrapInfo(
            move_uci=p.uci,
            san=p.san,
            engine_cp=p.engine_cp,
            expected_cp=p.engine_cp + p.gain_c,
            gain_cp=p.gain_c,
            p_error=p.p_error,
            likely_mistake=p.likely,
            practical_cp=p.engine_cp + risk * p.gain_c,
            is_trap=(
                p.p_error >= TRAP_MIN_P_ERROR
                and p.gain_c >= TRAP_MIN_GAIN_CP
                and own_loss <= TRAP_MAX_OWN_LOSS_CP
            ),
            own_loss_cp=own_loss,
            best_reply_uci=p.best_uci,
            best_reply_san=p.best_san,
            explanation="",
            replies=p.replies,
            fallback=p.fallback,
            partial=p.partial,
            root_cp=p.root_cp,
        )
        out.append(replace(info, explanation=explain(info)))
    out.sort(key=lambda i: (-i.practical_cp, -i.engine_cp, i.move_uci))
    return out


def _evaluate_candidate(
    board: chess.Board,
    me: chess.Color,
    uci: str,
    root_cp: int | None,
    ev: _Evaluator,
    model: HumanModel,
    max_replies: int,
    reply_mass: float,
    temperature: float,
    fallback_replies: int,
) -> _Partial | None:
    move = chess.Move.from_uci(uci)
    san = board.san(move)
    after = board.copy()
    after.push(move)
    term = _terminal_value(after, me)
    if term is not None:  # mate ou empate imediato: não há resposta
        return _Partial(uci, san, root_cp, term, 0.0, 0.0, None, None, None, (), False, False)

    raw = _safe_distribution(model, after)
    dist = top_p(raw, reply_mass, max_replies)
    fallback = not dist
    a1 = ev.analyse(after, max(1, fallback_replies) if fallback else 1)
    if a1 is None or not a1.lines or not a1.lines[0].moves_uci:
        return None
    best_reply = a1.lines[0].moves_uci[0]
    if not fallback and best_reply not in dist and len(dist) >= max_replies and max_replies >= 2:
        dist = top_p(raw, reply_mass, max_replies - 1)  # abre espaço para a melhor resposta
    if fallback:
        order: list[str] = []
        for line in a1.lines:
            if line.moves_uci and line.moves_uci[0] not in order:
                order.append(line.moves_uci[0])
        order = order[:max_replies]
    else:
        order = [best_reply] + [u for u, _ in sorted(dist.items(), key=lambda kv: -kv[1]) if u != best_reply]

    evaluated: list[tuple[str, int, str | None]] = []  # (resposta, valor para mim, punição)
    partial = False
    for reply in order:
        rmove = chess.Move.from_uci(reply)
        if rmove not in after.legal_moves:
            continue
        after2 = after.copy()
        after2.push(rmove)
        term2 = _terminal_value(after2, me)
        if term2 is not None:
            evaluated.append((reply, term2, None))
            continue
        a2 = ev.analyse(after2, 1)
        if a2 is None:
            partial = True
            break
        if not a2.lines or not a2.lines[0].moves_uci:
            continue
        v = line_value(a2.lines[0], me)
        if v is None:
            continue
        evaluated.append((reply, v, a2.lines[0].moves_uci[0]))
    if not evaluated or evaluated[0][0] != order[0]:
        return None  # sem a melhor resposta não há referência

    engine_cp = min(v for _, v, _ in evaluated)
    engine_c = clip_cp(engine_cp)
    if fallback:
        ws = [math.exp(-(clip_cp(v) - engine_c) / max(1.0, temperature)) for _, v, _ in evaluated]
    else:
        ws = [dist.get(r, 0.0) for r, _, _ in evaluated]
    total = sum(ws)
    if total <= 0:  # nenhuma resposta do modelo pôde ser avaliada: fica a melhor
        ws = [1.0 if r == best_reply else 0.0 for r, _, _ in evaluated]
        total = 1.0
    probs = [w / total for w in ws]

    outcomes: list[ReplyOutcome] = []
    for (reply, v, punish), p in zip(evaluated, probs, strict=True):
        after2 = after.copy(stack=False)
        after2.push(chess.Move.from_uci(reply))
        outcomes.append(
            ReplyOutcome(
                reply,
                after.san(chess.Move.from_uci(reply)),
                p,
                v,
                clip_cp(v) - engine_c,
                punish,
                _san(after2, punish),
            )
        )
    expected_c = sum(o.prob * clip_cp(o.value_cp) for o in outcomes)
    gain_c = max(0.0, expected_c - engine_c)
    p_error = sum(o.prob for o in outcomes if o.is_error)
    errors = [o for o in outcomes if o.is_error and o.prob > 0]
    likely = None
    if errors:
        o = max(errors, key=lambda o: (o.prob, o.loss_cp))
        likely = LikelyMistake(o.uci, o.san, o.prob, o.punish_uci, o.punish_san, o.value_cp, o.loss_cp)
    outcomes.sort(key=lambda o: (-o.prob, o.value_cp))
    best_san = after.san(chess.Move.from_uci(best_reply))
    return _Partial(
        uci,
        san,
        root_cp,
        engine_cp,
        gain_c,
        p_error,
        likely,
        best_reply,
        best_san,
        tuple(outcomes),
        fallback,
        partial,
    )


# ------------------------------------------------------------------ modelos prontos
def nearest_maia(rating: float) -> int | None:
    """Rede Maia instalada mais próxima de ``rating`` (None se não houver Maia)."""
    from argus.chess.maia import available_ratings

    ratings = available_ratings()
    if not ratings:
        return None
    return min(ratings, key=lambda r: (abs(r - rating), r))


def model_for_rating(rating: float) -> HumanModel:
    """Humano de ~``rating``: Maia mais próxima (se instalada) + livro de aberturas."""
    parts: list[tuple[HumanModel, float]] = []
    r = nearest_maia(rating)
    if r is not None:
        parts.append((MaiaModel(r), 1.0))
    parts.append((BookModel(), 0.3))
    return BlendModel(parts)


def you_model(
    replies: Callable[[chess.Board], list[tuple[str, int, float]]],
    rating: float = 1200.0,
    weight: float = 2.0,
) -> HumanModel:
    """ "Modelo humano = você": seus lances registrados (``ProgressStore().human_replies``, a partir de
    2 registros na posição) misturados com a Maia do seu rating e o livro. Com dados seus e Maia
    instalada, os seus lances pesam ~60% (2 / (2 + 1 + 0,3))."""
    from argus.chess.human_model import PersonalModel

    parts: list[tuple[HumanModel, float]] = [(PersonalModel(replies, min_count=2), weight)]
    r = nearest_maia(rating)
    if r is not None:
        parts.append((MaiaModel(r), 1.0))
    parts.append((BookModel(), 0.3))
    blend = BlendModel(parts)
    blend.name = "você + " + ("Maia " + str(r) + " + " if r is not None else "") + "livro"
    return blend


def close_model(model: object) -> None:
    """Fecha os processos (lc0) de um modelo, inclusive dentro de misturas."""
    for part, _w in getattr(model, "parts", ()) or ():
        close_model(part)
    close = getattr(model, "close", None)
    if callable(close):
        close()


# ------------------------------------------------------------- bots (Armadilheiro)
@dataclass(frozen=True)
class TrapBudget:
    k: int = 4
    max_replies: int = 4
    time_s: float = 0.03
    max_evals: int = 20


MIN_EVAL_S = 0.02
WINNING_CP = 500  # já ganhando por isso: o bot só converte, não procura armadilhas


def trap_budget(remaining_s: float | None) -> TrapBudget | None:
    """Orçamento curto dos bots. Sem relógio: 4 candidatos × 4 respostas a 30 ms (≤ 20 avaliações,
    a raiz já vem da análise do lance). Com relógio, no máximo ~1/60 do tempo restante; abaixo de
    20 s não arma nada (None)."""
    base = TrapBudget()
    if remaining_s is None:
        return base
    if remaining_s < 20:
        return None
    total = remaining_s / 60.0
    if total >= base.max_evals * base.time_s:
        return base
    return replace(base, time_s=MIN_EVAL_S, max_evals=min(base.max_evals, int(total / MIN_EVAL_S)))


class TrapPolicy(MovePolicy):
    """Política do Armadilheiro (adversário do laboratório e torneios).

    Faz a mesma escolha da ``MovePolicy`` — sorteio entre os lances ACEITOS pelo nível — mas dá a
    cada candidato um desconto igual a ``trap_weight × gain_cp`` (o ganho esperado contra o modelo
    humano), o que equivale a preferir o maior ``practical_cp``. O desconto passa pelo mesmo limite
    e pela mesma escala das personalidades, e o teto de perda do nível nunca é furado.

    Precisa de um motor (``engine``) para as chances práticas; quem tem o motor (adversário do
    laboratório, torneio) o conecta. Sem motor — caso do agente do laboratório, cujo controlador
    não suporta isso — joga como uma ``MovePolicy`` comum.
    """

    def __init__(
        self,
        strength: StrengthLevel,
        *args: Any,
        engine: TrapEngine | None = None,
        human_model: HumanModel | None = None,
        trap_weight: float | None = None,
        **kw: Any,
    ) -> None:
        super().__init__(strength, *args, **kw)
        self.engine = engine
        self.human_model: HumanModel = human_model if human_model is not None else BookModel()
        pers_weight = self.personality.trap_weight if self.personality is not None else 0.0
        self.trap_weight = trap_weight if trap_weight is not None else (pers_weight or 1.0)
        self.cache: dict[str, EngineAnalysis] = {}
        self.last_traps: list[TrapInfo] = []
        self.searches = 0  # buscas de armadilhas feitas
        self.traps_played = 0  # lances escolhidos que eram armadilha (is_trap)

    def move_bonus(self, board: chess.Board, analysis: EngineAnalysis) -> dict[str, float] | None:
        self.last_traps = []
        if self.engine is None or self.strength.temperature_cp <= 0 or not analysis.lines:
            return None
        pool = weigh_candidates(board, analysis, self.strength)  # lances aceitos pelo nível
        if len(pool) < 2:
            return None
        best = max((v for ln in analysis.lines if (v := line_value(ln, board.turn)) is not None), default=0)
        if best >= WINNING_CP:
            return None
        budget = trap_budget(self.clock(board.turn) if self.clock is not None else None)
        if budget is None:
            return None
        if len(self.cache) > 4000:
            self.cache.clear()
        allowed = {c.move_uci for c in sorted(pool, key=lambda c: c.loss_cp)[: budget.k]}
        infos = practical_chances(
            board,
            self.engine,
            self.human_model,
            k=budget.k,
            max_replies=budget.max_replies,
            time_s=budget.time_s,
            max_own_loss_cp=self.strength.max_loss_cp,
            risk=self.trap_weight,
            cache=self.cache,
            max_evals=budget.max_evals,
            root=analysis,
            moves=allowed,
        )
        self.searches += 1
        self.last_traps = infos
        return {i.move_uci: self.trap_weight * i.gain_cp for i in infos}

    def choose(self, board: chess.Board, analysis: EngineAnalysis) -> MoveChoice | None:
        choice = super().choose(board, analysis)
        if choice is not None and any(i.is_trap and i.move_uci == choice.move.uci() for i in self.last_traps):
            self.traps_played += 1
        return choice

    def close(self) -> None:
        close_model(self.human_model)


# --------------------------------------------------------------- worker (Planejador)
@dataclass(frozen=True, eq=False)
class TrapRequest:
    key: str  # identifica o pedido (posição + lado + modelo)
    board: chess.Board
    model: HumanModel
    k: int = 6
    max_replies: int = 8
    time_s: float = 0.06
    risk: float = 0.5
    max_own_loss_cp: int = 80


class TrapService:
    """Worker "somente o pedido mais recente" com motor PRÓPRIO: um pedido novo cancela o anterior.

    ``on_done(key, infos, cancelado, erro)`` e ``on_progress(key, feitas, previstas)`` são chamados
    na thread do worker — a interface repassa por sinal Qt. ``stop`` fecha o motor.
    """

    def __init__(
        self,
        engine: TrapEngine,
        on_done: Callable[[str, list[TrapInfo], bool, str], None],
        on_progress: Callable[[str, int, int], None] | None = None,
    ) -> None:
        self.engine = engine
        self.on_done = on_done
        self.on_progress = on_progress
        self.cache: dict[str, EngineAnalysis] = {}
        self._cv = threading.Condition()
        self._pending: TrapRequest | None = None
        self._current: str | None = None
        self._job_cancel: threading.Event | None = None
        self._stop = False
        self._thread = threading.Thread(target=self._run, name="argus-traps", daemon=True)

    def start(self) -> None:
        self._thread.start()

    @property
    def busy(self) -> bool:
        with self._cv:
            return self._current is not None or self._pending is not None

    def submit(self, req: TrapRequest) -> None:
        with self._cv:
            self._pending = req
            if self._current is not None and self._current != req.key:
                self._abort_locked()
            self._cv.notify_all()

    def cancel(self) -> None:
        with self._cv:
            self._pending = None
            if self._current is not None:
                self._abort_locked()

    def _abort_locked(self) -> None:
        if self._job_cancel is not None:
            self._job_cancel.set()
        stop = getattr(self.engine, "cancel", None)
        if callable(stop):
            stop()

    def stop(self, timeout: float = 3.0) -> None:
        with self._cv:
            self._stop = True
            self._pending = None
            if self._current is not None:
                self._abort_locked()
            self._cv.notify_all()
        if self._thread.is_alive():
            self._thread.join(timeout)
        close = getattr(self.engine, "close", None)
        if callable(close):
            close()

    def _progress_cb(self, key: str) -> Callable[[int, int], None] | None:
        cb = self.on_progress
        if cb is None:
            return None
        return lambda done, total: cb(key, done, total)

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._stop and self._pending is None:
                    self._cv.wait()
                if self._stop:
                    return
                req = self._pending
                assert req is not None
                self._pending = None
                self._current = req.key
                ev = threading.Event()
                self._job_cancel = ev
            infos: list[TrapInfo] = []
            error = ""
            try:
                if len(self.cache) > 20000:
                    self.cache.clear()
                infos = practical_chances(
                    req.board,
                    self.engine,
                    req.model,
                    k=req.k,
                    max_replies=req.max_replies,
                    time_s=req.time_s,
                    max_own_loss_cp=req.max_own_loss_cp,
                    risk=req.risk,
                    cancel=ev,
                    cache=self.cache,
                    on_progress=self._progress_cb(req.key),
                )
            except Exception as exc:
                log.exception("Busca de armadilhas falhou")
                error = f"{type(exc).__name__}: {exc}"
            finally:
                with self._cv:
                    self._current = None
                    self._job_cancel = None
            if not self._stop:
                self.on_done(req.key, infos, ev.is_set(), error)
