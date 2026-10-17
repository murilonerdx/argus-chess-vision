"""Treinador de repertório com repetição espaçada e adversário "humano".

Cada sessão treina uma LINHA:

1. escolhe o cartão-alvo: o vencido mais atrasado (revisões antes de lances novos; novos do mais
   raso para o mais fundo, com limite diário opcional); sem vencidos, repete hoje o que ficou
   abaixo de 4 (passo 7 do SM-2, sem mexer no agendamento) e, por fim, adianta o mais próximo
   (em rodízio: o que não foi treinado adiantado há mais tempo);
2. monta o caminho desde o início do repertório até o alvo: o seu lance é o preparado e a
   resposta do ADVERSÁRIO é sorteada pelo modelo humano **restrito às arestas do repertório** que
   levam ao alvo (pesos do modelo; uniforme se ele não souber) — transposições variam a linha;
3. depois do alvo, continua sorteando as respostas do mesmo jeito por até ``max_after`` lances
   seus; se cair numa posição sua sem lance, a sessão termina em "você ainda não preparou isto".

Nas suas vezes você precisa jogar o lance preparado: acerto de primeira = 5, acerto após dica =
3, erro = 1 (``argus.chess.srs``). Acertos só entram no SM-2 para cartões vencidos/novos numa
sessão de revisão; erros entram sempre (menos no reforço do dia). No máximo UMA nota SM-2 por
cartão por dia: depois dela, o cartão só é treinado (``CardBook.practice``), então um dia ruim
não vira vários lapsos. Lances novos são mostrados antes (contam como dica).

O reforço do dia é derivado do que foi gravado hoje (``CardBook.relearn_keys``), então trocar de
repertório ou reabrir o app não o perde.

O adversário é qualquer ``HumanModel`` (padrão: ``human_model.default_model``, Maia + livro) e
pode ser trocado em tempo de execução (``RepertoireTrainer.set_model``). A linha é sorteada no
início da sessão (chamar fora da thread da interface: a Maia roda o lc0). Sem Qt: a página
``repertoire_page`` só desenha.
"""

from __future__ import annotations

import enum
import itertools
import logging
import random
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import chess

from argus.chess.human_model import HumanModel, default_model
from argus.chess.repertoire import Repertoire, key_of
from argus.chess.srs import GRADE_AFTER_HINT, GRADE_FIRST_TRY, GRADE_WRONG, Card, day_start

log = logging.getLogger(__name__)


class CardBook(Protocol):
    """O que o treinador usa da persistência (``RepertoireStore`` satisfaz)."""

    def cards(self, rep_id: int) -> list[Card]: ...

    def grade(self, rep_id: int, key: str, quality: int, now: float | None = None) -> Card | None: ...

    def practice(self, rep_id: int, key: str, quality: int, now: float | None = None) -> None: ...

    def relearn_keys(self, rep_id: int, since: float) -> list[str]: ...

    def new_introduced_since(self, rep_id: int, since: float) -> int: ...


class SessionMode(enum.StrEnum):
    REVIEW = "revisão"  # cartões vencidos ou novos: as notas entram no SM-2
    RELEARN = "reforço"  # SM-2, passo 7: repetir hoje o que ficou abaixo de 4 (nada é registrado)
    AHEAD = "adiantado"  # nada vencido: treina o mais próximo; só erros são registrados


class EndReason(enum.StrEnum):
    LINE_END = "fim da linha preparada"
    UNPREPARED = "você ainda não preparou isto"
    LIMIT = "fim do trecho desta sessão"
    GAME_OVER = "fim de partida"
    REPETITION = "repetição de posição"


@dataclass
class Step:
    """Uma vez SUA na linha da sessão."""

    ply: int  # índice do lance na linha (0 = primeiro lance a partir da raiz)
    key: str
    move_uci: str
    san: str
    new: bool  # cartão nunca revisado: o lance é mostrado antes (vale como dica)
    gradable: bool  # um acerto entra no SM-2
    graded_today: bool = False  # o cartão já levou a nota SM-2 de hoje: nada mais entra no agendamento
    hint: bool = False
    errors: int = 0
    quality: int | None = None  # nota final pela regra 5/3/1
    recorded: int | None = None  # nota registrada no SM-2 (None = nada registrado)


