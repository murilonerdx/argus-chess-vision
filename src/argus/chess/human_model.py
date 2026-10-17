"""Modelos de "jogador humano": probabilidade de cada resposta numa posição.

Usados para calcular chances práticas (armadilhas), sortear as respostas do adversário no treino
de repertório e estimar a dificuldade de exercícios. Todos seguem ``HumanModel``:

* ``MaiaModel`` — rede Maia (lc0) de um rating; a referência mais fiel a pessoas.
* ``BookModel`` — popularidade das linhas nomeadas do livro de aberturas (só na teoria).
* ``PersonalModel`` — os SEUS lances já vistos (``ProgressStore.human_moves``).
* ``BlendModel`` — mistura ponderada (ex.: você 60% + Maia 40%), com fallback automático.

As distribuições devolvidas só contêm lances legais e somam 1 (ou são vazias).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Protocol

import chess

log = logging.getLogger(__name__)


class HumanModel(Protocol):
    name: str

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        """uci -> probabilidade (soma 1) para quem joga em ``board``; {} se o modelo não souber."""
        ...


def normalize(dist: dict[str, float], board: chess.Board | None = None) -> dict[str, float]:
    legal = {m.uci() for m in board.legal_moves} if board is not None else None
    clean = {u: p for u, p in dist.items() if p > 0 and (legal is None or u in legal)}
    total = sum(clean.values())
    return {u: p / total for u, p in clean.items()} if total > 0 else {}


def top_p(dist: dict[str, float], p: float = 0.95, max_moves: int = 8) -> dict[str, float]:
    """Mantém os lances mais prováveis até somar ``p`` (no máximo ``max_moves``) e renormaliza."""
    kept: dict[str, float] = {}
    acc = 0.0
    for u, q in sorted(dist.items(), key=lambda kv: -kv[1]):
        kept[u] = q
        acc += q
        if acc >= p or len(kept) >= max_moves:
            break
    return normalize(kept)


class MaiaModel:
    """Rede Maia via lc0 (criada sob demanda; ``available`` diz se há lc0 + pesos).

    ``close`` é definitivo: depois dele o modelo não sabe mais nada ({}) e nunca reabre o lc0 —
    uma thread que ainda o usava não deixa um processo órfão para trás."""

    def __init__(self, rating: int = 1500) -> None:
        self.rating = rating
        self.name = f"Maia {rating}"
        self._client: object = None
        self._closed = False
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        from argus.chess.maia import available_ratings

        return self.rating in available_ratings()

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        # a consulta inteira sob o lock (o lc0 já atende uma por vez): assim ``close`` espera a
        # consulta em andamento e nenhuma consulta começa depois dele
        with self._lock:
            if self._closed:
                return {}
            if self._client is None:
                from argus.chess.maia import MaiaClient, MaiaUnavailableError

                try:
                    self._client = MaiaClient(self.rating)
                except MaiaUnavailableError:
                    self._client = False
            client = self._client
            if client is False:
                return {}
            try:
                return normalize(client.policy(board), board)  # type: ignore[attr-defined]
            except Exception:
                log.exception("Maia falhou")
                return {}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            client, self._client = self._client, None
        if client not in (None, False):
            client.close()  # type: ignore[attr-defined]


class BookModel:
    """Popularidade no livro de aberturas: nº de linhas nomeadas que seguem cada lance."""

    name = "livro de aberturas"

    def __init__(self, book: object = None) -> None:
        self._book = book

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        from argus.chess.openings import book_if_ready

        book = self._book or book_if_ready()
        if book is None:
            return {}
        moves = book.known_moves(board)  # type: ignore[attr-defined]
        return normalize({k.move_uci: float(k.lines) for k in moves}, board)


class PersonalModel:
    """Os seus lances (posição → lance) registrados pelo app, com suavização de Laplace."""

    name = "você"

    def __init__(
        self, source: Callable[[chess.Board], list[tuple[str, int, float]]], min_count: int = 1
    ) -> None:
        self._source = source  # ex.: ProgressStore().human_replies
        self.min_count = min_count

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        rows = self._source(board)
        if sum(c for _, c, _ in rows) < self.min_count:
            return {}
        return normalize({u: c + 0.5 for u, c, _ in rows}, board)


class BlendModel:
    """Mistura de modelos com pesos; modelos que não sabem a posição são ignorados."""

    def __init__(self, parts: list[tuple[HumanModel, float]]) -> None:
        self.parts = parts
        self.name = " + ".join(f"{m.name} {w:.0%}" for m, w in parts)

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        acc: dict[str, float] = {}
        used = 0.0
        for model, weight in self.parts:
            dist = model.reply_distribution(board)
            if not dist:
                continue
            used += weight
            for u, p in dist.items():
                acc[u] = acc.get(u, 0.0) + weight * p
        return normalize(acc, board) if used > 0 else {}


def default_model(
    rating: int = 1500, personal: Callable[[chess.Board], list[tuple[str, int, float]]] | None = None
) -> HumanModel:
    """Melhor modelo disponível: (você +) Maia do rating, senão livro de aberturas."""
    parts: list[tuple[HumanModel, float]] = []
    if personal is not None:
        parts.append((PersonalModel(personal, min_count=2), 0.6))
    maia = MaiaModel(rating)
    if maia.available:
        parts.append((maia, 1.0))
    parts.append((BookModel(), 0.3))
    return BlendModel(parts)
