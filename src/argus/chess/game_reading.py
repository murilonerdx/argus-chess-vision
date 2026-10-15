"""Leitura da partida: para onde ela caminha, que padrão segue e quais lances estão sendo usados.

Tudo por regras explícitas e baratas (sem motor; poucos milissegundos por posição). A análise do
Stockfish já calculada entra só como dado: a tendência da avaliação (``eval_history``) e a projeção
da linha principal (``analysis``). As regras de cada detector estão na docstring da função e em
``docs/decisions/0016-game-reading.md``.

Princípio: só afirmar o que uma regra detectou. Sem avaliações suficientes não há tendência; sem
linha confiável do motor não há projeção; um lance que entrega material só vira "sacrifício"
quando a avaliação antes e depois confirma que não foi um erro. Se a raiz não é a posição inicial
(Monitor ligado no meio da partida, reancoragem), as contagens dizem "desde o início do
acompanhamento" e nada se afirma sobre o que aconteceu antes dela.

O replay da partida (EPD, SAN e tipos de cada lance) fica em cache por raiz e é estendido quando a
nova pilha de lances começa pela guardada: uma atualização parcial do motor (mesmos lances) não
refaz o replay, e um lance novo custa só esse lance.

Seções para a interface: Rumo · Estrutura e planos · Foco · Padrões · Lances usados.
"""

from __future__ import annotations

import enum
import threading
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

import chess

from argus.chess.coach import MATE_CP, line_cp_white, pov
from argus.chess.move_tags import PIECE_NAME, PIECE_VALUE, Tag, move_tags
from argus.chess.openings import Opening, OpeningBook
from argus.domain.types import EngineAnalysis

COLORS = (chess.WHITE, chess.BLACK)
FILE_A, FILE_B, FILE_C, FILE_D, FILE_E, FILE_F, FILE_G, FILE_H = range(8)
FILES = "abcdefgh"

RECENT_MOVES = 8  # lances de cada cor que contam como "recentes" (foco e alas)
PLAN_WINDOW = 10  # lances de cada cor examinados no "segue o padrão?"
PROJECTION_PLIES = 10  # meios-lances da linha principal projetados
TREND_PLIES = 8  # janela da tendência da avaliação
MIN_PROJECTION_DEPTH = 10  # linha parcial mais rasa que isso não é projetada (incerta demais)
MAX_BULLETS = 8
CLAMP_CP = 1500  # avaliações maiores (inclusive mate) saturam ao medir a tendência
EVEN_CP = 50  # |avaliação| abaixo disso = equilíbrio
TREND_MIN_CP = 40  # variação mínima para falar em tendência

PIECE_PLURAL = {
    chess.PAWN: "peões",
    chess.KNIGHT: "cavalos",
    chess.BISHOP: "bispos",
    chess.ROOK: "torres",
    chess.QUEEN: "damas",
    chess.KING: "reis",
}
_FEMININE = {chess.ROOK, chess.QUEEN}
WING_PHRASE = {"dama": "na ala da dama", "centro": "no centro", "rei": "na ala do rei"}
PHASE_PHRASE = {"abertura": "na abertura", "meio-jogo": "no meio-jogo", "final": "no final"}


def wing_of_file(file: int) -> str:
    """Ala de uma coluna: a–c = dama, d–e = centro, f–h = rei."""
    return "dama" if file <= FILE_C else ("centro" if file <= FILE_E else "rei")


def _rel_rank(square: int, color: chess.Color) -> int:
    """Fileira vista por ``color`` (0 = a primeira fileira dela)."""
    r = chess.square_rank(square)
    return r if color == chess.WHITE else 7 - r


def _front_mask(square: int, color: chess.Color) -> int:
    """Todas as casas das fileiras estritamente à frente de ``square`` (do ponto de vista de ``color``)."""
    r = chess.square_rank(square)
    if color == chess.WHITE:
        return (chess.BB_ALL << (8 * (r + 1))) & chess.BB_ALL
    return (1 << (8 * r)) - 1


def _adjacent_files(file: int) -> int:
    mask = 0
    if file > 0:
        mask |= chess.BB_FILES[file - 1]
    if file < 7:
        mask |= chess.BB_FILES[file + 1]
    return mask