@dataclass(frozen=True)
class Attempt:
    correct: bool
    quality: int  # 5 / 3 / 1 pela regra do treinador
    recorded: int | None  # o que entrou no SM-2 nesta tentativa (None = nada)
    expected_uci: str
    expected_san: str
    played_san: str
    message: str


# (passo, nota, registrar no SM-2?, agora) -> entrou no SM-2?
Recorder = Callable[[Step, int, bool, float], bool]


class TrainingSession:
    """Uma linha a treinar. ``moves`` é a linha inteira (raiz → fim), já sorteada."""

    def __init__(
        self,
        color: chess.Color,
        root_fen: str,
        moves: list[str],
        target_ply: int,
        target_key: str,
        mode: SessionMode,
        steps: dict[int, Step],
        end_reason: EndReason,
        unprepared_fen: str | None,
        record: Recorder,
    ) -> None:
        self.color = color
        self.root_fen = root_fen
        self.moves = moves
        self.target_ply = target_ply
        self.target_key = target_key
        self.mode = mode
        self.steps = steps
        self.end_reason = end_reason
        self.unprepared_fen = unprepared_fen
        self._record = record
        self.ply = 0

    # ------------------------------------------------------------- estado
    @property
    def finished(self) -> bool:
        return self.ply >= len(self.moves)

    def board(self) -> chess.Board:
        b = chess.Board(self.root_fen)
        for uci in self.moves[: self.ply]:
            b.push(chess.Move.from_uci(uci))
        return b

    def current_step(self) -> Step | None:
        return None if self.finished else self.steps.get(self.ply)

    def my_turn(self) -> bool:
        return self.current_step() is not None

    def expected(self) -> str | None:
        step = self.current_step()
        return step.move_uci if step is not None else None

    # ------------------------------------------------------------- ações
    def play_opponent(self) -> str | None:
        """Avança o lance do adversário (None se for a sua vez ou se a linha acabou)."""
        if self.finished or self.my_turn():
            return None
        uci = self.moves[self.ply]
        self.ply += 1
        return uci

    def hint(self) -> int | None:
        """Dica: a casa da peça a mover (o acerto passa a valer 3)."""
        step = self.current_step()
        if step is None:
            return None
        step.hint = True
        return chess.Move.from_uci(step.move_uci).from_square

    def reveal(self) -> str | None:
        """Mostra o lance inteiro (lance novo ou depois de um erro); conta como dica."""
        step = self.current_step()
        if step is None:
            return None
        step.hint = True
        return step.move_uci

    def submit(self, uci: str, now: float) -> Attempt:
        """O lance que você jogou na sua vez. Certo → avança; errado → continua na mesma vez."""
        step = self.current_step()
        if step is None:
            raise RuntimeError("Não é a sua vez nesta sessão")
        board = self.board()
        move = chess.Move.from_uci(uci)
        played = board.san(move) if move in board.legal_moves else uci
        if uci == step.move_uci:
            if step.errors:
                quality = GRADE_WRONG  # o erro já foi registrado
                rec = None
                msg = f"Isso: {step.san}. Na próxima, de primeira!"
            else:
                quality = GRADE_AFTER_HINT if step.hint else GRADE_FIRST_TRY
                want = self.mode == SessionMode.REVIEW and step.gradable
                rec = quality if self._record(step, quality, want, now) else None
                msg = f"Correto: {step.san}" + (" (com dica)" if step.hint else " de primeira!")
            step.quality = quality
            if rec is not None:
                step.recorded = rec
            self.ply += 1
            return Attempt(True, quality, rec, step.move_uci, step.san, played, msg)
        step.errors += 1
        rec = None
        if step.errors == 1:
            want = self.mode != SessionMode.RELEARN and not step.graded_today
            rec = GRADE_WRONG if self._record(step, GRADE_WRONG, want, now) else None
            if rec is not None:
                step.recorded = rec
        msg = f"{played} não é o seu lance preparado — o preparado é {step.san}. Jogue-o para continuar."
        return Attempt(False, GRADE_WRONG, rec, step.move_uci, step.san, played, msg)

    # ------------------------------------------------------------- resumo
    def summary(self) -> str:
        done = [s for s in self.steps.values() if s.quality is not None]
        first = sum(1 for s in done if s.quality == GRADE_FIRST_TRY)
        hinted = sum(1 for s in done if s.quality == GRADE_AFTER_HINT)
        wrong = sum(1 for s in done if s.quality == GRADE_WRONG)
        return (
            f"{len(done)} lance(s) seus: {first} de primeira, {hinted} com dica, {wrong} com erro "
            f"({self.mode.value}; {self.end_reason.value})"
        )


