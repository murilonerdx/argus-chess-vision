"""Lances candidatos: probabilidade, qualidade e tipo de cada linha MultiPV, e opções por estilo.

Para cada linha do Stockfish:

* **V/E/D do motor** (``UCI_ShowWDL``): probabilidade de vitória/empate/derrota pelo modelo do
  Stockfish — supõe que os dois lados joguem no nível do motor; por isso, na abertura, mostra
  muito empate.
* **Pontuação esperada**: a curva da avaliação usada pelo Lichess
  (``1 / (1 + e^(-0,00368208·cp))``), mais próxima da intuição de partidas entre pessoas.
* **Qualidade** (melhor lance / boa / imprecisão / erro / erro grave) pela perda em relação à
  melhor linha, e **tipos** (``argus.chess.move_tags``).
* No laboratório, a **chance de o nível sortear** cada lance (``argus.chess.strength``).

``style_options`` resume as alternativas: melhor, mais seguro, agressivo e posicional.
"""

from __future__ import annotations

import enum
import math
from dataclasses import dataclass

import chess

from argus.chess.coach import MATE_CP, MoveQuality, classify_loss
from argus.chess.move_tags import AGGRESSIVE_TAGS, POSITIONAL_TAGS, Tag, move_tags
from argus.chess.openings import OpeningBook
from argus.chess.strength import (
    MoveBook,
    PlayStyle,
    StrengthLevel,
    line_value,
    pick_probabilities,
    weigh_candidates,
)
from argus.domain.types import EngineAnalysis

LICHESS_K = 0.00368208


def expected_score(value_cp: int) -> float:
    """Pontuação esperada 0..1 para quem joga, a partir da avaliação (curva do Lichess)."""
    if abs(value_cp) >= MATE_CP - 1000:
        return 1.0 if value_cp > 0 else 0.0
    return 1.0 / (1.0 + math.exp(-LICHESS_K * value_cp))


@dataclass(frozen=True)
class MoveCandidate:
    rank: int  # 1 = melhor linha
    move_uci: str
    san: str
    pv_san: tuple[str, ...]
    pv_uci: tuple[str, ...]
    value_cp: int  # perspectiva de quem joga (mate -> ±MATE_CP ajustado)
    mate: int | None  # perspectiva de quem joga
    loss_cp: int
    expected: float  # 0..1
    wdl: tuple[float, float, float] | None  # vitória, empate, derrota (0..1) de quem joga
    quality: MoveQuality
    tags: tuple[Tag, ...]
    pick_probability: float | None = None  # chance de o nível sortear (laboratório)
    opening: str | None = None  # nome da abertura alcançada pelo lance (livro), se houver

    @property
    def move(self) -> chess.Move:
        return chess.Move.from_uci(self.move_uci)

    def eval_text(self) -> str:
        if self.mate is not None:
            return f"mate em {abs(self.mate)}" if self.mate > 0 else f"leva mate em {abs(self.mate)}"
        return f"{self.value_cp / 100:+.2f}"

    def wdl_text(self) -> str:
        if self.wdl is None:
            return "V/E/D indisponível"
        w, d, lo = self.wdl
        return f"V {w * 100:.0f}% · E {d * 100:.0f}% · D {lo * 100:.0f}%"

    def tags_text(self) -> str:
        parts = [t.value for t in self.tags]
        if self.opening:
            parts.append(f"→ {self.opening}")
        return ", ".join(parts)

    def plan_text(self, max_moves: int = 6) -> str:
        return " ".join(self.pv_san[:max_moves])