def fmt_cp(v: int) -> str:
    """Avaliação em peões com vírgula ("+0,3", "−1,4"); mate como "+M3"."""
    if abs(v) >= MATE_CP - 1000:
        n = max(1, (MATE_CP - abs(v)) // 10)
        return f"{'+' if v > 0 else '−'}M{n}"
    return ("+" if v >= 0 else "−") + f"{abs(v) / 100:.1f}".replace(".", ",")


def _move_label(fullmove: int, color: chess.Color, san: str) -> str:
    return f"{fullmove}.{san}" if color == chess.WHITE else f"{fullmove}…{san}"


def _pawns_word(n: int) -> str:
    return "peão" if n == 1 else ("dois peões" if n == 2 else f"{n} peões")


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _de(c: chess.Color) -> str:
    return "das Brancas" if c == chess.WHITE else "das Pretas"


def _ck(c: chess.Color) -> str:
    """Sufixo estável das chaves dos itens ("white"/"black")."""
    return "white" if c == chess.WHITE else "black"


# ============================================================== tipos públicos
class Section(enum.StrEnum):
    RUMO = "Rumo"
    ESTRUTURA = "Estrutura e planos"
    FOCO = "Foco"
    PADROES = "Padrões"
    LANCES = "Lances usados"


SECTIONS: tuple[Section, ...] = tuple(Section)


class Tone(enum.StrEnum):
    GOOD = "bom"  # favorável a você
    BAD = "ruim"  # favorável ao adversário
    WARN = "alerta"  # pede atenção (rei exposto, roques opostos…)
    INFO = "info"


@dataclass(frozen=True)
class ReadingItem:
    section: Section
    key: str  # identificador estável ("trend", "structure:carlsbad", "storm:white"…)
    text: str  # frase curta (vai para ``bullets``)
    priority: int  # maior = mais importante
    tone: Tone = Tone.INFO
    detail: tuple[str, ...] = ()  # linhas extras mostradas só no painel


@dataclass(frozen=True)
class PlayedMove:
    """Um meio-lance já jogado (ou projetado) com o que as regras precisam saber dele."""

    ply: int  # 1 = primeiro lance a partir da raiz; a projeção continua a contagem
    number: int  # número do lance (1. e4 → 1)
    color: chess.Color
    uci: str
    san: str
    label: str  # "15.b4" / "15…b5"
    piece: chess.PieceType
    from_square: int
    to_square: int
    captured: chess.PieceType | None
    check: bool
    castle: str | None  # "O-O" | "O-O-O"
    enemy_king: int | None  # casa do rei adversário antes do lance
    tags: tuple[Tag, ...] = ()
    projected: bool = False
    aim: str | None = None  # ala do rei adversário quando bispo/torre/dama passa a mirar a zona dele

    @property
    def wing(self) -> str:
        """Ala do lance: a do rei mirado (peças de longo alcance) ou a da casa de destino."""
        return self.aim or wing_of_file(chess.square_file(self.to_square))


@dataclass(frozen=True)
class OpeningReading:
    opening: Opening | None  # abertura nomeada mais recente alcançada
    in_theory: bool  # posição atual ainda está no livro
    exit_ply: int | None = None  # meio-lance (1-based) que saiu do livro
    exit_move: str | None = None  # "Qc2" / "…c6"
    exit_number: int | None = None  # número do lance
    exit_color: chess.Color | None = None
    theory: tuple[str, ...] = ()  # o que o livro seguia naquela posição ("…Nbd7", "…h6")

    def text(self) -> str:
        name = self.opening.label() if self.opening is not None else "sem nome no livro"
        if self.in_theory:
            return f"Abertura: {name} — na teoria"
        head = f"Abertura: {name} — saiu da teoria no lance {self.exit_number} com {self.exit_move}"
        if self.theory:
            return f"{head}; a teoria seguia {'/'.join(self.theory)}"
        return f"{head} (as linhas do livro terminavam ali)"


@dataclass(frozen=True)
class PawnReport:
    color: chess.Color
    passed: tuple[int, ...]
    isolated: tuple[int, ...]
    backward: tuple[int, ...]
    doubled_files: tuple[int, ...]
    islands: int


@dataclass(frozen=True)
class MovePattern:
    """Lance-chave de um plano: tipo de peça + casas (ou colunas) de destino, opcionalmente a coluna de origem."""

    piece: chess.PieceType
    to: frozenset[int] = frozenset()
    to_files: frozenset[int] = frozenset()
    from_files: frozenset[int] = frozenset()
    push: bool = False  # só avanço de peão sem captura (recapturas não "seguem o plano")

    def matches(self, mv: PlayedMove) -> bool:
        if mv.piece != self.piece or mv.castle or (self.push and mv.captured is not None):
            return False
        if self.to and mv.to_square not in self.to:
            return False
        if self.to_files and chess.square_file(mv.to_square) not in self.to_files:
            return False
        return not self.from_files or chess.square_file(mv.from_square) in self.from_files


@dataclass(frozen=True)
class SidePlan:
    color: chess.Color
    text: str  # plano típico em pt-BR
    wing: str | None  # ala do plano ("dama" | "centro" | "rei"); None = misto
    key: str  # lances-chave resumidos ("b4–b5")
    patterns: tuple[MovePattern, ...] = ()


@dataclass(frozen=True)
class Structure:
    key: str  # "iqp", "hanging", "carlsbad", "maroczy", "open_sicilian", "french_chain",
    # "kid_center", "stonewall", "open_center", "symmetric"
    owner: chess.Color | None  # lado "dono" da estrutura (None = simétrica/aberta)
    name: str
    rule: str  # regra que detectou (explicação)
    plans: tuple[SidePlan, ...]

    @property
    def id(self) -> str:
        if self.owner is None:
            return self.key
        return f"{self.key}:{'white' if self.owner == chess.WHITE else 'black'}"


class Adherence(enum.StrEnum):
    FOLLOWING = "segue o plano"
    DEVIATING = "desvia do plano típico"
    NOT_STARTED = "plano típico ainda não iniciado"


@dataclass(frozen=True)
class PlanAdherence:
    structure: str  # Structure.id
    color: chess.Color
    status: Adherence
    evidence: tuple[str, ...]  # lances jogados que comprovam ("15.b4", "17.b5")
    predicted: tuple[str, ...] = ()  # lances-chave que a linha do motor prevê
    since_ply: int = 0  # posição (ply) desde a qual a estrutura vale; só lances depois dela contam


@dataclass(frozen=True)
class Trend:
    perspective: chess.Color
    points: tuple[tuple[int, int], ...]  # (ply, cp na perspectiva)
    start: int
    end: int
    leader: chess.Color | None  # quem está melhor no fim da janela (None = equilíbrio)
    text: str

    @property
    def delta(self) -> int:
        return max(-CLAMP_CP, min(CLAMP_CP, self.end)) - max(-CLAMP_CP, min(CLAMP_CP, self.start))


@dataclass(frozen=True)
class Maneuver:
    color: chess.Color
    piece: chess.PieceType
    path: tuple[int, ...]

    def text(self) -> str:
        return f"{PIECE_NAME[self.piece].capitalize()} " + "→".join(chess.square_name(s) for s in self.path)


@dataclass(frozen=True)
class Projection:
    moves: tuple[PlayedMove, ...]
    eval_cp: int | None  # perspectiva da leitura
    mate: int | None  # perspectiva das Brancas (como no motor)
    maneuvers: tuple[Maneuver, ...]
    captures: dict[chess.Color, tuple[chess.PieceType, ...]]  # o que cada cor captura na linha
    trades: tuple[str, ...]  # "damas", "cavalo por bispo"
    castles: tuple[PlayedMove, ...]
    breaks: tuple[PlayedMove, ...]  # rupturas de peão (contato com peão adversário)
    end_fen: str
    end_phase: str
    end_kind: str | None  # "final de torres"… (None fora do final)
    end_material: str
    structures_after: tuple[Structure, ...]
    text: str


@dataclass(frozen=True)
class SideFocus:
    color: chess.Color
    recent: tuple[str, ...]  # lances considerados (rótulos)
    wings: dict[str, int]
    dominant: str | None
    projected_wings: dict[str, int]
    projected_dominant: str | None
    approach: tuple[str, ...]  # lances que aproximaram peças do rei adversário
    storm: tuple[str, ...]  # lances de peão de uma avalanche contra o rei (vazio = não há)
    storm_target: int | None  # casa do rei atacado pela avalanche


@dataclass(frozen=True)
class FileInfo:
    file: int
    kind: str  # "aberta" | "semiaberta"
    for_color: chess.Color | None  # semiaberta para quem (sem peões próprios); None se aberta
    occupants: dict[chess.Color, tuple[str, ...]]  # torres/damas ("Rc1")


@dataclass(frozen=True)
class Outpost:
    color: chess.Color  # quem aproveita a casa
    square: int
    occupant: chess.PieceType | None  # peça própria já instalada


@dataclass(frozen=True)
class KingSafety:
    color: chess.Color
    king: int
    shield: int  # 0..3 peões no escudo
    attackers: int  # peças adversárias atacando a zona do rei
    open_files: int  # colunas sem peão próprio perto do rei
    in_center: bool  # rei ainda em d/e com colunas abertas, meio-jogo
    level: str  # "seguro" | "atenção" | "exposto"


@dataclass(frozen=True)
class MoveStats:
    color: chess.Color
    moves: int
    by_piece: dict[chess.PieceType, int]  # roque conta como "roque", não como lance de rei
    castles: int
    captures: int
    checks: int
    castle: str | None  # "O-O" | "O-O-O"
    castle_number: int | None  # número do lance do roque
    tags: dict[Tag, int]


@dataclass(frozen=True)
class Motif:
    key: str  # "fianchetto", "avalanche", "minority", "exchange_sac" (confirmado), "exchange_loss"
    # (a avaliação caiu), "exchange" (sem avaliação), "back_and_forth"
    color: chess.Color
    text: str
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class GameReading:
    my_color: chess.Color | None
    perspective: chess.Color
    ply: int  # lances desde a raiz
    phase: str
    material: str
    opening: OpeningReading | None
    structures: tuple[Structure, ...]
    pawns: dict[chess.Color, PawnReport]
    trend: Trend | None
    projection: Projection | None
    focus: dict[chess.Color, SideFocus]
    opposite_castling: bool
    files: tuple[FileInfo, ...]
    outposts: dict[chess.Color, tuple[Outpost, ...]]
    king_safety: dict[chess.Color, KingSafety]
    stats: dict[chess.Color, MoveStats]
    motifs: tuple[Motif, ...]
    adherence: tuple[PlanAdherence, ...]
    items: tuple[ReadingItem, ...] = field(default_factory=tuple)
    tracked_from: int | None = None  # número do lance da raiz quando ela não é a posição inicial
    structure_since: dict[str, int] = field(default_factory=dict)  # Structure.id → ply em que surgiu

    def bullets(self, limit: int = MAX_BULLETS) -> list[str]:
        """Frases curtas para a interface, da mais importante para a menos."""
        ranked = sorted(enumerate(self.items), key=lambda it: (-it[1].priority, it[0]))
        return [it.text for _, it in ranked[:limit]]

    def by_section(self) -> dict[Section, list[ReadingItem]]:
        out: dict[Section, list[ReadingItem]] = {s: [] for s in SECTIONS}
        for it in sorted(self.items, key=lambda i: -i.priority):
            out[it.section].append(it)
        return out

    def item(self, key: str) -> ReadingItem | None:
        return next((it for it in self.items if it.key == key), None)

    @property
    def structure_keys(self) -> tuple[str, ...]:
        return tuple(s.key for s in self.structures)


# =============================================================== voz (você/adversário)
@dataclass(frozen=True)
class _Voice:
    my: chess.Color | None

    @staticmethod
    def name(c: chess.Color) -> str:
        return "Brancas" if c == chess.WHITE else "Pretas"

    def label(self, c: chess.Color) -> str:
        if self.my is None:
            return self.name(c)
        return f"Você ({self.name(c)})" if c == self.my else f"Adversário ({self.name(c)})"

    def short(self, c: chess.Color) -> str:
        if self.my is None:
            return self.name(c)
        return "você" if c == self.my else "adversário"

    def de(self, c: chess.Color) -> str:
        base = "das Brancas" if c == chess.WHITE else "das Pretas"
        if self.my is None:
            return base
        return f"{base} ({'você' if c == self.my else 'adversário'})"

    def para(self, c: chess.Color) -> str:
        if self.my is None:
            return f"para as {self.name(c)}"
        return "para você" if c == self.my else "para o adversário"

    def por(self, c: chess.Color) -> str:
        if self.my is None:
            return "pelas Brancas" if c == chess.WHITE else "pelas Pretas"
        return "por você" if c == self.my else "pelo adversário"

    def a_favor(self, c: chess.Color) -> str:
        if self.my is None:
            return f"a favor {self.de(c)}"
        return "a seu favor" if c == self.my else "a favor do adversário"

    def adv(self, c: chess.Color) -> str:
        if self.my is None:
            return f"A vantagem {self.de(c)}"
        return "Sua vantagem" if c == self.my else "A vantagem do adversário"

    def tone(self, c: chess.Color, favorable: bool = True) -> Tone:
        if self.my is None:
            return Tone.INFO
        return Tone.GOOD if (c == self.my) == favorable else Tone.BAD


# ================================================================ replay da partida
_TAG_CACHE: dict[tuple[str, str], tuple[Tag, ...]] = {}


def _tags(board: chess.Board, move: chess.Move, epd: str) -> tuple[Tag, ...]:
    """``move_tags`` com cache por (posição, lance): o Monitor relê a partida a cada lance."""
    key = (epd, move.uci())
    hit = _TAG_CACHE.get(key)
    if hit is None:
        if len(_TAG_CACHE) > 50_000:
            _TAG_CACHE.clear()
        hit = _TAG_CACHE[key] = move_tags(board, move)
    return hit


def _aim(b: chess.Board, mv: chess.Move, piece: chess.PieceType, enemy_king: int | None) -> str | None:
    """Ala do rei adversário se bispo/torre/dama, depois de ``mv``, ataca a zona dele (rei + vizinhas).

    Um Bb3 que mira g8 joga "na ala do rei", não na ala da dama da casa de destino.
    """
    if piece not in (B_, R_, Q_) or enemy_king is None:
        return None
    to = mv.to_square
    occ = (b.occupied & ~chess.BB_SQUARES[mv.from_square]) | chess.BB_SQUARES[to]
    att = 0
    if piece != R_:
        att |= chess.BB_DIAG_ATTACKS[to][chess.BB_DIAG_MASKS[to] & occ]
    if piece != B_:
        att |= chess.BB_RANK_ATTACKS[to][chess.BB_RANK_MASKS[to] & occ]
        att |= chess.BB_FILE_ATTACKS[to][chess.BB_FILE_MASKS[to] & occ]
    zone = chess.BB_KING_ATTACKS[enemy_king] | chess.BB_SQUARES[enemy_king]
    return wing_of_file(chess.square_file(enemy_king)) if att & zone else None


def _record(
    b: chess.Board, mv: chess.Move, ply: int, projected: bool, tags: tuple[Tag, ...] = ()
) -> PlayedMove:
    """Descreve ``mv`` (legal em ``b``, ainda não jogado)."""
    color = b.turn
    piece = b.piece_type_at(mv.from_square) or chess.PAWN
    if b.is_en_passant(mv):
        captured: chess.PieceType | None = chess.PAWN
    else:
        captured = b.piece_type_at(mv.to_square) if b.is_capture(mv) else None
    castle = None
    if b.is_castling(mv):
        castle = "O-O" if b.is_kingside_castling(mv) else "O-O-O"
    san = b.san(mv)
    enemy_king = b.king(not color)
    return PlayedMove(
        ply=ply,
        number=b.fullmove_number,
        color=color,
        uci=mv.uci(),
        san=san,
        label=_move_label(b.fullmove_number, color, san),
        piece=piece,
        from_square=mv.from_square,
        to_square=mv.to_square,
        captured=captured,
        check=san.endswith(("+", "#")),
        castle=castle,
        enemy_king=enemy_king,
        tags=tags,
        projected=projected,
        aim=_aim(b, mv, piece, enemy_king) if castle is None else None,
    )


@dataclass(frozen=True)
class _Replay:
    """Partida reproduzida desde a raiz. Imutável: vai para o cache e é estendida por prefixo."""

    stack: tuple[chess.Move, ...]
    moves: tuple[PlayedMove, ...]
    keys: tuple[str, ...]  # "colocação lado" de cada posição (0 = raiz)
    named: tuple[Opening | None, ...]  # nome do livro de cada posição (vazio sem livro)
    in_book: tuple[bool, ...]
    pawns: tuple[tuple[int, int], ...]  # (peões brancos, peões pretos) de cada posição
    end: chess.Board  # última posição, sem pilha (nunca alterada: copiar antes de estender)
    end_epd: str


REPLAY_CACHE_SIZE = 8  # partidas guardadas (Monitor, Planejador, reancoragens recentes…)
# (FEN da raiz, livro, replay); a mais recente no fim. Mais de uma partida pode ter a mesma raiz.
_REPLAY_CACHE: list[tuple[str, OpeningBook | None, _Replay]] = []
_REPLAY_LOCK = threading.Lock()


def _pawn_key(b: chess.Board) -> tuple[int, int]:
    return b.pawns & b.occupied_co[chess.WHITE], b.pawns & b.occupied_co[chess.BLACK]


def _grow(
    base: _Replay | None, start: chess.Board, new: Sequence[chess.Move], book: OpeningBook | None
) -> _Replay:
    """Estende ``base`` (ou começa em ``start``, a raiz) com os lances ``new``."""
    moves = list(base.moves) if base is not None else []
    keys = list(base.keys) if base is not None else []
    named = list(base.named) if base is not None else []
    in_book = list(base.in_book) if base is not None else []
    pawns = list(base.pawns) if base is not None else []
    b = (base.end if base is not None else start).copy(stack=False)

    def visit() -> str:
        epd = b.epd()
        keys.append(" ".join(epd.split(" ", 2)[:2]))
        pawns.append(_pawn_key(b))
        if book is not None:
            name, known = book.lookup_epd(epd)
            named.append(name)
            in_book.append(known)
        return epd

    epd = base.end_epd if base is not None else visit()
    for mv in new:
        moves.append(_record(b, mv, len(moves) + 1, False, _tags(b, mv, epd)))
        b.push(mv)
        epd = visit()
    stack = (base.stack if base is not None else ()) + tuple(new)
    return _Replay(stack, tuple(moves), tuple(keys), tuple(named), tuple(in_book), tuple(pawns), b, epd)


def _cut(rp: _Replay, k: int, end: chess.Board) -> _Replay:
    """Os ``k`` primeiros lances de ``rp`` (``end`` = posição depois deles)."""
    return _Replay(
        rp.stack[:k],
        rp.moves[:k],
        rp.keys[: k + 1],
        rp.named[: k + 1],
        rp.in_book[: k + 1],
        rp.pawns[: k + 1],
        end.copy(stack=False),
        end.epd(),
    )


def _common(a: Sequence[chess.Move], b: Sequence[chess.Move]) -> int:
    k, limit = 0, min(len(a), len(b))
    while k < limit and a[k] == b[k]:
        k += 1
    return k


def _replay(board: chess.Board, book: OpeningBook | None) -> _Replay:
    """Replay de ``board`` desde a raiz, reaproveitando do cache a partida com maior prefixo comum."""
    root = board.root()
    root_fen = root.fen()
    stack = board.move_stack
    with _REPLAY_LOCK:
        same_root = [e for e in _REPLAY_CACHE if e[0] == root_fen and e[1] is book]
    best: _Replay | None = None
    k = 0
    for _, _, cand in same_root:
        kc = _common(cand.stack, stack)
        if best is None or kc > k:
            best, k = cand, kc
    if best is not None and k == len(stack):  # a partida é a guardada ou um prefixo dela (voltou lances)
        return best if k == len(best.stack) else _cut(best, k, board)
    if best is None or k == 0:
        rp = _grow(None, root, stack, book)
    elif k == len(best.stack):
        rp = _grow(best, root, stack[k:], book)
    else:  # divergiu no lance k: refaz só dali em diante
        pos = root.copy(stack=False)
        for mv in stack[:k]:
            pos.push(mv)
        rp = _grow(_cut(best, k, pos), root, stack[k:], book)
    with _REPLAY_LOCK:
        if best is not None and k == len(best.stack):  # extensão: substitui a versão curta
            _REPLAY_CACHE[:] = [e for e in _REPLAY_CACHE if e[2] is not best]
        _REPLAY_CACHE.append((root_fen, book, rp))
        del _REPLAY_CACHE[:-REPLAY_CACHE_SIZE]
    return rp


def _key_of_fen(fen: str) -> str:
    return " ".join(fen.split(" ", 2)[:2])


# ==================================================================== abertura
def read_opening(board: chess.Board, book: OpeningBook) -> OpeningReading | None:
    """Abertura alcançada e, se a partida saiu do livro, onde e o que a teoria seguia.

    Regra: a "saída da teoria" é o lance que levou da ÚLTIMA posição do livro para fora dele
    (normalmente a primeira posição fora do livro; se a partida voltar ao livro por transposição,
    vale a saída mais recente). A teoria naquela posição = ``known_moves`` (até 3, as mais jogadas).
    """
    return _read_opening(board, book, _replay(board, book))


def _read_opening(board: chess.Board, book: OpeningBook, rp: _Replay) -> OpeningReading | None:
    opening = next((n for n in reversed(rp.named) if n is not None), None)
    if rp.in_book and rp.in_book[-1]:
        return OpeningReading(opening, True)
    k = next((i for i in range(len(rp.in_book) - 1, -1, -1) if rp.in_book[i]), None)
    if k is None:
        return OpeningReading(opening, False) if opening is not None else None
    pos = board.root()
    for mv in board.move_stack[:k]:
        pos.push(mv)
    exit_mv = rp.moves[k]
    prefix = "" if exit_mv.color == chess.WHITE else "…"
    theory = tuple(f"{prefix}{km.san}" for km in book.known_moves(pos)[:3])
    return OpeningReading(
        opening,
        False,
        exit_ply=k + 1,
        exit_move=f"{prefix}{exit_mv.san}",
        exit_number=pos.fullmove_number,
        exit_color=exit_mv.color,
        theory=theory,
    )


# ====================================================================== peões
def pawn_report(board: chess.Board, color: chess.Color) -> PawnReport:
    """Peões passados, isolados, atrasados, dobrados e ilhas de ``color``.

    * passado: nenhum peão adversário à frente na mesma coluna ou nas vizinhas;
    * isolado: nenhum peão próprio nas colunas vizinhas;
    * atrasado: não isolado, todos os peões próprios vizinhos estão À FRENTE dele (nenhum pode
      defendê-lo), a casa à frente é atacada por peão adversário e a coluna é semiaberta para o
      adversário (o peão pode ser atacado de frente) — a definição usual com a exigência prática
      da coluna semiaberta;
    * dobrados: colunas com 2+ peões; ilhas: grupos de colunas vizinhas com peões.
    """
    own = board.pieces_mask(chess.PAWN, color)
    enemy = board.pieces_mask(chess.PAWN, not color)
    passed: list[int] = []
    isolated: list[int] = []
    backward: list[int] = []
    for sq in chess.scan_forward(own):
        f = chess.square_file(sq)
        adj = _adjacent_files(f)
        front = _front_mask(sq, color)
        if not enemy & (adj | chess.BB_FILES[f]) & front:
            passed.append(sq)
        if not own & adj:
            isolated.append(sq)
            continue
        if own & adj & ~front:
            continue  # há vizinho atrás ou ao lado: pode ser apoiado
        stop = sq + 8 if color == chess.WHITE else sq - 8
        if (
            0 <= stop < 64
            and chess.BB_PAWN_ATTACKS[color][stop] & enemy
            and not enemy & chess.BB_FILES[f] & front
        ):
            backward.append(sq)
    counts = [chess.popcount(own & chess.BB_FILES[f]) for f in range(8)]
    islands = sum(1 for f in range(8) if counts[f] and (f == 0 or not counts[f - 1]))
    return PawnReport(
        color,
        tuple(passed),
        tuple(isolated),
        tuple(backward),
        tuple(f for f in range(8) if counts[f] >= 2),
        islands,
    )


class _Pawns:
    """Peões por coluna em fileiras RELATIVAS (0 = 1ª fileira daquela cor)."""

    def __init__(self, white: int, black: int) -> None:
        self.all = white | black
        self.ranks: dict[chess.Color, list[list[int]]] = {c: [[] for _ in range(8)] for c in COLORS}
        self.total: dict[chess.Color, int] = {}
        for c, mask in ((chess.WHITE, white), (chess.BLACK, black)):
            self.total[c] = chess.popcount(mask)
            for sq in chess.scan_forward(mask):
                self.ranks[c][chess.square_file(sq)].append(_rel_rank(sq, c))

    def on(self, c: chess.Color, f: int, *rel: int) -> bool:
        return any(r in rel for r in self.ranks[c][f])

    def none(self, c: chess.Color, f: int) -> bool:
        return not self.ranks[c][f]

    def count(self, c: chess.Color, f: int) -> int:
        return len(self.ranks[c][f])

    def can_push(self, c: chess.Color, sq: int) -> bool:
        """Um peão de ``c`` ainda pode AVANÇAR até ``sq``: há peão próprio atrás dele na coluna e o
        caminho até ``sq`` (inclusive) não tem peão de ninguém. Falso se o avanço já foi feito (peão
        próprio em ``sq`` ou além) ou se um peão bloqueia."""
        f, r = chess.square_file(sq), _rel_rank(sq, c)
        behind = [x for x in self.ranks[c][f] if x < r]
        if not behind:
            return False
        for rr in range(max(behind) + 1, r + 1):
            if self.all & chess.BB_SQUARES[chess.square(f, rr if c == chess.WHITE else 7 - rr)]:
                return False
        return True

    def pawn_behind(self, c: chess.Color, sq: int) -> int:
        """Casa do peão de ``c`` mais avançado atrás de ``sq`` na coluna (supõe que exista)."""
        f, r = chess.square_file(sq), _rel_rank(sq, c)
        rr = max(x for x in self.ranks[c][f] if x < r)
        return chess.square(f, rr if c == chess.WHITE else 7 - rr)


class _Mirror:
    """Escreve planos no referencial canônico (dono da estrutura = Brancas) e espelha para as Pretas.

    Com os peões da posição (``p``), os avanços de peão do texto e da chave são filtrados: um avanço
    já feito (peão próprio na casa) ou bloqueado por peão não é sugerido.
    """

    def __init__(self, owner: chess.Color, p: _Pawns | None = None) -> None:
        self.flip = owner == chess.BLACK
        self.p = p

    def sq(self, name: str) -> int:
        s = chess.parse_square(name)
        return chess.square_mirror(s) if self.flip else s

    def n(self, name: str) -> str:
        return chess.square_name(self.sq(name))

    def mv(self, text: str, side: chess.Color) -> str:
        """``"Ne5"`` canônico → lance de ``side`` na orientação real (``"…Ne4"`` se espelhado e preto)."""
        return ("…" if side == chess.BLACK else "") + text[:-2] + self.n(text[-2:])

    def mvs(self, side: chess.Color, *texts: str) -> str:
        return ", ".join(self.mv(t, side) for t in texts)

    def can(self, side: chess.Color, name: str) -> bool:
        return self.p is None or self.p.can_push(side, self.sq(name))

    def push(self, side: chess.Color, name: str) -> str:
        """Avanço de peão (``"…f5"``) ou "" se já foi feito ou está bloqueado."""
        return self.mv(name, side) if self.can(side, name) else ""

    def chain(self, side: chess.Color, *names: str) -> str:
        """Avanços seguidos na mesma coluna (``"b4–b5"``) só com o que ainda falta. Se o começo já
        foi jogado, parte da casa atual do peão (``"c4–c5"`` com o peão em c4); "" se nada falta."""
        left = [n for n in names if self.can(side, n)]
        if not left:
            return ""
        pre = "…" if side == chess.BLACK else ""
        squares = [self.n(n) for n in left]
        if len(left) < len(names) and self.p is not None:
            squares.insert(0, chess.square_name(self.p.pawn_behind(side, self.sq(left[0]))))
        return pre + "–".join(squares)

    def shade(self, canonical: str) -> str:
        """Espelhar troca a cor das casas: "claras" ↔ "escuras"."""
        if not self.flip:
            return canonical
        return "escuras" if canonical == "claras" else "claras"

    def pat(self, piece: chess.PieceType, *names: str, files: str = "", from_files: str = "") -> MovePattern:
        """Peão sem ``from_files`` = avanço (sem captura); com ``from_files`` aceita capturas."""
        return MovePattern(
            piece,
            frozenset(self.sq(n) for n in names),
            frozenset(FILES.index(f) for f in files),
            frozenset(FILES.index(f) for f in from_files),
            push=piece == chess.PAWN and not from_files,
        )


def _join(parts: Iterable[str], sep: str = ", ") -> str:
    return sep.join(x for x in parts if x)


P_, N_, B_, R_, Q_ = chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN

_STRUCT_CACHE: dict[tuple[int, int], tuple[Structure, ...]] = {}


def detect_structures(board: chess.Board) -> tuple[Structure, ...]:
    """Estruturas de peões reconhecidas, com planos típicos de cada lado (regras na docstring de cada caso).

    As regras usam fileiras relativas: cada estrutura é descrita com o "dono" nas Brancas e vale
    espelhada para as Pretas (ex.: o IQP das Pretas é o peão d5 sem peões c/e pretos). Só dependem
    dos peões, então o resultado fica em cache pela estrutura de peões.
    """
    return _structures_of(*_pawn_key(board))


def _structures_of(white: int, black: int) -> tuple[Structure, ...]:
    hit = _STRUCT_CACHE.get((white, black))
    if hit is None:
        if len(_STRUCT_CACHE) > 4096:
            _STRUCT_CACHE.clear()
        hit = _STRUCT_CACHE[(white, black)] = _detect(_Pawns(white, black), white, black)
    return hit


def _detect(p: _Pawns, white: int, black: int) -> tuple[Structure, ...]:
    found: list[Structure] = []
    for c in COLORS:
        o = not c
        # IQP: um único peão d (d4/d5 relativos), sem peões próprios em c/e e sem peão adversário em d.
        d_ranks = p.ranks[c][FILE_D]
        if (
            len(d_ranks) == 1
            and d_ranks[0] in (3, 4)
            and p.none(c, FILE_C)
            and p.none(c, FILE_E)
            and p.none(o, FILE_D)
        ):
            found.append(_iqp(c, d_ranks[0], p))
        # Peões pendentes: c e d lado a lado (4ª/5ª relativas), sem peões próprios em b/e e sem
        # peões adversários em c/d (as colunas semiabertas é que os deixam "pendentes").
        c_ranks = p.ranks[c][FILE_C]
        if (
            len(c_ranks) == 1
            and len(d_ranks) == 1
            and c_ranks[0] == d_ranks[0]
            and c_ranks[0] in (3, 4)
            and p.none(c, FILE_B)
            and p.none(c, FILE_E)
            and p.none(o, FILE_C)
            and p.none(o, FILE_D)
        ):
            found.append(_hanging(c, c_ranks[0], p))
        # Carlsbad (dono = lado da minoria): d4 + e2/e3 sem peão c × d5 + c6/c7 sem peão e.
        if (
            p.on(c, FILE_D, 3)
            and p.on(c, FILE_E, 1, 2)
            and p.none(c, FILE_C)
            and p.on(o, FILE_D, 3)
            and p.on(o, FILE_C, 1, 2)
            and p.none(o, FILE_E)
        ):
            found.append(_carlsbad(c, p))
        # Maroczy: c4 + e4 sem peão d × sem peão c, com peão d em d6/d7.
        maroczy = (
            p.on(c, FILE_C, 3)
            and p.on(c, FILE_E, 3)
            and p.none(c, FILE_D)
            and p.none(o, FILE_C)
            and p.on(o, FILE_D, 1, 2)
        )
        if maroczy:
            found.append(_maroczy(c, p))
        # Siciliana aberta: dono sem peão d, com e4 e o peão c atrás (c2/c3) × adversário sem peão c,
        # com o peão d em d7/d6 e um peão e. As fileiras separam a Siciliana das aberturas de d4 com
        # …dxc4 (QGA, Eslava, Catalã, Nimzo), onde é o peão d4 que encara o e6.
        if (
            not maroczy
            and p.none(c, FILE_D)
            and p.on(c, FILE_E, 3)
            and p.on(c, FILE_C, 1, 2)
            and p.none(o, FILE_C)
            and p.on(o, FILE_D, 1, 2)
            and not p.none(o, FILE_E)
        ):
            found.append(_open_sicilian(c, p))
        # Cadeia da Francesa avançada: e5 + d4 × e6 + d5.
        if p.on(c, FILE_E, 4) and p.on(c, FILE_D, 3) and p.on(o, FILE_E, 2) and p.on(o, FILE_D, 3):
            found.append(_french_chain(c, p))
        # Centro fechado tipo Índia do Rei: d5 + e4 × d6 + e5.
        if p.on(c, FILE_D, 4) and p.on(c, FILE_E, 3) and p.on(o, FILE_D, 2) and p.on(o, FILE_E, 3):
            found.append(_kid_center(c, p))
        # Stonewall: d4 + e3 + f4 (d5/e6/f5 para as Pretas).
        if p.on(c, FILE_D, 3) and p.on(c, FILE_E, 2) and p.on(c, FILE_F, 3):
            found.append(_stonewall(c, p))
    # Centro aberto: nenhum peão nas colunas d e e.
    if all(p.none(c, f) for c in COLORS for f in (FILE_D, FILE_E)):
        m = _Mirror(chess.WHITE)
        plan = "Jogo de peças: desenvolvimento e atividade, torres nas colunas d/e abertas; o par de bispos ganha valor"
        found.append(
            Structure(
                "open_center",
                None,
                "Centro aberto (sem peões nas colunas d e e)",
                "nenhum peão, de nenhum lado, nas colunas d e e",
                tuple(SidePlan(c, plan, "centro", "torres em d/e", (m.pat(R_, files="de"),)) for c in COLORS),
            )
        )
    # Simétrica: peões das Pretas = espelho exato dos das Brancas (4+ peões de cada lado).
    if p.total[chess.WHITE] >= 4 and chess.flip_vertical(white) == black:
        plan = "Ocupar primeiro as colunas abertas e criar uma assimetria favorável (ruptura ou troca)"
        found.append(
            Structure(
                "symmetric",
                None,
                "peões simétricos",
                "peões das Pretas são o espelho exato dos peões das Brancas (4 ou mais de cada lado)",
                tuple(SidePlan(c, plan, None, "") for c in COLORS),
            )
        )
    return tuple(found)


def _iqp(c: chess.Color, r: int, p: _Pawns | None = None) -> Structure:
    o = not c
    m = _Mirror(c, p)
    push, nl, nr = f"d{r + 2}", f"c{r + 2}", f"e{r + 2}"
    brk = m.push(c, push)
    text = (
        f"Jogo ativo de peças e ataque na ala do rei ({m.mvs(c, 'N' + nr)}, bateria {m.mvs(c, 'Qd3', 'Bc2')})"
    )
    if brk:
        text += f"; ruptura {brk} para abrir o jogo"
    owner = SidePlan(
        c,
        text + "; evitar trocas",
        "rei",
        _join((brk, m.mv("N" + nr, c))),
        (m.pat(P_, push), m.pat(N_, nl, nr), m.pat(Q_, "d3"), m.pat(B_, "c2", "b1")),
    )
    other = SidePlan(
        o,
        f"Bloquear {m.n(push)} com um cavalo ({m.mv('N' + push, o)}), trocar peças e atacar o peão isolado no final",
        "centro",
        m.mv("N" + push, o),
        (m.pat(N_, push), m.pat(R_, files="d")),
    )
    return Structure(
        "iqp",
        c,
        f"Peão isolado da dama (IQP) {_de(c)}",
        f"peão d isolado em {m.n(f'd{r + 1}')} (sem peões próprios nas colunas c e e) e sem peão adversário na coluna d",
        (owner, other),
    )


def _hanging(c: chess.Color, r: int, p: _Pawns | None = None) -> Structure:
    o = not c
    m = _Mirror(c, p)
    cs, ds = f"c{r + 1}", f"d{r + 1}"
    cp, dp = f"c{r + 2}", f"d{r + 2}"
    bb, eb = f"b{r + 2}", f"e{r + 2}"
    advances = _join((m.push(c, cp), m.push(c, dp)), " ou ")
    text = f"Manter {m.n(cs)}/{m.n(ds)} lado a lado com peças ativas"
    if advances:
        text += f" e avançar um deles ({advances}) no momento certo para abrir linhas"
    owner = SidePlan(c, text, "centro", advances.replace(" ou ", "/"), (m.pat(P_, cp, dp),))
    levers = _join((m.push(o, bb), m.push(o, eb)), "/")
    other = SidePlan(
        o,
        "Pressionar os peões com torres nas colunas c e d"
        + (f" e com {levers}" if levers else "")
        + ", forçando um avanço que deixe casas fracas",
        "centro",
        _join(("torres em c/d", levers)),
        (m.pat(R_, files="cd"), m.pat(P_, bb, eb)),
    )
    return Structure(
        "hanging",
        c,
        f"Peões pendentes {_de(c)} ({m.n(cs)}/{m.n(ds)})",
        "peões c e d lado a lado na 4ª/5ª fileira, sem peões próprios nas colunas b e e e sem peões "
        "adversários nas colunas c e d",
        (owner, other),
    )


def _carlsbad(c: chess.Color, p: _Pawns | None = None) -> Structure:
    o = not c
    m = _Mirror(c, p)
    minority = m.chain(c, "b4", "b5")
    b5_now = p is not None and p.on(c, FILE_B, 4)  # b5 já jogado e ainda de pé: falta o bxc6
    center = _join((m.push(c, "f3"), m.push(c, "e4")), " e ")
    if minority or b5_now:
        text = (
            f"Ataque de minoria: {_join((minority, m.mv('bxc6', c)), ' e ')} para deixar um peão fraco em "
            f"{m.n('c6')}"
        )
        if center:
            text += f" (alternativa: {center} no centro)"
    elif center:
        text = f"Jogo central com {center}, com a coluna c semiaberta como apoio"
    else:
        text = "Pressão pela coluna c semiaberta contra o peão c"
    owner = SidePlan(
        c,
        text,
        "dama",
        minority or (m.mv("bxc6", c) if b5_now else center),
        (m.pat(P_, "b4", "b5"), m.pat(P_, "c6", from_files="b"), m.pat(P_, "e4", from_files="e")),
    )
    kingside = _join((m.mv("Ne4", o), m.push(o, "f5")))
    brakes = _join((m.push(o, "a5"), m.push(o, "b5")), "/")
    other = SidePlan(
        o,
        f"Jogo na ala do rei ({kingside}, peças contra o roque)"
        + (f" e {brakes} para frear a minoria" if brakes else ""),
        "rei",
        kingside,
        (m.pat(N_, "e4"), m.pat(P_, "f5", "g5"), m.pat(P_, "a5", "b5")),
    )
    name = "Carlsbad" if c == chess.WHITE else "Carlsbad invertida"
    return Structure(
        "carlsbad",
        c,
        f"{name} (ataque de minoria {_de(c)})",
        f"{m.n('d4')} + peão e em {m.n('e3')}/{m.n('e2')} sem peão c × {m.n('d5')} + peão c em "
        f"{m.n('c6')}/{m.n('c7')} sem peão e",
        (owner, other),
    )


def _maroczy(c: chess.Color, p: _Pawns | None = None) -> Structure:
    o = not c
    m = _Mirror(c, p)
    breaks = [x for x in (m.push(o, "b5"), m.push(o, "d5")) if x]
    stop = ""
    if len(breaks) == 2:
        stop = f" e impedir as rupturas {breaks[0]} e {breaks[1]}"
    elif breaks:
        stop = f" e impedir a ruptura {breaks[0]}"
    owner = SidePlan(
        c,
        f"Controlar {m.n('d5')} com a vantagem de espaço "
        f"({_join((m.mvs(c, 'Be3', 'Qd2', 'Rc1'), m.push(c, 'f3')))}){stop}",
        "centro",
        m.mvs(c, "Be3", "Qd2", "Rc1"),
        (
            m.pat(N_, "d5"),
            m.pat(B_, "e3"),
            m.pat(Q_, "d2"),
            m.pat(R_, "c1", "d1"),
            m.pat(P_, "f3", from_files="f"),
        ),
    )
    f5 = m.push(o, "f5")
    if breaks:
        head = f"Rupturas {' ou '.join(breaks)}" if len(breaks) == 2 else f"Ruptura {breaks[0]}"
        head += (f" (às vezes {f5})" if f5 else "") + " e trocas"
    elif f5:
        head = f"Ruptura {f5} e trocas"
    else:
        head = "Trocas"
    other = SidePlan(
        o,
        f"{head} para aliviar a falta de espaço; jogo nas casas {m.shade('escuras')} ({m.mvs(o, 'Bg7', 'Nc5')})",
        "dama",
        _join(breaks) or m.mvs(o, "Bg7", "Nc5"),
        (m.pat(P_, "b5", "d5", "f5"), m.pat(N_, "c5")),
    )
    return Structure(
        "maroczy",
        c,
        f"Amarra de Maroczy {_de(c)}",
        f"peões em {m.n('c4')} e {m.n('e4')} sem peão d × sem peão c, com peão d em {m.n('d6')}/{m.n('d7')}",
        (owner, other),
    )


def _open_sicilian(c: chess.Color, p: _Pawns | None = None) -> Structure:
    o = not c
    m = _Mirror(c, p)
    storm = _join((m.chain(c, "f4", "f5"), m.chain(c, "g4", "g5")))
    owner = SidePlan(
        c,
        "Espaço e desenvolvimento; "
        + (
            f"ataque na ala do rei ({storm}) e pressão em {m.n('d5')}"
            if storm
            else f"pressão em {m.n('d5')} e peças contra o roque"
        ),
        "rei",
        storm.replace(", ", "/") or m.n("d5"),
        (m.pat(P_, "f4", "f5", "g4", "g5", "h4", "h5"), m.pat(N_, "d5", "f5")),
    )
    b_chain = m.chain(o, "b5", "b4")
    queens = f"{m.mv('Qa5', o)}/{m.mv('Qc7', o)}"
    d5 = m.push(o, "d5")
    other = SidePlan(
        o,
        f"Contra-jogo na ala da dama pela coluna c semiaberta ({_join((m.mv('Rc8', o), b_chain, queens))})"
        + (f" e a ruptura central {d5}" if d5 else ""),
        "dama",
        _join((b_chain, m.mv("Rc8", o))),
        (m.pat(P_, "b5", "b4", "d5"), m.pat(R_, files="c"), m.pat(Q_, "c7", "a5")),
    )
    name = "Siciliana aberta" if c == chess.WHITE else "Siciliana aberta (invertida)"
    return Structure(
        "open_sicilian",
        c,
        name,
        f"um lado sem peão d, com {m.n('e4')} e o peão c em {m.n('c2')}/{m.n('c3')} × o outro sem peão c, "
        f"com o peão d em {m.n('d7')}/{m.n('d6')} e um peão e",
        (owner, other),
    )


def _french_chain(c: chess.Color, p: _Pawns | None = None) -> Structure:
    o = not c
    m = _Mirror(c, p)
    attack = _join((m.chain(c, "f4", "f5"), m.mv("Bd3", c), f"{m.mv('Qg4', c)}/{m.mv('Qh5', c)}"))
    owner = SidePlan(
        c,
        f"Ataque na ala do rei ({attack}) mantendo a base {m.n('d4')} da cadeia",
        "rei",
        m.chain(c, "f4", "f5") or m.mv("Bd3", c),
        (m.pat(P_, "f4", "f5", "g4", "h4"), m.pat(Q_, "g4", "h5"), m.pat(B_, "d3")),
    )
    base, tip = m.push(o, "c5"), m.push(o, "f6")
    hits = _join((f"{base} na base" if base else "", f"{tip} na ponta" if tip else ""), " e ")
    pressure = f"pressão em {m.n('d4')} ({m.mvs(o, 'Qb6', 'Nc6', 'Nf5')})"
    other = SidePlan(
        o,
        f"Atacar a cadeia: {hits}; {pressure}" if hits else pressure[0].upper() + pressure[1:],
        "dama",
        _join((base, tip)) or m.mvs(o, "Qb6", "Nc6"),
        (
            m.pat(P_, "c5", "f6"),
            m.pat(P_, "d4", from_files="c"),
            m.pat(P_, "e5", from_files="f"),
            m.pat(Q_, "b6"),
            m.pat(N_, "c6", "f5"),
        ),
    )
    name = "Cadeia da Francesa avançada" if c == chess.WHITE else "Cadeia avançada tipo Francesa (invertida)"
    return Structure(
        "french_chain",
        c,
        name,
        f"peões em {m.n('e5')} e {m.n('d4')} × {m.n('e6')} e {m.n('d5')}",
        (owner, other),
    )


def _kid_center(c: chess.Color, p: _Pawns | None = None) -> Structure:
    o = not c
    m = _Mirror(c, p)
    c5 = m.chain(c, "c4", "c5")
    extras = _join((m.push(c, "b4"), m.mv("Nc4", c), m.push(c, "a4")))
    if c5:
        text = f"Jogar na ala da dama com {c5} ({extras}) para abrir a coluna c"
    else:  # c5 bloqueado (ex.: Benoni Tcheca, peão adversário em c5): abrir linhas com b4/a4
        text = f"Jogar na ala da dama ({extras}) para abrir linhas"
    owner = SidePlan(
        c,
        text,
        "dama",
        _join((c5, m.push(c, "b4"))) or m.mv("Nc4", c),
        (m.pat(P_, "c5", "b4", "b5", "a4", "a5"), m.pat(N_, "c4"), m.pat(P_, "d6", from_files="c")),
    )
    f5, f4, g = m.push(o, "f5"), m.push(o, "f4"), m.chain(o, "g5", "g4")
    if f5:
        text_o = (
            f"Jogar na ala do rei com {f5} (preparado por {m.mv('Ne8', o)}/{m.mv('Nd7', o)}/{m.mv('Nh5', o)})"
        )
        later = _join((f4, g), " e ")
        if later:
            text_o += f", depois {later}"
    elif f4 or g:
        text_o = f"Jogar na ala do rei com {_join((f4, g), ' e ')} e peças contra o roque"
    else:
        text_o = "Jogar na ala do rei com peças contra o roque"
    other = SidePlan(
        o,
        text_o,
        "rei",
        f5 or f4 or g or m.mv("Nh5", o),
        (m.pat(P_, "f5", "f4", "g5", "g4"), m.pat(N_, "e8", "h5"), m.pat(P_, "e4", from_files="f")),
    )
    name = "Centro fechado tipo Índia do Rei" + ("" if c == chess.WHITE else " (invertido)")
    return Structure(
        "kid_center",
        c,
        name,
        f"peões em {m.n('d5')} e {m.n('e4')} × {m.n('d6')} e {m.n('e5')}",
        (owner, other),
    )


def _stonewall(c: chess.Color, p: _Pawns | None = None) -> Structure:
    o = not c
    m = _Mirror(c, p)
    attack = _join((f"{m.mv('Rf3', c)}–{m.n('h3')}", m.push(c, "g4"), f"{m.mv('Qf3', c)}/{m.mv('Qh5', c)}"))
    owner = SidePlan(
        c,
        f"Cavalo em {m.n('e5')} apoiado por {m.n('d4')}/{m.n('f4')} e ataque na ala do rei ({attack})",
        "rei",
        m.mvs(c, "Ne5", "Rf3"),
        (m.pat(N_, "e5"), m.pat(R_, "f3", "h3"), m.pat(P_, "g4", "g5"), m.pat(Q_, "f3", "h5")),
    )
    c5 = m.push(o, "c5")
    other = SidePlan(
        o,
        f"Ocupar a casa forte {m.n('e4')} com um cavalo ({m.mv('Ne4', o)}), trocar os bispos das casas "
        f"{m.shade('claras')} ({m.mv('Ba6', o)})" + (f" e romper com {c5}" if c5 else ""),
        None,
        _join((m.mv("Ne4", o), c5)),
        (m.pat(N_, "e4"), m.pat(B_, "a6"), m.pat(P_, "c5", "b5")),
    )
    return Structure(
        "stonewall",
        c,
        f"Stonewall {_de(c)}",
        f"peões em {m.n('d4')}, {m.n('e3')} e {m.n('f4')}",
        (owner, other),
    )


# =============================================================== material e fase
def _nonpawn(board: chess.Board, color: chess.Color) -> int:
    return sum(PIECE_VALUE[pt] * len(board.pieces(pt, color)) for pt in (N_, B_, R_, Q_))


def game_phase(board: chess.Board) -> str:
    """ "final" se nenhum lado tem mais que 13 pontos em peças (sem peões); "abertura" até o lance 12
    com ≥ 28 pontos em peças de cada lado; senão "meio-jogo"."""
    w, b = _nonpawn(board, chess.WHITE), _nonpawn(board, chess.BLACK)
    if max(w, b) <= 13:
        return "final"
    if board.fullmove_number <= 12 and min(w, b) >= 28:
        return "abertura"
    return "meio-jogo"


def _pieces_text(counts: Counter[chess.PieceType]) -> str:
    parts: list[str] = []
    for pt in (Q_, R_, B_, N_):
        n = counts[pt]
        if n == 1:
            parts.append(PIECE_NAME[pt])
        elif n == 2:
            parts.append(("duas " if pt in _FEMININE else "dois ") + PIECE_PLURAL[pt])
        elif n > 2:
            parts.append(f"{n} {PIECE_PLURAL[pt]}")
    if not parts:
        return "peões"
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " e " + parts[-1]


def endgame_kind(board: chess.Board) -> str:
    """Nome do final pelas peças (sem peões) de cada lado: "final de torres", "bispos de cores opostas"…"""
    cnt = {c: Counter({pt: len(board.pieces(pt, c)) for pt in (N_, B_, R_, Q_)}) for c in COLORS}
    for c in COLORS:
        cnt[c] = +cnt[c]  # remove zeros
    w, b = cnt[chess.WHITE], cnt[chess.BLACK]
    types = set(w) | set(b)
    if not types:
        return "final de peões"
    if w and b:
        if types == {R_}:
            return "final de torres"
        if types == {Q_}:
            return "final de damas"
        if types == {N_}:
            return "final de cavalos"
        if types == {B_} and w[B_] == b[B_] == 1:
            wb = next(iter(board.pieces(B_, chess.WHITE)))
            bb = next(iter(board.pieces(B_, chess.BLACK)))
            light = bool(chess.BB_LIGHT_SQUARES & chess.BB_SQUARES[wb])
            same = light == bool(chess.BB_LIGHT_SQUARES & chess.BB_SQUARES[bb])
            return "final de bispos da mesma cor" if same else "final de bispos de cores opostas"
        if types == {N_, B_} and sum(w.values()) == sum(b.values()) == 1:
            return "final de bispo contra cavalo"
        if types <= {N_, B_}:
            return "final de peças menores"
    return f"final de {_pieces_text(w)} contra {_pieces_text(b)}"


def material_text(board: chess.Board, my_color: chess.Color | None = None) -> str:
    """Balanço material em palavras ("peão a mais para as Brancas", "qualidade a mais para você")."""
    v = _Voice(my_color)
    d = {
        pt: len(board.pieces(pt, chess.WHITE)) - len(board.pieces(pt, chess.BLACK))
        for pt in (P_, N_, B_, R_, Q_)
    }
    if not any(d.values()):
        return "material igual"
    minors = d[N_] + d[B_]

    def pawn_suffix(who: chess.Color) -> str:
        k = d[P_] if who == chess.WHITE else -d[P_]
        if k > 0:
            return f" e {_pawns_word(k)} a mais"
        if k < 0:
            return f", com {_pawns_word(-k)} a menos"
        return ""

    if d[Q_] == 0 and d[R_] == 0 and minors == 0:
        if d[P_] == 0:
            return "material equivalente (bispo contra cavalo)"
        who = chess.WHITE if d[P_] > 0 else chess.BLACK
        return f"{_pawns_word(abs(d[P_]))} a mais {v.para(who)}"
    if d[Q_] == 0 and abs(d[R_]) == 1 and minors == -d[R_]:
        who = chess.WHITE if d[R_] > 0 else chess.BLACK
        return f"qualidade a mais {v.para(who)}{pawn_suffix(who)}"
    if d[Q_] == 0 and d[R_] == 0 and abs(minors) == 1:
        who = chess.WHITE if minors > 0 else chess.BLACK
        return f"peça a mais {v.para(who)}{pawn_suffix(who)}"
    total = sum(PIECE_VALUE[pt] * n for pt, n in d.items())
    if total == 0:
        return "material desequilibrado, mas equivalente em pontos"
    who = chess.WHITE if total > 0 else chess.BLACK
    return f"vantagem material {v.para(who)} ({abs(total)} pontos)"


# ================================================================== tendência
def _trend(history: dict[int, EngineAnalysis], n: int, perspective: chess.Color, v: _Voice) -> Trend | None:
    """Variação da avaliação nos últimos ``TREND_PLIES`` meios-lances (perspectiva da leitura).

    Precisa de 2+ avaliações cobrindo 2+ meios-lances. Variação < 0,4 = estável; |aval.| < 0,5 =
    equilíbrio. Quem está à frente no fim "cresce/diminui" se já estava à frente no início, "vira"
    se estava ≥ 0,5 atrás, senão "a vantagem passa". Mates saturam em ±15 para medir a variação.
    """
    pts: list[tuple[int, int]] = []
    for ply in sorted(history):
        if ply < n - TREND_PLIES or ply > n:
            continue
        cp = line_cp_white(history[ply])
        if cp is not None:
            pts.append((ply, pov(cp, perspective)))
    if len(pts) < 2 or pts[-1][0] - pts[0][0] < 2:
        return None
    s_raw, e_raw = pts[0][1], pts[-1][1]
    s = max(-CLAMP_CP, min(CLAMP_CP, s_raw))
    e = max(-CLAMP_CP, min(CLAMP_CP, e_raw))
    d = e - s
    other = not perspective
    leader = perspective if e >= EVEN_CP else (other if e <= -EVEN_CP else None)
    arrow = f"{fmt_cp(s_raw)} → {fmt_cp(e_raw)}"
    if abs(d) < TREND_MIN_CP:
        text = (
            f"Avaliação estável e equilibrada: {arrow}"
            if leader is None
            else f"{v.adv(leader)} se mantém estável: {arrow}"
        )
    elif leader is None:
        if abs(s) >= EVEN_CP:
            text = f"A partida caminha para o equilíbrio: {arrow}"
        else:
            text = f"Equilíbrio, com leve tendência {v.a_favor(perspective if d > 0 else other)}: {arrow}"
    else:
        sl = s if leader == perspective else -s
        el = e if leader == perspective else -e
        if sl > 0:
            text = f"{v.adv(leader)} {'cresce' if el > sl else 'diminui'}: {arrow}"
        elif sl <= -EVEN_CP:
            text = f"A partida virou {v.a_favor(leader)}: {arrow}"
        else:
            text = f"A vantagem passa {v.para(leader)}: {arrow}"
    return Trend(perspective, tuple(pts), s_raw, e_raw, leader, text)


# ================================================================== projeção
def _pawn_break(b: chess.Board, mv: chess.Move, rec: PlayedMove, prev: PlayedMove | None) -> bool:
    """Ruptura: lance de peão que captura um peão (exceto recaptura na casa do lance anterior — no
    1º lance projetado, o anterior é o último lance jogado) ou que entra em contato com peão adversário."""
    if rec.piece != chess.PAWN:
        return False
    if rec.captured is not None:
        recapture = prev is not None and prev.captured is not None and prev.to_square == mv.to_square
        return rec.captured == chess.PAWN and not recapture
    enemy = b.pieces_mask(chess.PAWN, not rec.color)
    return bool(chess.BB_PAWN_ATTACKS[rec.color][mv.to_square] & enemy)


def _trade_texts(captures: dict[chess.Color, list[chess.PieceType]], v: _Voice) -> list[str]:
    """Pareia o que cada lado captura (mesmo tipo primeiro, depois mesmo valor). Trocas desiguais são
    escritas do ponto de vista de quem lê (você; sem cor, as Brancas): "você troca bispo por cavalo"
    = você entrega o bispo e leva o cavalo."""
    side = v.my if v.my is not None else chess.WHITE
    who = "você troca" if v.my is not None else "Brancas trocam"
    remaining = list(captures[not side])  # o que o adversário leva = o que você entrega
    out: list[str] = []
    for pt in sorted(captures[side], key=lambda x: -PIECE_VALUE[x]):
        match = (
            pt if pt in remaining else next((x for x in remaining if PIECE_VALUE[x] == PIECE_VALUE[pt]), None)
        )
        if match is None:
            continue
        remaining.remove(match)
        out.append(PIECE_PLURAL[pt] if match == pt else f"{who} {PIECE_NAME[match]} por {PIECE_NAME[pt]}")
    return out


def _project(
    board: chess.Board,
    analysis: EngineAnalysis,
    perspective: chess.Color,
    v: _Voice,
    start_ply: int,
    current: tuple[Structure, ...],
    last: PlayedMove | None = None,
) -> Projection | None:
    """Projeta a linha principal (até ``PROJECTION_PLIES`` meios-lances, só lances legais).

    ``last`` = último lance jogado (para não contar a recaptura do 1º lance como ruptura)."""
    if not analysis.lines or not analysis.lines[0].moves_uci:
        return None
    line = analysis.lines[0]
    b = board.copy(stack=False)
    moves: list[PlayedMove] = []
    where: dict[int, int] = {}  # casa atual → id da peça
    paths: dict[int, list[int]] = {}
    owner: dict[int, tuple[chess.Color, chess.PieceType]] = {}
    captures: dict[chess.Color, list[chess.PieceType]] = {chess.WHITE: [], chess.BLACK: []}
    breaks: list[PlayedMove] = []
    for uci in line.moves_uci[:PROJECTION_PLIES]:
        try:
            mv = chess.Move.from_uci(uci)
        except ValueError:
            break
        if not b.is_legal(mv):
            break
        rec = _record(b, mv, start_ply + len(moves) + 1, True)
        moves.append(rec)
        if rec.captured is not None:
            captures[rec.color].append(rec.captured)
            where.pop(mv.to_square if not b.is_en_passant(mv) else mv.to_square ^ 8, None)
        if rec.castle is None:
            pid = where.pop(mv.from_square, None)
            if pid is None:
                pid = len(paths)
                paths[pid] = [mv.from_square]
                owner[pid] = (rec.color, rec.piece)
            paths[pid].append(mv.to_square)
            where[mv.to_square] = pid
        if _pawn_break(b, mv, rec, moves[-2] if len(moves) >= 2 else last):
            breaks.append(rec)
        b.push(mv)
    if not moves:
        return None
    maneuvers = tuple(
        Maneuver(owner[pid][0], owner[pid][1], tuple(path))
        for pid, path in paths.items()
        if len(path) >= 3 and owner[pid][1] != chess.PAWN
    )
    if line.mate is not None:
        eval_cp: int | None = pov((MATE_CP - 10 * abs(line.mate)) * (1 if line.mate > 0 else -1), perspective)
    else:
        eval_cp = pov(line.score_cp, perspective) if line.score_cp is not None else None
    phase = game_phase(b)
    kind = endgame_kind(b) if phase == "final" else None
    material = material_text(b, v.my)
    after = detect_structures(b)
    ev = f" ({fmt_cp(eval_cp)})" if eval_cp is not None else ""
    if b.is_checkmate():
        text = f"A linha do motor termina em xeque-mate {v.para(not b.turn)}"
    elif line.mate is not None:
        who = chess.WHITE if line.mate > 0 else chess.BLACK
        text = f"A linha do motor indica mate {v.para(who)} em {abs(line.mate)}"
    elif kind is not None:
        text = f"A linha do motor{ev} leva a um {kind} com {material}"
    else:
        text = f"A linha do motor{ev} segue {PHASE_PHRASE[phase]} com {material}"
    changed = {s.id for s in after} != {s.id for s in current}
    return Projection(
        moves=tuple(moves),
        eval_cp=eval_cp,
        mate=line.mate,
        maneuvers=maneuvers,
        captures={c: tuple(x) for c, x in captures.items()},
        trades=tuple(_trade_texts(captures, v)),
        castles=tuple(m for m in moves if m.castle),
        breaks=tuple(breaks),
        end_fen=b.fen(),
        end_phase=phase,
        end_kind=kind,
        end_material=material,
        structures_after=after if changed else (),
        text=text,
    )


# ======================================================================= foco
def _dominant(moves: Sequence[PlayedMove]) -> tuple[dict[str, int], str | None]:
    """Ala predominante: 4+ lances (sem rei/roque), a ala com mais lances tem 3+ e ≥ metade, sem empate."""
    wings = Counter(m.wing for m in moves if m.piece != chess.KING and not m.castle)
    total = sum(wings.values())
    counts = {w: wings.get(w, 0) for w in ("dama", "centro", "rei")}
    if total < 4:
        return counts, None
    ranked = wings.most_common()
    best, k = ranked[0]
    if k < 3 or 2 * k < total or (len(ranked) > 1 and ranked[1][1] == k):
        return counts, None
    return counts, best


def _king_wing(board: chess.Board, color: chess.Color) -> str | None:
    """Ala do rei abrigado: colunas a–c ou f–h e ainda na 1ª/2ª fileira."""
    k = board.king(color)
    if k is None or _rel_rank(k, color) > 1:
        return None
    f = chess.square_file(k)
    return "dama" if f <= FILE_C else ("rei" if f >= FILE_F else None)


def _side_focus(
    board: chess.Board,
    color: chess.Color,
    played: list[PlayedMove],
    projected: list[PlayedMove],
    phase: str = "meio-jogo",
) -> SideFocus:
    """Ala dos lances recentes (e da linha projetada), aproximação ao rei e avalanche de peões.

    * ala de cada lance: ``PlayedMove.wing`` (bispo/torre/dama que mira a zona do rei adversário
      conta na ala desse rei; os demais, pela coluna de destino);
    * aproximação: lance de peça (não rei) que termina a ≤ 3 casas do rei adversário e mais perto
      dele do que estava; 3+ lances assim nos últimos ``RECENT_MOVES`` = "aproxima peças do rei";
    * avalanche (fora do final): o rei adversário está abrigado numa ala (``_king_wing``), 2+ lances
      de peão recentes nas colunas dessa ala e 2+ peões próprios ali já na 4ª fileira (relativa) ou além.
    """
    recent = played[-RECENT_MOVES:]
    wings, dominant = _dominant(recent)
    pwings, pdominant = _dominant(projected)
    approach: list[str] = []
    for m in recent:
        if m.piece == chess.KING or m.castle or m.enemy_king is None:
            continue
        before = chess.square_distance(m.from_square, m.enemy_king)
        after = chess.square_distance(m.to_square, m.enemy_king)
        if after < before and after <= 3:
            approach.append(m.label)
    storm: tuple[str, ...] = ()
    target = board.king(not color)
    wing = _king_wing(board, not color) if phase != "final" else None  # no final o rei é peça ativa
    if wing is not None and target is not None:
        files = {FILE_A, FILE_B, FILE_C} if wing == "dama" else {FILE_F, FILE_G, FILE_H}
        pushes = [
            m.label for m in recent if m.piece == chess.PAWN and chess.square_file(m.to_square) in files
        ]
        advanced = [
            sq
            for sq in board.pieces(chess.PAWN, color)
            if chess.square_file(sq) in files and _rel_rank(sq, color) >= 3
        ]
        if len(pushes) >= 2 and len(advanced) >= 2:
            storm = tuple(pushes)
    return SideFocus(
        color,
        tuple(m.label for m in recent),
        wings,
        dominant,
        pwings,
        pdominant,
        tuple(approach) if len(approach) >= 3 else (),
        storm,
        target if storm else None,
    )


def _files(board: chess.Board) -> tuple[FileInfo, ...]:
    """Colunas abertas (sem peões) e semiabertas (sem peões de um lado), com as torres/damas nelas."""
    out: list[FileInfo] = []
    for f in range(8):
        mask = chess.BB_FILES[f]
        has = {c: bool(board.pieces_mask(chess.PAWN, c) & mask) for c in COLORS}
        if has[chess.WHITE] and has[chess.BLACK]:
            continue
        occ: dict[chess.Color, tuple[str, ...]] = {}
        for c in COLORS:
            heavy = (board.pieces_mask(R_, c) | board.pieces_mask(Q_, c)) & mask
            occ[c] = tuple(
                ("R" if board.piece_type_at(sq) == R_ else "Q") + chess.square_name(sq)
                for sq in chess.scan_forward(heavy)
            )
        if not has[chess.WHITE] and not has[chess.BLACK]:
            out.append(FileInfo(f, "aberta", None, occ))
        else:
            out.append(FileInfo(f, "semiaberta", chess.WHITE if not has[chess.WHITE] else chess.BLACK, occ))
    return tuple(out)


def _outposts(board: chess.Board, color: chess.Color) -> tuple[Outpost, ...]:
    """Casas fortes de ``color``: colunas b–g, 5ª/6ª fileira relativas (metade adversária), sem peão,
    protegidas por peão próprio e que nenhum peão adversário pode mais atacar (não há peão inimigo
    nas colunas vizinhas mais avançado — do ponto de vista dele — que a casa)."""
    own = board.pieces_mask(chess.PAWN, color)
    enemy = board.pieces_mask(chess.PAWN, not color)
    found: list[Outpost] = []
    for sq in chess.SQUARES:
        f = chess.square_file(sq)
        if f in (FILE_A, FILE_H) or _rel_rank(sq, color) not in (4, 5):
            continue
        if board.piece_type_at(sq) == chess.PAWN:
            continue
        if not chess.BB_PAWN_ATTACKS[not color][sq] & own:
            continue  # nenhum peão próprio defende
        if enemy & _adjacent_files(f) & _front_mask(sq, color):
            continue  # um peão adversário ainda pode chegar para atacá-la
        piece = board.piece_at(sq)
        occupant = (
            piece.piece_type
            if piece is not None and piece.color == color and piece.piece_type in (N_, B_)
            else None
        )
        found.append(Outpost(color, sq, occupant))
    found.sort(
        key=lambda o: (o.occupant != chess.KNIGHT, o.occupant is None, abs(chess.square_file(o.square) - 3.5))
    )
    return tuple(found)


def _king_safety(board: chess.Board, color: chess.Color, phase: str) -> KingSafety | None:
    """Escudo de peões (até 3: colunas do rei ± 1, uma ou duas fileiras à frente), peças adversárias
    que atacam a zona do rei (casa do rei + vizinhas) e colunas sem peão próprio perto do rei.

    "exposto": escudo ≤ 1 com 2+ atacantes, ou 3+ atacantes, ou escudo 0 com 2+ colunas abertas e dama
    adversária em jogo. "atenção": escudo ≤ 1 ou 2+ atacantes ou rei no centro (d/e) com coluna aberta
    perto, a partir do lance 12 e com damas. Não é avaliado no final (o rei vira peça ativa).
    """
    k = board.king(color)
    if k is None or phase == "final":
        return None
    kf, kr = chess.square_file(k), _rel_rank(k, color)
    own = board.pieces_mask(chess.PAWN, color)
    shield = 0
    open_files = 0
    for f in range(max(0, kf - 1), min(7, kf + 1) + 1):
        file_pawns = own & chess.BB_FILES[f]
        if not file_pawns:
            open_files += 1
        if any(_rel_rank(sq, color) in (kr + 1, kr + 2) for sq in chess.scan_forward(file_pawns)):
            shield += 1
    zone = chess.BB_KING_ATTACKS[k] | chess.BB_SQUARES[k]
    attackers = 0
    for pt in (N_, B_, R_, Q_):
        for sq in board.pieces(pt, not color):
            if board.attacks_mask(sq) & zone:
                attackers += 1
    enemy_queen = bool(board.pieces_mask(Q_, not color))
    in_center = (
        kf in (FILE_D, FILE_E)
        and open_files >= 1
        and board.fullmove_number >= 12
        and enemy_queen
        and phase != "abertura"
    )
    if (
        (shield <= 1 and attackers >= 2)
        or attackers >= 3
        or (shield == 0 and open_files >= 2 and enemy_queen)
    ):
        level = "exposto"
    elif shield <= 1 or attackers >= 2 or in_center:
        level = "atenção"
    else:
        level = "seguro"
    if phase == "abertura" and attackers < 3:
        level = "seguro"  # na abertura o escudo ainda está se formando
    return KingSafety(color, k, shield, attackers, open_files, in_center, level)


# ==================================================================== padrões
def _move_stats(color: chess.Color, played: list[PlayedMove], confirmed_sacs: set[int]) -> MoveStats:
    mine = [m for m in played if m.color == color]
    by_piece = Counter(m.piece for m in mine if not m.castle)
    tags: Counter[Tag] = Counter()
    for m in mine:
        for t in m.tags:
            if t == Tag.SACRIFICE and m.ply not in confirmed_sacs:
                continue  # sem avaliação que confirme, não chamamos de sacrifício
            tags[t] += 1
    castle = next((m for m in mine if m.castle), None)
    return MoveStats(
        color,
        len(mine),
        {pt: by_piece[pt] for pt in (P_, N_, B_, R_, Q_, chess.KING) if by_piece[pt]},
        sum(1 for m in mine if m.castle),
        sum(1 for m in mine if m.captured is not None),
        sum(1 for m in mine if m.check),
        castle.castle if castle is not None else None,
        castle.number if castle is not None else None,
        dict(tags),
    )


def _confirmed_sacrifices(played: list[PlayedMove], history: dict[int, EngineAnalysis]) -> set[int]:
    """Lances marcados como SACRIFICE cuja avaliação (antes → depois, perspectiva de quem jogou)
    caiu no máximo 1 peão: entrega deliberada, não erro."""
    out: set[int] = set()
    for m in played:
        if Tag.SACRIFICE not in m.tags:
            continue
        before, after = history.get(m.ply - 1), history.get(m.ply)
        if before is None or after is None:
            continue
        b, a = line_cp_white(before), line_cp_white(after)
        if b is not None and a is not None and pov(b, m.color) - pov(a, m.color) <= 100:
            out.add(m.ply)
    return out


def _motifs(
    board: chess.Board,
    played: list[PlayedMove],
    focus: dict[chess.Color, SideFocus],
    history: dict[int, EngineAnalysis],
    v: _Voice,
) -> list[Motif]:
    """Motivos reconhecidos (regras):

    * fianchetto: bispo em g2/b2 (g7/b7) com peão próprio em g3/b3 (g6/b6);
    * avalanche: ver ``_side_focus``;
    * ataque de minoria: menos peões nas colunas a–c que o adversário, o peão b já na 4ª fileira
      relativa ou além (ou capturou para a coluna c), um lance desse peão entre os últimos 10 e o rei
      adversário NÃO abrigado na ala da dama (nesse caso é avalanche);
    * qualidade: ver ``_exchange_motifs``;
    * ida e volta: peça (não peão) vai de X a Y e depois volta de Y a X, entre os últimos 12 lances da
      cor, sem captura na ida nem na volta (capturar não é perder tempo).
    """
    out: list[Motif] = []
    for c in COLORS:
        m = _Mirror(c)
        for bsq, psq, side in (("g2", "g3", "do rei"), ("b2", "b3", "da dama")):
            bishop, pawn = board.piece_at(m.sq(bsq)), board.piece_at(m.sq(psq))
            if bishop == chess.Piece(B_, c) and pawn == chess.Piece(P_, c):
                out.append(
                    Motif("fianchetto", c, f"Fianchetto do bispo {side} {v.de(c)} ({m.mv('B' + bsq, c)})")
                )
        if focus[c].storm:
            out.append(
                Motif(
                    "avalanche",
                    c,
                    f"Avalanche de peões {v.de(c)} ({', '.join(focus[c].storm)})",
                    focus[c].storm,
                )
            )
        mine = [x for x in played if x.color == c]
        own = board.pieces_mask(P_, c)
        enemy = board.pieces_mask(P_, not c)
        qs = chess.BB_FILE_A | chess.BB_FILE_B | chess.BB_FILE_C
        b_moves = [
            x.label
            for x in mine[-PLAN_WINDOW:]
            if x.piece == P_ and chess.square_file(x.from_square) == FILE_B
        ]
        b_advanced = any(_rel_rank(sq, c) >= 3 for sq in chess.scan_forward(own & chess.BB_FILE_B))
        b_took_c = any(
            x.piece == P_
            and chess.square_file(x.from_square) == FILE_B
            and chess.square_file(x.to_square) == FILE_C
            for x in mine[-PLAN_WINDOW:]
        )
        if (
            b_moves
            and (b_advanced or b_took_c)
            and chess.popcount(own & qs) < chess.popcount(enemy & qs)
            and _king_wing(board, not c) != "dama"  # contra o rei abrigado ali é avalanche, não minoria
        ):
            out.append(
                Motif(
                    "minority",
                    c,
                    f"Ataque de minoria {v.de(c)} em andamento ({', '.join(b_moves)})",
                    tuple(b_moves),
                )
            )
        tail = mine[-12:]
        seen: set[str] = set()
        for i, a in enumerate(tail):
            if a.piece == P_ or a.castle or a.captured is not None:
                continue
            for bk in tail[i + 1 :]:
                if (
                    bk.from_square == a.to_square
                    and bk.to_square == a.from_square
                    and bk.piece == a.piece
                    and bk.captured is None
                ):
                    key = f"{a.label}-{bk.label}"
                    if key not in seen:
                        seen.add(key)
                        path = "→".join(
                            chess.square_name(s) for s in (a.from_square, a.to_square, a.from_square)
                        )
                        out.append(
                            Motif(
                                "back_and_forth",
                                c,
                                f"Ida e volta {v.de(c)}: {PIECE_NAME[a.piece].capitalize()} {path} ({a.label}, {bk.label})",
                                (a.label, bk.label),
                            )
                        )
                    break
                if bk.from_square == a.to_square:
                    break  # a peça saiu de Y para outro lugar
    out.extend(_exchange_motifs(board, played, history, v))
    return out


EXCHANGE_DROP_CP = 150  # queda máxima (para quem cedeu a qualidade) que ainda é "sacrifício"


def _exchange_motifs(
    board: chess.Board, played: list[PlayedMove], history: dict[int, EngineAnalysis], v: _Voice
) -> list[Motif]:
    """Qualidade cedida: torre captura cavalo/bispo numa casa e é recapturada ali no lance seguinte.

    Conta a sequência inteira de capturas seguidas naquela casa (antes e depois do lance da torre):
    * quem jogou a torre tem de ter INICIADO a sequência (se o adversário capturou primeiro ali, a
      torre só recapturou — ex.: …Bxe1 Rxe1 Rxe1+ é o adversário ganhando a qualidade);
    * o saldo da sequência para quem jogou a torre tem de ser −2 (qualidade) ou −1 (qualidade por
      peão) — Rxd5 Rxd5 Rxd5 ganha peça, não entrega qualidade;
    * se a sequência ainda pode continuar (o lado da torre está a jogar e pode capturar ali), espera.
    Avaliação antes e depois da sequência (perspectiva de quem cedeu): queda ≤ 1,5 = "sacrifício";
    maior = "entrega de qualidade" (erro); sem as duas avaliações, só "qualidade cedida", sem juízo.
    """
    out: list[Motif] = []
    n = len(played)
    for i in range(n - 1):
        a, bk = played[i], played[i + 1]
        if not (
            a.piece == R_ and a.captured in (N_, B_) and bk.to_square == a.to_square and bk.captured == R_
        ):
            continue
        sq = a.to_square
        lo, hi = i, i + 1
        while lo > 0 and played[lo - 1].to_square == sq and played[lo - 1].captured is not None:
            lo -= 1
        while hi + 1 < n and played[hi + 1].to_square == sq and played[hi + 1].captured is not None:
            hi += 1
        run = played[lo : hi + 1]
        c = a.color
        if run[0].color != c:
            continue
        if (
            hi == n - 1
            and board.turn == c
            and any(board.generate_legal_captures(to_mask=chess.BB_SQUARES[sq]))
        ):
            continue
        net = sum(
            PIECE_VALUE[x.captured] * (1 if x.color == c else -1) for x in run if x.captured is not None
        )
        if not -2 <= net <= -1:
            continue
        before, after = history.get(run[0].ply - 1), history.get(run[-1].ply)
        cb = line_cp_white(before) if before is not None else None
        ca = line_cp_white(after) if after is not None else None
        evidence = (a.label, bk.label)
        if cb is None or ca is None:
            text = (
                f"Qualidade cedida {v.por(c)}: {a.label} (recapturado com {bk.label}) — sem avaliação que "
                "confirme sacrifício"
            )
            out.append(Motif("exchange", c, text, evidence))
            continue
        drop = pov(cb, c) - pov(ca, c)
        if drop <= EXCHANGE_DROP_CP:
            text = f"Sacrifício de qualidade {v.de(c)}: {a.label} (recapturado com {bk.label}; a avaliação confirma)"
            out.append(Motif("exchange_sac", c, text, evidence))
        else:
            fall = f"{min(drop, CLAMP_CP) / 100:.1f}".replace(".", ",")
            text = f"Entrega de qualidade {v.de(c)}: {a.label} (a avaliação caiu {fall})"
            out.append(Motif("exchange_loss", c, text, evidence))
    return out


def _structure_since(rp: _Replay, sid: str) -> int:
    """Primeira posição (ply) do trecho final em que a estrutura ``sid`` vale sem interrupção."""
    i = len(rp.pawns) - 1
    seen: tuple[int, int] | None = None
    present = True
    while i > 0:
        key = rp.pawns[i - 1]
        if key != seen:  # a estrutura só muda quando os peões mudam
            seen = key
            present = any(s.id == sid for s in _structures_of(*key))
        if not present:
            break
        i -= 1
    return i


def _adherence(
    struct: Structure,
    plan: SidePlan,
    played: list[PlayedMove],
    projected: Sequence[PlayedMove],
    since: int = 0,
) -> PlanAdherence | None:
    """ "Segue o padrão?": só contam os lances jogados DEPOIS que a estrutura surgiu (ply ``since``).
    Lances-chave do plano entre os últimos ``PLAN_WINDOW`` lances da cor = seguindo (com os lances);
    senão, 4+ dos últimos 6 lances (sem rei/roque) na ala OPOSTA à do plano = desviando; senão =
    ainda não iniciado. (1.d4 não "segue" uma estrutura que só apareceu no lance 5.)"""
    if not plan.patterns:
        return None
    mine = [m for m in played if m.color == plan.color and m.ply > since]
    recent = mine[-PLAN_WINDOW:]
    hits = tuple(m.label for m in recent if any(p.matches(m) for p in plan.patterns))
    predicted = tuple(
        m.label for m in projected if m.color == plan.color and any(p.matches(m) for p in plan.patterns)
    )
    if hits:
        return PlanAdherence(struct.id, plan.color, Adherence.FOLLOWING, hits, predicted, since)
    last = [m for m in recent[-6:] if m.piece != chess.KING and not m.castle]
    if plan.wing in ("dama", "rei") and len(last) >= 4:
        opposite = "rei" if plan.wing == "dama" else "dama"
        off = tuple(m.label for m in last if m.wing == opposite)
        if len(off) >= 4:
            return PlanAdherence(struct.id, plan.color, Adherence.DEVIATING, off, predicted, since)
    return PlanAdherence(struct.id, plan.color, Adherence.NOT_STARTED, (), predicted, since)


def _adherence_text(a: PlanAdherence, plan: SidePlan, v: _Voice) -> str:
    who = v.label(a.color)
    if a.status == Adherence.FOLLOWING:
        text = f"{who}: segue o plano ({', '.join(a.evidence[-4:])})"
    elif a.status == Adherence.DEVIATING:
        text = f"{who}: desvia do plano típico — lances {WING_PHRASE['rei' if plan.wing == 'dama' else 'dama']} ({', '.join(a.evidence[-4:])})"
    else:
        text = f"{who}: plano típico ainda não iniciado" + (f" (chave: {plan.key})" if plan.key else "")
    if a.predicted:
        text += f"; o motor prevê {', '.join(a.predicted[:3])}"
    return text


# ===================================================================== leitura
def read_game(
    board: chess.Board,
    analysis: EngineAnalysis | None = None,
    eval_history: dict[int, EngineAnalysis] | None = None,
    my_color: chess.Color | None = None,
    book: OpeningBook | None = None,
) -> GameReading:
    """Lê a partida em ``board`` (com ``move_stack``; a raiz é a 1ª posição acompanhada — se não for
    a posição inicial, contagens e planos valem "desde o início do acompanhamento").

    * ``analysis``: análise da posição ATUAL (projeção da linha principal). Ignorada se for de
      outra posição ou rasa demais (parcial com profundidade < ``MIN_PROJECTION_DEPTH``).
    * ``eval_history``: {ply: análise final} (ply = lances desde a raiz), para a tendência e para
      confirmar sacrifícios; entradas que não batem com a posição daquele ply são descartadas.
    * ``my_color``: fala em "você/adversário" e usa a sua perspectiva; None = Brancas/Pretas.
    * ``book``: livro de aberturas (None = sem leitura de abertura).
    """
    v = _Voice(my_color)
    perspective = my_color if my_color is not None else chess.WHITE
    rp = _replay(board, book)
    played = list(rp.moves)
    n = len(played)
    root = board.root()
    from_start = root.board_fen() == chess.STARTING_BOARD_FEN and root.turn == chess.WHITE
    key_now = _key_of_fen(board.fen())
    history: dict[int, EngineAnalysis] = {}
    for ply, a in (eval_history or {}).items():
        if 0 <= ply <= n and _key_of_fen(a.fen) == rp.keys[ply]:
            history[ply] = a
    current = analysis if analysis is not None and _key_of_fen(analysis.fen) == key_now else None
    if current is not None and current.complete and current.lines:
        history.setdefault(n, current)

    phase = game_phase(board)
    material = material_text(board, my_color)
    opening = _read_opening(board, book, rp) if book is not None else None
    structures = detect_structures(board)
    pawns = {c: pawn_report(board, c) for c in COLORS}
    trend = _trend(history, n, perspective, v)
    projection = None
    if current is not None and (current.complete or current.depth >= MIN_PROJECTION_DEPTH):
        projection = _project(board, current, perspective, v, n, structures, played[-1] if played else None)
    projected = list(projection.moves) if projection is not None else []
    focus = {
        c: _side_focus(
            board, c, [m for m in played if m.color == c], [m for m in projected if m.color == c], phase
        )
        for c in COLORS
    }
    wings = {c: _king_wing(board, c) for c in COLORS}
    # roques opostos só fora do final: no final o rei sai para o jogo e não há "corrida de ataques"
    opposite = phase != "final" and None not in wings.values() and wings[chess.WHITE] != wings[chess.BLACK]
    files = _files(board)
    outposts = {c: _outposts(board, c) for c in COLORS}
    safety = {c: ks for c in COLORS if (ks := _king_safety(board, c, phase)) is not None}
    confirmed = _confirmed_sacrifices(played, history)
    stats = {c: _move_stats(c, played, confirmed) for c in COLORS}
    motifs = _motifs(board, played, focus, history, v)
    since = {s.id: _structure_since(rp, s.id) for s in structures}
    adherence: list[tuple[Structure, SidePlan, PlanAdherence]] = []
    for s in structures:
        for plan in s.plans:
            adh = _adherence(s, plan, played, projected, since[s.id])
            if adh is not None:
                adherence.append((s, plan, adh))
    tracked_from = None if from_start else root.fullmove_number

    items = _compose(
        v,
        board,
        phase,
        material,
        opening,
        structures,
        pawns,
        trend,
        projection,
        focus,
        opposite,
        files,
        outposts,
        safety,
        stats,
        motifs,
        adherence,
        played,
        root,
        tracked_from,
        since,
    )
    return GameReading(
        my_color=my_color,
        perspective=perspective,
        ply=n,
        phase=phase,
        material=material,
        opening=opening,
        structures=structures,
        pawns=pawns,
        trend=trend,
        projection=projection,
        focus=focus,
        opposite_castling=opposite,
        files=files,
        outposts=outposts,
        king_safety=safety,
        stats=stats,
        motifs=tuple(motifs),
        adherence=tuple(a for _, _, a in adherence),
        items=tuple(items),
        tracked_from=tracked_from,
        structure_since=since,
    )


def _squares(sqs: Iterable[int]) -> str:
    return ", ".join(chess.square_name(s) for s in sqs)


def _compose(
    v: _Voice,
    board: chess.Board,
    phase: str,
    material: str,
    opening: OpeningReading | None,
    structures: tuple[Structure, ...],
    pawns: dict[chess.Color, PawnReport],
    trend: Trend | None,
    projection: Projection | None,
    focus: dict[chess.Color, SideFocus],
    opposite: bool,
    files: tuple[FileInfo, ...],
    outposts: dict[chess.Color, tuple[Outpost, ...]],
    safety: dict[chess.Color, KingSafety],
    stats: dict[chess.Color, MoveStats],
    motifs: list[Motif],
    adherence: list[tuple[Structure, SidePlan, PlanAdherence]],
    played: list[PlayedMove],
    root: chess.Board,
    tracked_from: int | None,
    since: dict[str, int],
) -> list[ReadingItem]:
    """Frases e prioridades (maior = mais importante). Nada aqui inventa: cada frase vem de um detector."""
    items: list[ReadingItem] = []
    add = items.append
    mine = v.my

    # ------------------------------------------------------------------ rumo
    if trend is not None:
        big = abs(trend.delta) >= 100
        if abs(trend.delta) < TREND_MIN_CP:
            tone = Tone.INFO
        else:
            tone = v.tone(trend.perspective, trend.delta > 0)
        add(
            ReadingItem(
                Section.RUMO,
                "trend",
                trend.text,
                90 if big else 70,
                tone,
                (
                    f"{len(trend.points)} avaliações nos últimos {TREND_PLIES} meios-lances"
                    + (" (sua perspectiva)" if mine is not None else " (perspectiva das Brancas)"),
                ),
            )
        )
    if projection is not None:
        line = " ".join(
            m.label if m.color == chess.WHITE or i == 0 else m.san for i, m in enumerate(projection.moves)
        )
        lead = projection.eval_cp
        tone = Tone.INFO if mine is None or lead is None or abs(lead) < EVEN_CP else v.tone(mine, lead > 0)
        add(ReadingItem(Section.RUMO, "projection", projection.text, 85, tone, (f"Linha: {line}",)))
        parts: list[str] = []
        for mn in projection.maneuvers[:2]:
            parts.append(f"manobra {mn.text()} ({v.short(mn.color)})")
        if projection.trades:
            parts.append(
                f"{_plural(len(projection.trades), 'troca', 'trocas')} ({', '.join(projection.trades)})"
            )
        for cm in projection.castles:
            parts.append(
                f"roque {'pequeno' if cm.castle == 'O-O' else 'grande'} {v.de(cm.color)} ({cm.label})"
            )
        if projection.breaks:
            parts.append("rupturas " + ", ".join(m.label for m in projection.breaks[:3]))
        if parts:
            add(ReadingItem(Section.RUMO, "projection_path", "Pelo caminho: " + "; ".join(parts), 60))
    unequal = material != "material igual"
    add(
        ReadingItem(
            Section.RUMO,
            "phase",
            f"Fase: {phase} · {material}",
            55 if unequal else 28,
            Tone.INFO,
        )
    )

    # ------------------------------------------------------- estrutura e planos
    if opening is not None:
        early = board.fullmove_number <= 14
        add(ReadingItem(Section.ESTRUTURA, "opening", opening.text(), 68 if early else 40))
    by_struct: dict[str, list[tuple[SidePlan, PlanAdherence]]] = {}
    for s, plan, a in adherence:
        by_struct.setdefault(s.id, []).append((plan, a))
    for i, s in enumerate(structures):
        detail = [f"Regra: {s.rule}"]
        k = since.get(s.id, 0)
        if k > 0:
            detail.append(f"Surgiu com {played[k - 1].label}; só os lances desde então contam para o plano")
        elif tracked_from is not None:
            detail.append(f"Já presente no início do acompanhamento (lance {tracked_from})")
        summary: list[str] = []
        for plan in s.plans:
            detail.append(f"Plano típico {v.de(plan.color)}: {plan.text}")
        for plan, a in by_struct.get(s.id, []):
            detail.append(_adherence_text(a, plan, v))
            short = {
                Adherence.FOLLOWING: f"seguindo ({', '.join(a.evidence[-3:])})",
                Adherence.DEVIATING: "desviando",
                Adherence.NOT_STARTED: "ainda não iniciado",
            }[a.status]
            summary.append(f"{v.short(plan.color)}: {short}")
        text = f"Estrutura: {s.name}"
        if summary:
            text += " — " + " · ".join(summary)
        elif s.plans:
            text += " — " + s.plans[0].text[0].lower() + s.plans[0].text[1:]
        add(ReadingItem(Section.ESTRUTURA, f"structure:{s.key}", text, 75 - 3 * i, Tone.INFO, tuple(detail)))
    if projection is not None and projection.structures_after:
        add(
            ReadingItem(
                Section.ESTRUTURA,
                "structure_after",
                "Ao fim da linha do motor a estrutura vira: "
                + "; ".join(s.name for s in projection.structures_after),
                56,
            )
        )
    for c in COLORS:
        pr = pawns[c]
        if pr.passed:
            top = max(_rel_rank(sq, c) for sq in pr.passed)
            word = "peão passado" if len(pr.passed) == 1 else "peões passados"
            add(
                ReadingItem(
                    Section.ESTRUTURA,
                    f"passed:{_ck(c)}",
                    f"{v.label(c)}: {word} em {_squares(pr.passed)}",
                    80 if top >= 5 else (70 if top >= 4 else 62),
                    v.tone(c),
                )
            )
        weak: list[str] = []
        for sqs, one, many in (
            (pr.isolated, "peão isolado em ", "peões isolados em "),
            (pr.backward, "peão atrasado em ", "peões atrasados em "),
        ):
            if sqs:
                weak.append((one if len(sqs) == 1 else many) + _squares(sqs))
        if pr.doubled_files:
            cols = ", ".join(FILES[f] for f in pr.doubled_files)
            weak.append(
                ("peões dobrados na coluna " if len(pr.doubled_files) == 1 else "peões dobrados nas colunas ")
                + cols
            )
        islands = _plural(pr.islands, "ilha de peões", "ilhas de peões")
        if weak:
            text = f"{v.label(c)}: {'; '.join(weak)} ({islands})"
            add(ReadingItem(Section.ESTRUTURA, f"weak:{_ck(c)}", text, 50, v.tone(c, False)))
        elif pr.islands:
            add(
                ReadingItem(
                    Section.ESTRUTURA,
                    f"weak:{_ck(c)}",
                    f"{v.label(c)}: {islands}, sem peões isolados, atrasados ou dobrados",
                    22,
                )
            )

    # ------------------------------------------------------------------- foco
    if opposite:
        wk, bk = board.king(chess.WHITE), board.king(chess.BLACK)
        assert wk is not None and bk is not None
        add(
            ReadingItem(
                Section.FOCO,
                "opposite_castling",
                f"Roques opostos (reis em {chess.square_name(wk)} e {chess.square_name(bk)}): corrida de ataques — "
                "os peões avançam contra o rei adversário",
                80,
                Tone.WARN,
            )
        )
    for c in COLORS:
        f = focus[c]
        if f.storm and f.storm_target is not None:
            add(
                ReadingItem(
                    Section.FOCO,
                    f"storm:{_ck(c)}",
                    f"Avalanche de peões {v.de(c)} contra o rei em {chess.square_name(f.storm_target)}: "
                    + ", ".join(f.storm[-4:]),
                    78,
                    v.tone(c) if mine is not None else Tone.WARN,
                )
            )
        if f.dominant is not None:
            n_moves = sum(f.wings.values())
            text = (
                f"{v.label(c)}: {f.wings[f.dominant]} dos últimos {n_moves} lances {WING_PHRASE[f.dominant]}"
            )
            if f.projected_dominant == f.dominant:
                text += "; a linha do motor continua ali"
            elif f.projected_dominant is not None:
                text += f"; a linha do motor leva o jogo {WING_PHRASE[f.projected_dominant]}"
            add(ReadingItem(Section.FOCO, f"wing:{_ck(c)}", text, 58, Tone.INFO, (", ".join(f.recent),)))
        elif f.projected_dominant is not None:
            add(
                ReadingItem(
                    Section.FOCO,
                    f"wing:{_ck(c)}",
                    f"{v.label(c)}: a linha do motor concentra os lances {WING_PHRASE[f.projected_dominant]}",
                    52,
                )
            )
        if f.approach:
            add(
                ReadingItem(
                    Section.FOCO,
                    f"approach:{_ck(c)}",
                    f"{v.label(c)}: aproxima peças do rei adversário ({', '.join(f.approach[-4:])})",
                    62,
                    v.tone(c) if mine is not None else Tone.WARN,
                )
            )
    for c in COLORS:
        ks = safety.get(c)
        if ks is None:
            continue
        where = chess.square_name(ks.king)
        if ks.level == "exposto":
            add(
                ReadingItem(
                    Section.FOCO,
                    f"king:{_ck(c)}",
                    f"Rei {v.de(c)} exposto em {where}: escudo de {_plural(ks.shield, 'peão', 'peões')}, "
                    f"{_plural(ks.attackers, 'peça adversária mira', 'peças adversárias miram')} a zona do rei",
                    88 if c == mine else 82,
                    Tone.WARN if mine is None else v.tone(c, False),
                )
            )
        elif ks.in_center:
            add(
                ReadingItem(
                    Section.FOCO,
                    f"king:{_ck(c)}",
                    f"Rei {v.de(c)} ainda no centro ({where}) com coluna aberta por perto",
                    66,
                    Tone.WARN if mine is None else v.tone(c, False),
                )
            )
        elif ks.level == "atenção" and c == mine:
            add(
                ReadingItem(
                    Section.FOCO,
                    f"king:{_ck(c)}",
                    f"Seu rei em {where} pede atenção: escudo de {_plural(ks.shield, 'peão', 'peões')}, "
                    f"{_plural(ks.attackers, 'atacante', 'atacantes')} perto",
                    54,
                    Tone.WARN,
                )
            )
    file_parts: list[str] = []
    controlled = False
    for fi in files:
        occ_w, occ_b = fi.occupants[chess.WHITE], fi.occupants[chess.BLACK]
        if fi.kind == "aberta":
            if occ_w and occ_b:
                who = f"disputada ({', '.join(occ_w)} × {', '.join(occ_b)})"
            elif occ_w or occ_b:
                c = chess.WHITE if occ_w else chess.BLACK
                who = f"{v.short(c)} ({', '.join(occ_w or occ_b)})"
                controlled = True
            else:
                who = "livre"
            file_parts.append(f"{FILES[fi.file]} aberta — {who}")
        elif fi.for_color is not None and fi.occupants[fi.for_color]:
            file_parts.append(
                f"{FILES[fi.file]} semiaberta {v.de(fi.for_color)} ({', '.join(fi.occupants[fi.for_color])})"
            )
            controlled = True
    if file_parts:
        add(
            ReadingItem(
                Section.FOCO, "files", "Colunas: " + "; ".join(file_parts[:4]), 48 if controlled else 38
            )
        )
    for c in COLORS:
        ops = outposts[c][:2]
        if not ops:
            continue
        parts_o = []
        for op in ops:
            if op.occupant is not None:
                parts_o.append(f"{chess.square_name(op.square)} (ocupada pelo {PIECE_NAME[op.occupant]})")
            else:
                parts_o.append(chess.square_name(op.square))
        occupied = any(op.occupant is not None for op in ops)
        add(
            ReadingItem(
                Section.FOCO,
                f"outpost:{_ck(c)}",
                f"{'Casa forte' if len(ops) == 1 else 'Casas fortes'} {v.de(c)}: {', '.join(parts_o)}"
                + ("" if occupied else " — bom posto para um cavalo"),
                55 if occupied else 46,
                v.tone(c),
            )
        )

    # ---------------------------------------------------------------- padrões
    motif_prio = {
        "exchange_sac": 64,
        "exchange_loss": 64,
        "minority": 52,
        "exchange": 46,
        "avalanche": 45,
        "back_and_forth": 40,
        "fianchetto": 30,
    }
    for mt in motifs:
        if mt.key == "avalanche":
            continue  # já está no Foco com o alvo
        if mt.key in ("exchange_sac", "minority"):
            tone = v.tone(mt.color)
        elif mt.key == "exchange_loss":  # erro de quem cedeu: ruim para ele, bom para o outro
            tone = Tone.WARN if mine is None else v.tone(mt.color, False)
        else:
            tone = Tone.INFO
        add(
            ReadingItem(
                Section.PADROES,
                f"motif:{mt.key}:{_ck(mt.color)}",
                mt.text,
                motif_prio.get(mt.key, 40),
                tone,
            )
        )
    tag_order = (Tag.FORK, Tag.PIN, Tag.SACRIFICE, Tag.PASSED_PAWN, Tag.PROMOTION, Tag.KING_ATTACK, Tag.CHECK)
    for c in COLORS:
        st = stats[c]
        bits = [f"{t.value} ×{st.tags[t]}" for t in tag_order if st.tags.get(t)]
        if bits:
            add(ReadingItem(Section.PADROES, f"tags:{_ck(c)}", f"{v.label(c)}: {', '.join(bits)}", 34))

    # ---------------------------------------------------------- lances usados
    span = "" if tracked_from is None else f" desde o início do acompanhamento (lance {tracked_from})"
    for c in COLORS:
        st = stats[c]
        if not st.moves:
            continue
        pieces = ", ".join(f"{PIECE_NAME[pt]} {k}" for pt, k in st.by_piece.items())
        head = f"{v.label(c)}: {_plural(st.moves, 'lance', 'lances')}{span} — {pieces}"
        extra = [_plural(st.captures, "captura", "capturas"), _plural(st.checks, "xeque", "xeques")]
        if st.castle is not None:
            extra.append(f"roque {'pequeno' if st.castle == 'O-O' else 'grande'} no lance {st.castle_number}")
        else:
            note = _castle_note(board, root, c, tracked_from is None)
            if note:
                extra.append(note)
        add(ReadingItem(Section.LANCES, f"stats:{_ck(c)}", head + "; " + ", ".join(extra), 30))
    return items


def _castle_note(board: chess.Board, root: chess.Board, c: chess.Color, from_start: bool) -> str:
    """Roque de ``c`` quando nenhum roque foi jogado desde a raiz (só o que dá para saber).

    Da posição inicial — ou de uma raiz em que ``c`` ainda tinha direito de roque (então não rocou
    antes dela) — a partir do lance 10: "ainda sem roque" (rei na casa inicial) ou "rei já se moveu
    sem roque". Raiz sem direito de roque: não sabemos se houve roque antes; só o fato de o rei já
    estar abrigado em c/g na raiz é dito.
    """
    home = chess.E1 if c == chess.WHITE else chess.E8
    if from_start or root.has_castling_rights(c):
        if board.fullmove_number < 10:
            return ""
        return "ainda sem roque" if board.king(c) == home else "rei já se moveu sem roque"
    k0 = root.king(c)
    if k0 is not None and _rel_rank(k0, c) == 0 and chess.square_file(k0) in (FILE_C, FILE_G):
        return f"rei já estava em {chess.square_name(k0)} no início do acompanhamento"
    return ""