@dataclass(frozen=True)
class PlannedLine:
    root_fen: str
    moves: list[str]
    target_ply: int
    end_reason: EndReason
    unprepared_fen: str | None


class RepertoireTrainer:
    """Escolhe o que treinar e monta as sessões. ``model`` (o adversário) pode ser trocado a
    qualquer momento (``set_model``); vale a partir da próxima sessão. Com ``now``, o reforço do
    dia (``relearn``) já vem do banco na criação; sem ele, no primeiro uso."""

    def __init__(
        self,
        rep: Repertoire,
        book: CardBook,
        model: HumanModel | None = None,
        rng: random.Random | None = None,
        new_per_day: int | None = None,
        max_after: int = 6,
        now: float | None = None,
    ) -> None:
        if rep.id is None:
            raise ValueError("Salve o repertório antes de treinar (sem id)")
        self.rep = rep
        self.rep_id: int = rep.id
        self.book = book
        self._owned_model = model is None  # criado aqui: fechado em ``close``
        self.model: HumanModel = model if model is not None else default_model()
        self.rng = rng or random.Random()
        self.new_per_day = new_per_day
        self.max_after = max_after
        # cartões abaixo de 4 hoje (passo 7 do SM-2): recarregado do banco quando o dia muda
        self.relearn: list[str] = []
        self._relearn_day: float | None = None
        self._graded: dict[str, float] = {}  # cartão -> dia (início) da nota SM-2 dada por este treinador
        self._ahead_seen: dict[str, int] = {}  # cartão -> ordem em que foi alvo adiantado (rodízio)
        self._seq = itertools.count()
        if now is not None:
            self._sync_relearn(now)

    def set_model(self, model: HumanModel) -> None:
        """Troca o modelo que sorteia as respostas do adversário (ex.: um modelo aprendido
        observando adversários reais). Quem passou o modelo continua dono dele."""
        if model is self.model:
            return
        self.close()
        self.model = model
        self._owned_model = False

    def close(self) -> None:
        """Fecha o modelo padrão criado pelo treinador (lc0 da Maia, se estiver aberto)."""
        if not self._owned_model:
            return
        self._owned_model = False
        close_model(self.model)

    # ----------------------------------------------------------------- fila
    def cards(self) -> dict[str, Card]:
        """Cartões válidos (posição ainda no repertório com o mesmo lance preparado)."""
        out: dict[str, Card] = {}
        for c in self.book.cards(self.rep_id):
            node = self.rep.nodes.get(c.key)
            if node is not None and node.my_move == c.move_uci:
                out[c.key] = c
        return out

    def queue(self, now: float) -> list[Card]:
        """Vencidos: revisões (mais atrasadas primeiro) e depois novos (mais rasos primeiro)."""
        cards = self.cards().values()
        depth = self.rep.depths()
        reviews = sorted(
            (c for c in cards if not c.is_new and c.is_due(now)),
            key=lambda c: (c.due, depth.get(c.key, 999)),
        )
        new = sorted((c for c in cards if c.is_new), key=lambda c: (depth.get(c.key, 999), c.created, c.key))
        if self.new_per_day is not None:
            seen = self.book.new_introduced_since(self.rep_id, day_start(now))
            new = new[: max(0, self.new_per_day - seen)]
        return reviews + new

    def due_counts(self, now: float) -> tuple[int, int]:
        """(revisões vencidas, novos liberados hoje) — a contagem da fila sem ordená-la (a ordem
        precisa da profundidade de cada posição; contar não)."""
        cards = self.cards().values()
        reviews = sum(1 for c in cards if not c.is_new and c.is_due(now))
        new = sum(1 for c in cards if c.is_new)
        if self.new_per_day is not None:
            seen = self.book.new_introduced_since(self.rep_id, day_start(now))
            new = min(new, max(0, self.new_per_day - seen))
        return reviews, new

    def due_count(self, now: float) -> int:
        return sum(self.due_counts(now))

    def _sync_relearn(self, now: float) -> None:
        """No primeiro uso do dia, o reforço vem do banco (notas e treinos de hoje)."""
        today = day_start(now)
        if self._relearn_day != today:
            self._relearn_day = today
            self.relearn = self.book.relearn_keys(self.rep_id, today)

    def _graded_today(self, key: str, card: Card | None, now: float) -> bool:
        today = day_start(now)
        if self._graded.get(key) == today:
            return True
        return card is not None and card.last_review is not None and card.last_review >= today

    def next_target(self, now: float) -> tuple[str, SessionMode] | None:
        self._sync_relearn(now)
        q = self.queue(now)
        if q:
            return q[0].key, SessionMode.REVIEW
        cards = self.cards()
        self.relearn = [k for k in self.relearn if k in cards]
        if self.relearn:
            return self.relearn[0], SessionMode.RELEARN
        reviewed = [c for c in cards.values() if not c.is_new]
        if reviewed:
            # rodízio: o que nunca foi alvo adiantado (ou há mais tempo) primeiro; depois o mais
            # próximo de vencer (sem isso, como o acerto adiantado não muda o agendamento, o
            # mesmo cartão seria escolhido em toda "próxima linha")
            best = min(reviewed, key=lambda c: (self._ahead_seen.get(c.key, -1), c.due, c.key))
            return best.key, SessionMode.AHEAD
        if cards:  # só novos além do limite do dia: você pediu para treinar, então introduz
            depth = self.rep.depths()
            return min(
                cards.values(), key=lambda c: (depth.get(c.key, 999), c.created)
            ).key, SessionMode.REVIEW
        return None

    # ----------------------------------------------------------------- sessão
    def new_session(self, now: float) -> TrainingSession | None:
        target = self.next_target(now)
        if target is None:
            return None
        return self.session_for(target[0], target[1], now)

    def session_for(self, key: str, mode: SessionMode, now: float) -> TrainingSession:
        self._sync_relearn(now)
        if mode == SessionMode.AHEAD:
            self._ahead_seen[key] = next(self._seq)
        line = self.plan_line(key)
        cards = self.cards()
        steps: dict[int, Step] = {}
        b = chess.Board(line.root_fen)
        for i, uci in enumerate(line.moves):
            if b.turn == self.rep.color:
                k = key_of(b)
                card = cards.get(k)
                is_new = card is not None and card.is_new and mode != SessionMode.RELEARN
                today = self._graded_today(k, card, now)
                gradable = (
                    card is not None
                    and not today
                    and (card.is_new or card.is_due(now) or i == line.target_ply)
                )
                steps[i] = Step(i, k, uci, b.san(chess.Move.from_uci(uci)), is_new, gradable, today)
            b.push(chess.Move.from_uci(uci))
        return TrainingSession(
            self.rep.color,
            line.root_fen,
            line.moves,
            line.target_ply,
            key,
            mode,
            steps,
            line.end_reason,
            line.unprepared_fen,
            self._on_quality,
        )

    def _on_quality(self, step: Step, quality: int, store: bool, now: float) -> bool:
        """Chamado uma vez por vez sua: no 1º erro (nota 1) ou no acerto sem erro (5 ou 3). Grava a
        nota no SM-2 (se ``store`` e o cartão ainda não tiver a nota de hoje) ou como treino sem
        agendamento; devolve se entrou no SM-2."""
        if store and self._graded.get(step.key) == day_start(now):
            store = False  # outra sessão (sorteada antes) já deu a nota de hoje a este cartão
            step.graded_today = True
        if store:
            store = self.book.grade(self.rep_id, step.key, quality, now) is not None
        if store:
            self._graded[step.key] = day_start(now)
        else:
            self.book.practice(self.rep_id, step.key, quality, now)
        self._sync_relearn(now)
        if quality < 4:
            if step.key not in self.relearn:
                self.relearn.append(step.key)
        elif step.key in self.relearn:
            self.relearn.remove(step.key)
        return store

    # ----------------------------------------------------------------- caminho
    def _sample(self, board: chess.Board, options: list[str]) -> str:
        """Sorteia entre ``options`` (arestas do repertório) pelos pesos do modelo humano."""
        if len(options) == 1:
            return options[0]
        dist: dict[str, float] = {}
        try:
            dist = self.model.reply_distribution(board)
        except Exception:
            log.exception("Modelo humano falhou; sorteio uniforme")
        weights = [max(0.0, dist.get(u, 0.0)) for u in options]
        if sum(weights) <= 0:
            weights = [1.0] * len(options)
        return self.rng.choices(options, weights=weights, k=1)[0]

    def plan_line(self, target: str) -> PlannedLine:
        """Linha da raiz até o alvo (menor número de lances; transposições sorteadas) e a
        continuação depois dele."""
        rep = self.rep
        if target not in rep.nodes:
            raise KeyError(target)
        parents = rep.parents()
        dist = {target: 0}
        q: deque[str] = deque([target])
        while q:
            c = q.popleft()
            for p, _uci in parents.get(c, []):
                if p not in dist:
                    dist[p] = dist[c] + 1
                    q.append(p)
        roots = [r for r in rep.roots if r in dist]
        root = max(roots, key=lambda r: dist[r]) if roots else target
        board = rep.board_at(root)
        root_fen = board.fen()
        moves: list[str] = []
        seen = {key_of(board)}
        while dist.get(key_of(board), 0) > 0:
            here = dist[key_of(board)]
            opts = []
            for uci in rep.edges(board):
                b = board.copy(stack=False)
                b.push(chess.Move.from_uci(uci))
                if dist.get(key_of(b)) == here - 1:
                    opts.append(uci)
            if not opts:  # não deveria acontecer: o alvo foi alcançado pelas mesmas arestas
                break
            uci = self._sample(board, opts) if board.turn != rep.color else opts[0]
            board.push(chess.Move.from_uci(uci))
            moves.append(uci)
            seen.add(key_of(board))
        target_ply = len(moves)
        end = EndReason.LINE_END
        unprepared: str | None = None
        mine = 0
        while True:
            if board.is_game_over():
                end = EndReason.GAME_OVER
                break
            node = rep.nodes.get(key_of(board))
            if board.turn == rep.color:
                if node is None or not node.my_move:
                    end = EndReason.UNPREPARED
                    unprepared = board.fen()
                    break
                uci = node.my_move
                mine += 1
            else:
                if mine > self.max_after:
                    end = EndReason.LIMIT
                    break
                opts = list(node.replies) if node is not None else []
                if not opts:
                    end = EndReason.LINE_END
                    break
                uci = self._sample(board, opts)
            board.push(chess.Move.from_uci(uci))
            moves.append(uci)
            k = key_of(board)
            if k in seen:
                end = EndReason.REPETITION
                break
            seen.add(k)
        return PlannedLine(root_fen, moves, target_ply, end, unprepared)


def close_model(model: object) -> None:
    """Fecha um modelo humano e as partes dele (``BlendModel``) que tiverem ``close``."""
    for part, _w in getattr(model, "parts", []):
        close = getattr(part, "close", None)
        if close is not None:
            close()
    close = getattr(model, "close", None)
    if close is not None:
        close()