def build_candidates(
    board: chess.Board,
    analysis: EngineAnalysis,
    strength: StrengthLevel | None = None,
    book: MoveBook | None = None,
    style: PlayStyle = PlayStyle.BALANCED,
    openings: OpeningBook | None = None,
) -> tuple[MoveCandidate, ...]:
    """Candidatos ordenados pela avaliação (só lances legais; linhas repetidas são ignoradas)."""
    color = board.turn
    rows: list[
        tuple[int, str, tuple[str, ...], tuple[str, ...], int | None, tuple[float, float, float] | None]
    ] = []
    seen: set[str] = set()
    for line in analysis.lines:
        if not line.moves_uci:
            continue
        uci = line.moves_uci[0]
        if uci in seen or chess.Move.from_uci(uci) not in board.legal_moves:
            continue
        v = line_value(line, color)
        if v is None:
            continue
        seen.add(uci)
        mate = None if line.mate is None else (line.mate if color == chess.WHITE else -line.mate)
        wdl = None
        if line.wdl is not None:
            w, d, lo = (x / 1000.0 for x in line.wdl)
            wdl = (w, d, lo) if color == chess.WHITE else (lo, d, w)
        rows.append((v, uci, line.san, line.moves_uci, mate, wdl))
    if not rows:
        return ()
    rows.sort(key=lambda r: -r[0])
    best = rows[0][0]
    probs: dict[str, float] = {}
    if strength is not None:
        probs = pick_probabilities(weigh_candidates(board, analysis, strength, book, style))
    known = {k.move_uci: k for k in openings.known_moves(board)} if openings is not None else {}
    out: list[MoveCandidate] = []
    for rank, (v, uci, pv, pv_uci, mate, wdl) in enumerate(rows, start=1):
        loss = best - v
        move = chess.Move.from_uci(uci)
        tags = list(move_tags(board, move))
        if Tag.SACRIFICE in tags and loss > 150:
            tags[tags.index(Tag.SACRIFICE)] = Tag.HANGS
        quality = MoveQuality.BEST if loss <= 0 else classify_loss(loss)
        km = known.get(uci)
        if km is not None:
            tags.insert(0, Tag.BOOK)
        out.append(
            MoveCandidate(
                rank=rank,
                move_uci=uci,
                san=board.san(move),
                pv_san=tuple(pv),
                pv_uci=tuple(pv_uci),
                value_cp=v,
                mate=mate,
                loss_cp=loss,
                expected=expected_score(v),
                wdl=wdl,
                quality=quality,
                tags=tuple(tags),
                pick_probability=probs.get(uci, 0.0) if strength is not None else None,
                opening=km.named.label() if km is not None and km.named is not None else None,
            )
        )
    return tuple(out)


class Option(enum.StrEnum):
    BEST = "Melhor lance"
    SAFE = "Mais seguro"
    AGGRESSIVE = "Agressivo"
    POSITIONAL = "Posicional"


OPTION_HINT = {
    Option.BEST: "maior avaliação do Stockfish",
    Option.SAFE: "menor chance de derrota pelo modelo V/E/D, sem perder mais de 0,8 peão",
    Option.AGGRESSIVE: "xeque, captura, sacrifício ou ataque ao rei, perdendo no máximo 1,5 peão",
    Option.POSITIONAL: "lance tranquilo, desenvolvimento, roque ou peão, perdendo no máximo 1 peão",
}


def style_options(cands: tuple[MoveCandidate, ...]) -> dict[Option, MoveCandidate]:
    """Uma sugestão por tipo de jogada (um tipo some se nenhum candidato servir).

    "Agressivo" e "Posicional" preferem um lance diferente dos já sugeridos, quando existir um
    que caiba no critério — assim as opções mostram jogadas de fato diferentes.
    """
    if not cands:
        return {}
    opts: dict[Option, MoveCandidate] = {Option.BEST: cands[0]}
    safe_pool = [c for c in cands if c.loss_cp <= 80 and c.wdl is not None]
    if safe_pool:
        opts[Option.SAFE] = min(
            safe_pool,
            key=lambda c: (c.wdl[2], -c.wdl[0], c.loss_cp),  # type: ignore[index]
        )
    for option, tags, max_loss in (
        (Option.AGGRESSIVE, AGGRESSIVE_TAGS, 150),
        (Option.POSITIONAL, POSITIONAL_TAGS, 100),
    ):
        pool = [c for c in cands if c.loss_cp <= max_loss and set(c.tags) & tags]
        if not pool:
            continue
        used = {c.move_uci for c in opts.values()}
        fresh = [c for c in pool if c.move_uci not in used]
        opts[option] = min(fresh or pool, key=lambda c: c.loss_cp)
    return opts
