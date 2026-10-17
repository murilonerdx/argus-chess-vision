"""Repertório de aberturas: os SEUS lances preparados e as respostas do adversário já vistas.

O repertório é um grafo de posições indexado por EPD (``board.epd()``, como o livro de
aberturas), então transposições caem na mesma posição — e no mesmo cartão de revisão:

* na SUA vez, a posição guarda **um** lance preparado (``prepared_move``);
* na vez do adversário, guarda as respostas dele que você já preparou (arestas).

Linhas entram por ``add_line`` (lances alternados a partir de qualquer posição), por
``import_pgn`` (com variações, recursivamente) ou por ``generate_from_opening``: parte da posição
de uma abertura nomeada do livro, expande as respostas humanas prováveis segundo um
``HumanModel`` e escolhe o seu lance com o motor (tempo curto).

``holes`` procura "buracos": posições do repertório em que uma resposta humana comum
(probabilidade ≥ ``min_prob``) não tem lance seu preparado, ordenadas pela probabilidade
acumulada do caminho (a chance de você realmente cair ali).

Nada aqui joga em outros programas: é material de estudo do próprio ARGUS.
"""

from __future__ import annotations

import dataclasses
import heapq
import io
import itertools
import logging
import re
import threading
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Protocol

import chess
import chess.pgn

from argus.chess.analysis import AnalysisProfile
from argus.chess.human_model import HumanModel
from argus.chess.openings import Opening, OpeningBook
from argus.chess.strength import line_value
from argus.domain.types import EngineAnalysis

log = logging.getLogger(__name__)

_ECO_RE = re.compile(r"^[A-Ea-e]\d\d$")


def key_of(board: chess.Board) -> str:
    """Chave da posição (EPD): transposições compartilham a mesma chave."""
    return board.epd()


def color_name(color: chess.Color) -> str:
    return "Brancas" if color == chess.WHITE else "Pretas"


def format_line(start_fen: str, moves_uci: Iterable[str]) -> str:
    """Lances em SAN numerados ("1.e4 c5 2.Cf3" em notação inglesa: "1.e4 c5 2.Nf3")."""
    b = chess.Board(start_fen)
    parts: list[str] = []
    for i, uci in enumerate(moves_uci):
        mv = chess.Move.from_uci(uci)
        if mv not in b.legal_moves:
            break
        san = b.san(mv)
        if b.turn == chess.WHITE:
            parts.append(f"{b.fullmove_number}.{san}")
        else:
            parts.append(f"{b.fullmove_number}…{san}" if i == 0 else san)
        b.push(mv)
    return " ".join(parts)


class Engine(Protocol):
    """O que o repertório usa do motor (``StockfishClient`` satisfaz)."""

    def analyse(self, board: chess.Board, position_id: str, profile: AnalysisProfile) -> EngineAnalysis: ...


# ---------------------------------------------------------------------- resultados
@dataclass(frozen=True)
class Conflict:
    fen: str  # posição (sua vez) em que já havia outro lance preparado
    existing_uci: str
    new_uci: str


@dataclass
class AddResult:
    added_moves: int = 0  # arestas novas (seus lances + respostas)
    new_positions: int = 0
    conflicts: list[Conflict] = field(default_factory=list)
    error: str | None = None
    end_fen: str = ""


