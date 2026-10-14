"""Livro de aberturas nomeadas (lichess-org/chess-openings, CC0): "jogada conhecida".

* ``identify``: abertura nomeada mais profunda alcançada pela partida (por posição, então
  transposições contam).
* ``known_moves``: lances a partir da posição atual que seguem alguma linha nomeada — com o nome
  da posição resultante (se houver) e quantas linhas do livro passam por ali.

O índice é montado uma única vez (≈ 3.900 linhas) e compartilhado (``default_book``).
"""

from __future__ import annotations

import csv
import logging
import threading
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import chess

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Opening:
    eco: str
    name: str
    moves_uci: tuple[str, ...]

    @property
    def ply(self) -> int:
        return len(self.moves_uci)

    def label(self) -> str:
        return f"{self.name} ({self.eco})"


@dataclass(frozen=True)
class KnownMove:
    move_uci: str
    san: str
    named: Opening | None  # posição resultante tem nome próprio
    lines: int  # quantas linhas nomeadas passam por este lance
    examples: tuple[str, ...]  # alguns nomes das linhas que continuam por aqui


def _key(board: chess.Board) -> str:
    return board.epd()


def openings_dir() -> Path:
    from argus.sandbox.render import assets_dir

    return assets_dir() / "openings"


class OpeningBook:
    def __init__(self, folder: Path | None = None) -> None:
        self.by_position: dict[str, Opening] = {}
        self._edges: dict[str, dict[str, list[int]]] = defaultdict(dict)
        self.lines: list[Opening] = []
        folder = folder or openings_dir()
        for path in sorted(folder.glob("*.tsv")):
            with path.open(encoding="utf-8", newline="") as f:
                for row in csv.DictReader(f, delimiter="\t"):
                    self._add(row["eco"], row["name"], row["pgn"])
        if not self.lines:
            log.warning("Nenhuma abertura carregada de %s", folder)

    def _add(self, eco: str, name: str, pgn: str) -> None:
        board = chess.Board()
        moves: list[str] = []
        idx = len(self.lines)
        try:
            for tok in pgn.split():
                if tok.endswith("."):
                    continue
                mv = board.parse_san(tok)
                self._edges[_key(board)].setdefault(mv.uci(), []).append(idx)
                board.push(mv)
                moves.append(mv.uci())
        except ValueError:
            log.warning("Linha de abertura inválida ignorada: %s %s", eco, name)
            return
        op = Opening(eco, name, tuple(moves))
        self.lines.append(op)
        key = _key(board)
        cur = self.by_position.get(key)
        if cur is None or op.ply < cur.ply:
            self.by_position[key] = op

    def __len__(self) -> int:
        return len(self.lines)

    # ------------------------------------------------------------- consultas
    def name_of(self, board: chess.Board) -> Opening | None:
        return self.by_position.get(_key(board))

    def identify(self, board: chess.Board) -> Opening | None:
        """Abertura nomeada mais recente ao longo da partida (``board`` com ``move_stack``)."""
        replay = board.root()
        found = self.by_position.get(_key(replay))
        for mv in board.move_stack:
            replay.push(mv)
            hit = self.by_position.get(_key(replay))
            if hit is not None:
                found = hit
        return found

    def in_book(self, board: chess.Board) -> bool:
        key = _key(board)
        return key in self.by_position or key in self._edges

    def lookup_epd(self, epd: str) -> tuple[Opening | None, bool]:
        """(nome da posição, está no livro) pelo EPD já calculado — para laços que já têm a chave."""
        return self.by_position.get(epd), epd in self.by_position or epd in self._edges

    def known_moves(self, board: chess.Board, max_examples: int = 3) -> list[KnownMove]:
        edges = self._edges.get(_key(board), {})
        out: list[KnownMove] = []
        for uci, idxs in edges.items():
            mv = chess.Move.from_uci(uci)
            if mv not in board.legal_moves:
                continue
            after = board.copy(stack=False)
            after.push(mv)
            names: list[str] = []
            for i in sorted(idxs, key=lambda i: self.lines[i].ply):
                n = self.lines[i].name
                if n not in names:
                    names.append(n)
                if len(names) >= max_examples:
                    break
            out.append(KnownMove(uci, board.san(mv), self.name_of(after), len(idxs), tuple(names)))
        out.sort(key=lambda k: (-k.lines, k.san))
        return out


_book: OpeningBook | None = None
_lock = threading.Lock()


def book_if_ready() -> OpeningBook | None:
    """Não bloqueia: None enquanto o livro carrega (``preload``) ou se estiver indisponível."""
    b = _book
    return b if b is not None and len(b) else None


def preload() -> None:
    """Carrega o livro em segundo plano (≈ 2–3 s) para não travar a interface."""
    threading.Thread(target=default_book, name="argus-openings", daemon=True).start()


def default_book() -> OpeningBook | None:
    """Livro compartilhado (carregado na primeira chamada); None se os arquivos faltarem."""
    global _book
    with _lock:
        if _book is None:
            try:
                _book = OpeningBook()
            except OSError:
                log.exception("Livro de aberturas indisponível")
                return None
        return _book if len(_book) else None