@dataclass
class ImportResult:
    games: int = 0
    added_moves: int = 0
    new_positions: int = 0
    conflicts: list[Conflict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RepLine:
    """Uma linha do repertório, da raiz até uma folha (ou até uma transposição)."""

    start_fen: str
    moves_uci: tuple[str, ...]
    transposes: bool = False  # termina numa posição já mostrada por outra linha

    def san(self) -> str:
        text = format_line(self.start_fen, self.moves_uci)
        return text + (" (transpõe)" if self.transposes else "")


@dataclass(frozen=True)
class Suggestion:
    uci: str
    san: str
    value_cp: int | None  # avaliação para quem joga (mate -> ±100000 ajustado)
    from_book: bool  # lance de livro escolhido por estar perto do melhor do motor


@dataclass(frozen=True)
class Hole:
    """Resposta humana comum sem lance seu preparado depois dela."""

    fen: str  # posição APÓS a resposta do adversário (onde falta o seu lance)
    parent_fen: str  # posição antes da resposta
    reply_uci: str
    reply_san: str
    prob: float  # probabilidade da resposta segundo o modelo humano
    reach: float  # probabilidade acumulada de chegar à resposta (importância)
    root_fen: str
    path_uci: tuple[str, ...]  # caminho mais provável da raiz até ``parent_fen``
    depth: int  # meio-lances da raiz até ``parent_fen``
    known_reply: bool  # a resposta já está no repertório; só falta o seu lance
    at_line_end: bool  # a linha preparada acaba antes desta resposta
    suggestion: Suggestion | None = None

    def label(self) -> str:
        path = format_line(self.root_fen, (*self.path_uci, self.reply_uci))
        where = " · fim da linha" if self.at_line_end else ""
        return f"{path} — {self.prob:.0%} dos humanos · alcance {self.reach:.1%}{where}"


@dataclass
class HoleReport:
    holes: list[Hole]
    stopped: bool = False  # interrompido por ``stop``: a lista (ou as sugestões) ficou parcial


@dataclass
class GenerationResult:
    opening: Opening
    line: AddResult
    my_moves: int = 0  # seus lances escolhidos pelo motor
    replies: int = 0  # respostas humanas acrescentadas
    expanded: int = 0  # posições do adversário expandidas
    engine_calls: int = 0
    model_calls: int = 0
    fallback_replies: int = 0  # posições em que o modelo não sabia: usou a melhor resposta do motor
    stopped: bool = False  # parou por ``max_positions`` ou pedido de parada


@dataclass
class RepNode:
    fen: str  # FEN da primeira vez que a posição entrou (números de lance para exibição)
    my_move: str | None = None  # só nas posições em que é a sua vez
    replies: list[str] = field(default_factory=list)  # só na vez do adversário

    @property
    def turn(self) -> chess.Color:
        return self.fen.split()[1] == "w"


# ---------------------------------------------------------------------- livro / motor
def find_opening(book: OpeningBook, query: str) -> Opening | None:
    """Abertura do livro por ECO ("B90"), nome exato, rótulo "Nome (ECO)" ou trecho do nome.

    Entre várias linhas com o mesmo nome/código, devolve a mais curta (a posição que dá o nome)."""
    q = query.strip()
    if not q:
        return None
    if _ECO_RE.match(q):
        hits = [o for o in book.lines if o.eco == q.upper()]
    else:
        low = q.casefold()
        hits = [o for o in book.lines if o.name.casefold() == low or o.label().casefold() == low]
        if not hits:
            hits = [o for o in book.lines if low in o.name.casefold()]
    if not hits:
        return None
    return min(hits, key=lambda o: (o.ply, len(o.name), o.name))


def opening_choices(book: OpeningBook) -> list[str]:
    """Rótulos únicos "Nome (ECO)" para autocompletar, da linha mais curta para a mais longa."""
    seen: dict[str, int] = {}
    for o in book.lines:
        lab = o.label()
        if lab not in seen or o.ply < seen[lab]:
            seen[lab] = o.ply
    return sorted(seen, key=lambda s: (seen[s], s))


def suggest_move(
    board: chess.Board,
    engine: Engine,
    time_s: float = 0.15,
    book: OpeningBook | None = None,
    prefer_book_cp: int = 25,
) -> Suggestion | None:
    """Lance do motor para quem joga em ``board`` (tempo curto).

    Com ``book``, se o melhor lance do motor não for teoria e houver um lance do livro a até
    ``prefer_book_cp`` centipeões dele, prefere o mais popular desses (repertório mais "humano")."""
    if board.is_game_over():
        return None
    multipv = 3 if book is not None and prefer_book_cp > 0 else 1
    a = engine.analyse(board, f"rep:{key_of(board)}", AnalysisProfile("repertorio", time_s, multipv))
    vals: list[tuple[str, int]] = []
    for ln in a.lines:
        v = line_value(ln, board.turn)
        if ln.moves_uci and v is not None and chess.Move.from_uci(ln.moves_uci[0]) in board.legal_moves:
            vals.append((ln.moves_uci[0], v))
    if not vals:
        if a.best_move_uci is None:
            return None
        mv = chess.Move.from_uci(a.best_move_uci)
        return Suggestion(a.best_move_uci, board.san(mv), None, False)
    best_uci, best_v = vals[0]
    choice, value, from_book = best_uci, best_v, False
    if book is not None and prefer_book_cp > 0:
        known = {k.move_uci: k.lines for k in book.known_moves(board)}
        if best_uci not in known:
            close = [(u, v) for u, v in vals if u in known and best_v - v <= prefer_book_cp]
            if close:
                choice, value = max(close, key=lambda uv: (known[uv[0]], uv[1]))
                from_book = True
    return Suggestion(choice, board.san(chess.Move.from_uci(choice)), value, from_book)


# ---------------------------------------------------------------------- repertório
class Repertoire:
    def __init__(self, name: str, color: chess.Color, rep_id: int | None = None) -> None:
        self.name = name
        self.color = color
        self.id = rep_id
        self.nodes: dict[str, RepNode] = {}
        self.roots: list[str] = []  # posições de partida das linhas (normalmente a inicial)
        # (posição, lance) -> posição resultante: função pura das duas (EPD + lance), então nunca
        # precisa ser invalidada; evita refazer o tabuleiro a cada travessia do grafo
        self._child_cache: dict[tuple[str, str], str] = {}

    def __len__(self) -> int:
        return len(self.nodes)

    def __repr__(self) -> str:
        return f"Repertoire({self.name!r}, {color_name(self.color)}, {len(self)} posições)"

    def copy(self) -> Repertoire:
        other = Repertoire(self.name, self.color, self.id)
        other.nodes = {k: RepNode(n.fen, n.my_move, list(n.replies)) for k, n in self.nodes.items()}
        other.roots = list(self.roots)
        other._child_cache = dict(self._child_cache)
        return other

    @property
    def label(self) -> str:
        return f"{color_name(self.color)} — {self.name}"

    # ----------------------------------------------------------------- consultas
    def board_at(self, key: str) -> chess.Board:
        return chess.Board(self.nodes[key].fen)

    def node(self, board: chess.Board) -> RepNode | None:
        return self.nodes.get(key_of(board))

    def is_mine(self, board: chess.Board) -> bool:
        return board.turn == self.color

    def prepared_move(self, board: chess.Board) -> str | None:
        """O seu lance preparado nesta posição (None se não houver ou se não for a sua vez)."""
        node = self.nodes.get(key_of(board))
        return node.my_move if node is not None and board.turn == self.color else None

    def known_replies(self, board: chess.Board) -> list[str]:
        node = self.nodes.get(key_of(board))
        return list(node.replies) if node is not None and board.turn != self.color else []

    def edges(self, board: chess.Board) -> list[str]:
        """Lances que saem desta posição no repertório (o seu lance ou as respostas)."""
        node = self.nodes.get(key_of(board))
        if node is None:
            return []
        if board.turn == self.color:
            return [node.my_move] if node.my_move else []
        return list(node.replies)

    def cards(self) -> list[tuple[str, str]]:
        """(posição, lance preparado) — um cartão de revisão por posição sua com lance."""
        return [
            (k, n.my_move) for k, n in self.nodes.items() if n.my_move is not None and n.turn == self.color
        ]

    def children(self, key: str) -> list[tuple[str, str]]:
        """(lance, chave da posição resultante) para as arestas de ``key`` (sem refazer tabuleiros
        para arestas já vistas)."""
        return self._child_keys(key)

    def _child_keys(self, key: str) -> list[tuple[str, str]]:
        """(lance, chave da posição resultante) para as arestas de ``key``."""
        node = self.nodes.get(key)
        if node is None:
            return []
        if node.turn == self.color:
            ucis = [node.my_move] if node.my_move else []
        else:
            ucis = node.replies
        out: list[tuple[str, str]] = []
        board: chess.Board | None = None
        for uci in ucis:
            child = self._child_cache.get((key, uci))
            if child is None:
                if board is None:
                    board = chess.Board(node.fen)
                b = board.copy(stack=False)
                b.push(chess.Move.from_uci(uci))
                child = self._child_cache[(key, uci)] = key_of(b)
            out.append((uci, child))
        return out

    def parents(self) -> dict[str, list[tuple[str, str]]]:
        """chave -> [(chave do pai, lance)] (várias entradas = transposição)."""
        out: dict[str, list[tuple[str, str]]] = {}
        for k in self.nodes:
            for uci, child in self._child_keys(k):
                out.setdefault(child, []).append((k, uci))
        return out

    def depths(self) -> dict[str, int]:
        """Menor número de meio-lances desde uma raiz até cada posição alcançável."""
        dist: dict[str, int] = {}
        q: deque[str] = deque()
        for r in self.roots:
            if r in self.nodes and r not in dist:
                dist[r] = 0
                q.append(r)
        while q:
            k = q.popleft()
            for _uci, child in self._child_keys(k):
                if child not in dist and child in self.nodes:
                    dist[child] = dist[k] + 1
                    q.append(child)
        return dist

    def lines(self, max_lines: int = 2000) -> list[RepLine]:
        """Linhas da raiz às folhas, para exibição. Uma transposição encerra a linha (sem repetir
        a continuação, que aparece na primeira linha que chegou à posição)."""
        out: list[RepLine] = []
        expanded: set[str] = set()
        for root in self.roots:
            if root not in self.nodes or root in expanded:
                continue
            root_fen = self.nodes[root].fen
            stack: list[tuple[str, tuple[str, ...]]] = [(root, ())]
            while stack and len(out) < max_lines:
                k, moves = stack.pop()
                if k in expanded:
                    out.append(RepLine(root_fen, moves, transposes=True))
                    continue
                expanded.add(k)
                children = self._child_keys(k)
                if not children:
                    if moves:
                        out.append(RepLine(root_fen, moves))
                    continue
                for uci, child in reversed(children):  # pilha: a 1ª aresta sai primeiro
                    if child in self.nodes:
                        stack.append((child, (*moves, uci)))
        return out

    # ----------------------------------------------------------------- edição
    # ``key`` (opcional) = ``key_of(board)`` já calculada: ``board.epd()`` é caro e uma importação
    # grande passa milhares de vezes por aqui
    def _ensure(self, board: chess.Board, key: str | None = None) -> bool:
        k = key_of(board) if key is None else key
        if k in self.nodes:
            return False
        self.nodes[k] = RepNode(board.fen())
        return True

    def _add_edge(self, board: chess.Board, uci: str, replace: bool, key: str | None = None) -> str:
        """'novo' | 'existente' | 'substituido' | 'conflito'."""
        node = self.nodes[key_of(board) if key is None else key]
        if board.turn == self.color:
            if node.my_move is None:
                node.my_move = uci
                return "novo"
            if node.my_move == uci:
                return "existente"
            if replace:
                node.my_move = uci
                return "substituido"
            return "conflito"
        if uci in node.replies:
            return "existente"
        node.replies.append(uci)
        return "novo"

    def _start(self, board: chess.Board) -> int:
        """Garante a posição de partida; vira raiz se ainda não estava no repertório (a posição
        inicial padrão fica sempre em primeiro, para a árvore começar por ela)."""
        k = key_of(board)
        if not self._ensure(board, k):
            return 0
        if board.board_fen() == chess.STARTING_BOARD_FEN and board.turn == chess.WHITE:
            self.roots.insert(0, k)
        else:
            self.roots.append(k)
        return 1

    def add_line(self, start_fen: str, moves_uci: Iterable[str], replace: bool = False) -> AddResult:
        """Acrescenta lances alternados a partir de ``start_fen`` (de qualquer posição).

        Na sua vez o lance vira o preparado; se já houver OUTRO preparado, a linha para ali e o
        conflito é informado (``replace=True`` substitui e descarta o que ficou inalcançável)."""
        res = AddResult()
        try:
            board = chess.Board(start_fen)
        except ValueError as exc:
            res.error = f"FEN inválido: {exc}"
            return res
        res.new_positions += self._start(board)
        replaced = False
        k = key_of(board)
        for uci in moves_uci:
            try:
                mv = chess.Move.from_uci(uci)
            except ValueError:
                res.error = f"lance inválido: {uci}"
                break
            if mv not in board.legal_moves:
                res.error = f"lance ilegal {uci} em {board.fen()}"
                break
            existing = self.nodes[k].my_move
            status = self._add_edge(board, mv.uci(), replace, k)
            if status == "conflito":
                res.conflicts.append(Conflict(board.fen(), existing or "", mv.uci()))
                break
            replaced |= status == "substituido"
            res.added_moves += status in ("novo", "substituido")
            board.push(mv)
            child = key_of(board)
            self._child_cache[(k, mv.uci())] = child
            k = child
            res.new_positions += self._ensure(board, k)
        res.end_fen = board.fen()
        if replaced:
            self._gc()
        return res

    def set_prepared(self, board: chess.Board, uci: str, replace: bool = True) -> AddResult:
        """Define o seu lance numa posição do repertório (ex.: sugestão do motor para um buraco)."""
        return self.add_line(board.fen(), [uci], replace=replace)

    def remove_line(self, start_fen: str, moves_uci: Iterable[str]) -> int:
        """Remove o ÚLTIMO lance da linha e tudo o que ficar inalcançável a partir das raízes
        (continuações compartilhadas por transposição sobrevivem). Sem lances: remove a raiz.
        Devolve o número de posições removidas."""
        board = chess.Board(start_fen)
        moves = list(moves_uci)
        if key_of(board) not in self.nodes:
            return 0
        for uci in moves[:-1]:
            if uci not in self.edges(board):
                return 0
            board.push(chess.Move.from_uci(uci))
        if not moves:
            k = key_of(board)
            if k not in self.roots:
                return 0
            self.roots.remove(k)
            return self._gc()
        last = moves[-1]
        node = self.nodes.get(key_of(board))
        if node is None or last not in self.edges(board):
            return 0
        if board.turn == self.color:
            node.my_move = None
        else:
            node.replies.remove(last)
        return self._gc()

    def merge(self, other: Repertoire, replace: bool = False) -> AddResult:
        """Acrescenta as posições e arestas de ``other`` (mesma cor) a este repertório.

        Usado para juntar um repertório gerado em segundo plano sem perder o que foi editado
        enquanto isso: um lance seu diferente do já preparado vira conflito (ou substitui, com
        ``replace``) e o que depende dele fica de fora."""
        if other.color != self.color:
            raise ValueError("Repertórios de cores diferentes")
        res = AddResult()
        for r in other.roots:
            if r in other.nodes:
                res.new_positions += self._start(chess.Board(other.nodes[r].fen))
        for k, node in other.nodes.items():
            board = chess.Board(node.fen)
            for uci in other.edges(board):
                res.new_positions += self._ensure(board)
                existing = self.nodes[k].my_move
                status = self._add_edge(board, uci, replace)
                if status == "conflito":
                    res.conflicts.append(Conflict(board.fen(), existing or "", uci))
                    continue
                res.added_moves += status in ("novo", "substituido")
                child = board.copy(stack=False)
                child.push(chess.Move.from_uci(uci))
                res.new_positions += self._ensure(child)
        self._gc()
        return res

    def _gc(self) -> int:
        """Descarta posições inalcançáveis a partir das raízes e raízes sem lances."""
        self.roots = [r for r in self.roots if r in self.nodes and self._child_keys(r)]
        alive = set(self.depths())
        dead = [k for k in self.nodes if k not in alive]
        for k in dead:
            del self.nodes[k]
        return len(dead)

    # ----------------------------------------------------------------- PGN
    def import_pgn(self, text: str, replace: bool = False) -> ImportResult:
        """Importa todas as partidas do texto PGN, com variações (recursivamente).

        Variações na SUA vez são alternativas: o repertório guarda um lance por posição, então a
        linha principal (1ª variação) vence e as demais viram conflitos informados. ``replace``
        só vale contra lances que já estavam no repertório antes da importação."""
        res = ImportResult()
        stream = io.StringIO(text)
        while True:
            try:
                game = chess.pgn.read_game(stream)
            except (ValueError, RuntimeError) as exc:  # PGN muito corrompido
                res.errors.append(str(exc))
                break
            if game is None:
                break
            res.games += 1
            res.errors.extend(str(e) for e in game.errors)
            try:
                start = game.board()
            except ValueError as exc:
                res.errors.append(f"FEN inválido no cabeçalho: {exc}")
                continue
            res.new_positions += self._start(start)
            set_now: set[str] = set()
            stack: list[tuple[chess.pgn.GameNode, chess.Board, str]] = [(game, start, key_of(start))]
            while stack:
                gnode, board, k = stack.pop()
                pending: list[tuple[chess.pgn.GameNode, chess.Board, str]] = []
                mine = board.turn == self.color
                for var in gnode.variations:
                    mv = var.move
                    if not mv or mv not in board.legal_moves:
                        continue
                    node = self.nodes[k]
                    existing = node.my_move
                    own = mine and k in set_now  # lance definido NESTA importação: não substitui
                    status = self._add_edge(board, mv.uci(), replace and not own, k)
                    if status == "conflito":
                        res.conflicts.append(Conflict(board.fen(), existing or "", mv.uci()))
                        continue
                    if mine:
                        set_now.add(k)
                    res.added_moves += status in ("novo", "substituido")
                    child = board.copy(stack=False)
                    child.push(mv)
                    ck = self._child_cache[(k, mv.uci())] = key_of(child)
                    res.new_positions += self._ensure(child, ck)
                    pending.append((var, child, ck))
                stack.extend(reversed(pending))
        self._gc()
        return res

    def export_pgn(self) -> str:
        """O repertório como PGN com variações (uma partida por raiz)."""
        chunks: list[str] = []
        expanded: set[str] = set()
        for root in self.roots:
            if root not in self.nodes or root in expanded:
                continue
            board = self.board_at(root)
            game = chess.pgn.Game()
            game.headers["Event"] = f"Repertório ARGUS: {self.name}"
            game.headers["White"] = "Repertório" if self.color == chess.WHITE else "?"
            game.headers["Black"] = "Repertório" if self.color == chess.BLACK else "?"
            if board.fen() != chess.STARTING_FEN:
                game.setup(board)
            stack: list[tuple[chess.pgn.GameNode, chess.Board]] = [(game, board)]
            while stack:
                gnode, b = stack.pop()
                k = key_of(b)
                if k in expanded:
                    gnode.comment = "transpõe"
                    continue
                expanded.add(k)
                pending: list[tuple[chess.pgn.GameNode, chess.Board]] = []
                for uci in self.edges(b):
                    mv = chess.Move.from_uci(uci)
                    child = b.copy(stack=False)
                    child.push(mv)
                    pending.append((gnode.add_variation(mv), child))
                stack.extend(reversed(pending))
            exporter = chess.pgn.StringExporter(headers=True, variations=True, comments=True)
            chunks.append(game.accept(exporter))
        return "\n\n".join(chunks) + ("\n" if chunks else "")

    # ----------------------------------------------------------------- geração
    def generate_from_opening(
        self,
        opening: str | Opening,
        engine: Engine,
        human_model: HumanModel,
        depth_my_moves: int = 6,
        min_prob: float = 0.12,
        *,
        time_s: float = 0.15,
        min_reach: float = 0.02,
        max_positions: int = 120,
        book: OpeningBook | None = None,
        prefer_book_cp: int = 25,
        replace: bool = False,
        on_progress: Callable[[str], None] | None = None,
        stop: threading.Event | None = None,
    ) -> GenerationResult:
        """Repertório inicial automático a partir de uma abertura do livro (nome ou ECO).

        Acrescenta a linha nomeada e, da posição final dela, expande por ordem de probabilidade
        acumulada: na vez do adversário, as respostas do ``human_model`` com probabilidade ≥
        ``min_prob`` (a mais provável sempre; as outras só se a chance acumulada do caminho for
        ≥ ``min_reach``); na sua vez, o lance do motor (``suggest_move``; um lance já preparado
        é mantido). Cada caminho ganha até ``depth_my_moves`` lances seus. Se o modelo não
        conhecer a posição, supõe a melhor resposta do motor. ``max_positions`` limita quantas
        posições do adversário são expandidas."""
        if book is None:
            from argus.chess.openings import default_book

            book = default_book()
        if book is None:
            raise RuntimeError("Livro de aberturas indisponível")
        op = find_opening(book, opening) if isinstance(opening, str) else opening
        if op is None:
            raise ValueError(f"Abertura não encontrada no livro: {opening}")
        line = self.add_line(chess.STARTING_FEN, op.moves_uci, replace=replace)
        res = GenerationResult(op, line)
        if line.conflicts or line.error:
            return res  # a linha nomeada não cabe no repertório atual sem substituir lances
        board = chess.Board(line.end_fen)

        def say(text: str) -> None:
            if on_progress is not None:
                on_progress(text)

        def answer(b: chess.Board) -> chess.Board | None:
            """Garante o seu lance em ``b`` e devolve a posição resultante."""
            if b.is_game_over():
                return None
            uci = self.prepared_move(b)
            if uci is None:
                sug = suggest_move(b, engine, time_s, book, prefer_book_cp)
                res.engine_calls += 1
                if sug is None:
                    return None
                self._ensure(b)
                if self._add_edge(b, sug.uci, False) == "novo":
                    res.my_moves += 1
                uci = sug.uci
            child = b.copy(stack=False)
            child.push(chess.Move.from_uci(uci))
            self._ensure(child)
            return child

        tie = itertools.count()
        heap: list[tuple[float, int, str, int]] = []  # (-alcance, desempate, fen, lances seus restantes)
        if board.turn == self.color:
            nxt = answer(board)
            if nxt is not None and depth_my_moves > 1:
                heapq.heappush(heap, (-1.0, next(tie), nxt.fen(), depth_my_moves - 1))
        elif depth_my_moves > 0:
            heapq.heappush(heap, (-1.0, next(tie), board.fen(), depth_my_moves))
        done: set[str] = set()
        while heap:
            if stop is not None and stop.is_set():
                res.stopped = True
                break
            if res.expanded >= max_positions:
                res.stopped = True
                break
            neg, _, fen, left = heapq.heappop(heap)
            b = chess.Board(fen)
            k = key_of(b)
            if k in done or b.is_game_over():
                continue
            done.add(k)
            res.expanded += 1
            reach = -neg
            dist = _safe_distribution(human_model, b)  # cada posição é expandida uma vez só
            res.model_calls += 1
            ranked = sorted(dist.items(), key=lambda kv: -kv[1])
            picks = [(u, p) for u, p in ranked if p >= min_prob] or ranked[:1]
            if not picks:  # o modelo não conhece a posição: supõe a melhor resposta do motor
                sug = suggest_move(b, engine, time_s, None, 0)
                res.engine_calls += 1
                if sug is None:
                    continue
                picks = [(sug.uci, 1.0)]
                res.fallback_replies += 1
            for i, (uci, p) in enumerate(picks):
                r = reach * p
                if i > 0 and r < min_reach:
                    continue
                if self._add_edge(b, uci, False) == "novo":
                    res.replies += 1
                child = b.copy(stack=False)
                child.push(chess.Move.from_uci(uci))
                self._ensure(child)
                nxt = answer(child)
                if nxt is not None and left > 1:
                    heapq.heappush(heap, (-r, next(tie), nxt.fen(), left - 1))
            say(f"{res.expanded} posições · {res.my_moves} lances seus · {res.replies} respostas")
        return res

    # ----------------------------------------------------------------- buracos
    def _topo_order(self) -> list[str]:
        """Ordem topológica (DFS, pós-ordem invertida) das posições alcançáveis; arestas que
        voltam a uma posição da pilha (repetição) são ignoradas pelo chamador."""
        order: list[str] = []
        state: dict[str, int] = {}  # 1 = na pilha, 2 = concluída
        for root in self.roots:
            if root not in self.nodes or root in state:
                continue
            state[root] = 1
            stack: list[tuple[str, list[str]]] = [(root, [c for _, c in self._child_keys(root)])]
            while stack:
                k, todo = stack[-1]
                if todo:
                    c = todo.pop()
                    if c in self.nodes and c not in state:
                        state[c] = 1
                        stack.append((c, [cc for _, cc in self._child_keys(c)]))
                    continue
                state[k] = 2
                order.append(k)
                stack.pop()
        order.reverse()
        return order

    def holes(
        self,
        human_model: HumanModel,
        min_prob: float = 0.1,
        max_depth: int = 24,
        *,
        engine: Engine | None = None,
        time_s: float = 0.15,
        suggest_top: int = 8,
        include_line_ends: bool = True,
        limit: int = 50,
        book: OpeningBook | None = None,
        stop: threading.Event | None = None,
    ) -> list[Hole]:
        """Os buracos de ``hole_report`` (sem dizer se a busca foi interrompida)."""
        return self.hole_report(
            human_model, min_prob, max_depth, engine=engine, time_s=time_s, suggest_top=suggest_top,
            include_line_ends=include_line_ends, limit=limit, book=book, stop=stop,
        ).holes  # fmt: skip

    def hole_report(
        self,
        human_model: HumanModel,
        min_prob: float = 0.1,
        max_depth: int = 24,
        *,
        engine: Engine | None = None,
        time_s: float = 0.15,
        suggest_top: int = 8,
        include_line_ends: bool = True,
        limit: int = 50,
        book: OpeningBook | None = None,
        stop: threading.Event | None = None,
    ) -> HoleReport:
        """Respostas humanas comuns (≥ ``min_prob``) sem lance seu preparado, por importância.

        Importância = probabilidade acumulada de chegar à posição sem lance (soma de todos os
        caminhos, então transposições acumulam): o seu lance preparado passa adiante 100%; numa
        resposta do adversário, a probabilidade do modelo. Se o modelo não conhecer uma posição,
        as respostas do repertório dividem igualmente. Um buraco alcançado por vários caminhos
        aparece uma vez só (com o caminho mais provável). Só posições a menos de ``max_depth``
        meio-lances da raiz; ``include_line_ends=False`` ignora o fim das linhas (posições do
        adversário sem nenhuma resposta preparada). Com ``engine``, os ``suggest_top`` primeiros
        ganham uma sugestão de lance. ``stop`` interrompe (``HoleReport.stopped``: lista parcial).

        Só as raízes que nenhuma outra posição alcança começam com alcance 100%: uma raiz que
        também se alcança desde outra (ex.: linha que começou no meio de uma abertura e depois
        foi ligada à posição inicial) recebe só o que chega pelos pais."""
        order = self._topo_order()
        pos = {k: i for i, k in enumerate(order)}
        depth = self.depths()
        fed = {
            c for k in order for _uci, c in self._child_keys(k) if c in pos and pos[c] > pos[k]
        }  # alcançadas por uma aresta "para a frente" (ciclos de repetição não contam)
        reach: dict[str, float] = {r: 1.0 for r in self.roots if r in pos and r not in fed}
        best: dict[str, tuple[float, tuple[str, ...], str]] = {
            r: (1.0, (), self.nodes[r].fen) for r in reach
        }  # caminho mais provável até a posição: (probabilidade, lances, fen da raiz)
        hole_reach: dict[str, float] = {}  # posição sem lance seu -> alcance somado
        hole_best: dict[str, tuple[float, Hole]] = {}  # -> (maior contribuição, buraco exibido)
        stopped = False
        for k in order:
            if stop is not None and stop.is_set():
                stopped = True
                break
            r = reach.get(k, 0.0)
            d = depth.get(k)
            if r <= 0 or d is None or d >= max_depth:
                continue
            node = self.nodes[k]
            board = chess.Board(node.fen)
            if board.is_game_over():
                continue
            if board.turn == self.color:
                dist: dict[str, float] = {}
                probs = {node.my_move: 1.0} if node.my_move else {}
            else:
                dist = _safe_distribution(human_model, board)
                if not dist and node.replies:
                    dist = {u: 1.0 / len(node.replies) for u in node.replies}
                probs = {u: dist.get(u, 0.0) for u in node.replies}
            bp, bpath, broot = best[k]
            for uci, p in probs.items():
                b = board.copy(stack=False)
                b.push(chess.Move.from_uci(uci))
                c = key_of(b)
                if c not in pos or pos[c] <= pos[k] or p <= 0:
                    continue  # repetição de posição (ciclo) ou sem chance
                reach[c] = reach.get(c, 0.0) + r * p
                if c not in best or bp * p > best[c][0]:
                    best[c] = (bp * p, (*bpath, uci), broot)
            at_end = not node.replies
            if at_end and not include_line_ends:
                continue
            for uci, p in dist.items():
                if p < min_prob:
                    continue
                b = board.copy(stack=False)
                mv = chess.Move.from_uci(uci)
                san = b.san(mv)
                b.push(mv)
                if b.is_game_over():
                    continue
                c = key_of(b)
                child = self.nodes.get(c)
                if child is not None and child.my_move:
                    continue
                contrib = r * p
                hole_reach[c] = hole_reach.get(c, 0.0) + contrib
                if c not in hole_best or contrib > hole_best[c][0]:
                    hole = Hole(
                        b.fen(), node.fen, uci, san, p, contrib, broot, bpath, d, uci in node.replies, at_end
                    )
                    hole_best[c] = (contrib, hole)
        holes = [dataclasses.replace(h, reach=hole_reach[c]) for c, (_, h) in hole_best.items()]
        holes.sort(key=lambda h: (-h.reach, h.depth, h.reply_san))
        holes = holes[:limit]
        if engine is not None:
            out: list[Hole] = []
            for i, h in enumerate(holes):
                if i < suggest_top:
                    if stop is not None and stop.is_set():
                        stopped = True
                    else:
                        h = dataclasses.replace(
                            h, suggestion=suggest_move(chess.Board(h.fen), engine, time_s, book)
                        )
                out.append(h)
            holes = out
        return HoleReport(holes, stopped)


def _safe_distribution(model: HumanModel | None, board: chess.Board) -> dict[str, float]:
    if model is None:
        return {}
    try:
        return model.reply_distribution(board)
    except Exception:
        log.exception("Modelo humano falhou")
        return {}
