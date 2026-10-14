"""Resumo pós-partida: precisão por lado, contagem por qualidade, momento decisivo, pior lance
e o lance que mais aproveitou um erro do adversário.

Precisão segue a fórmula pública do Lichess: chance de vitória ``wp(cp) = 50 + 50·(2/(1+e^(-0,00368208·cp)) − 1)``
e precisão do lance ``103,1668·e^(−0,04354·(wp_antes − wp_depois)) − 3,1669`` (limitada a 0–100),
com ``wp`` na perspectiva de quem jogou. A precisão do lado é a média simples dos lances avaliados.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

import chess

from argus.chess.coach import MATE_CP, MoveQuality, MoveReview

K = 0.00368208


def win_pct(cp: float) -> float:
    cp = max(-1000.0, min(1000.0, cp))  # mates e vantagens enormes saturam
    return 50 + 50 * (2 / (1 + math.exp(-K * cp)) - 1)


def move_accuracy(wp_before: float, wp_after: float) -> float:
    acc = 103.1668 * math.exp(-0.04354 * max(0.0, wp_before - wp_after)) - 3.1669
    return max(0.0, min(100.0, acc))


@dataclass(frozen=True)
class KeyMove:
    ply: int
    san: str
    color: chess.Color
    delta_pct: float  # variação da chance de vitória de quem jogou (negativo = perdeu)

    def text(self) -> str:
        num = (self.ply + 1) // 2
        dots = "." if self.color == chess.WHITE else "…"
        return f"{num}{dots}{self.san} ({self.delta_pct:+.0f} pp)"


@dataclass
class GameSummary:
    accuracy: dict[chess.Color, float | None]
    counts: dict[chess.Color, Counter[MoveQuality]]
    decisive: KeyMove | None  # lance que mais derrubou a chance de vitória de quem jogou
    worst: dict[chess.Color, KeyMove | None]
    punished: dict[chess.Color, KeyMove | None]  # aproveitou o erro anterior do adversário
    lines: list[str] = field(default_factory=list)


def summarize(reviews: dict[int, MoveReview], result: str = "*") -> GameSummary:
    accs: dict[chess.Color, list[float]] = {chess.WHITE: [], chess.BLACK: []}
    counts: dict[chess.Color, Counter[MoveQuality]] = {chess.WHITE: Counter(), chess.BLACK: Counter()}
    keyed: list[KeyMove] = []
    for ply in sorted(reviews):
        r = reviews[ply]
        counts[r.color][r.quality] += 1
        if r.loss_cp is None or r.eval_after_white is None:
            continue
        after = r.eval_after_white if r.color == chess.WHITE else -r.eval_after_white
        after = max(-MATE_CP, min(MATE_CP, after))
        before = after + r.loss_cp
        wb, wa = win_pct(before), win_pct(after)
        accs[r.color].append(move_accuracy(wb, wa))
        keyed.append(KeyMove(ply, r.san, r.color, wa - wb))
    accuracy = {c: (sum(v) / len(v) if v else None) for c, v in accs.items()}
    decisive = min(keyed, key=lambda k: k.delta_pct) if keyed else None
    if decisive is not None and decisive.delta_pct > -10:
        decisive = None  # nenhum lance mudou a partida de verdade
    worst = {
        c: min((k for k in keyed if k.color == c), key=lambda k: k.delta_pct, default=None)
        for c in (chess.WHITE, chess.BLACK)
    }
    punished: dict[chess.Color, KeyMove | None] = {chess.WHITE: None, chess.BLACK: None}
    by_ply = {k.ply: k for k in keyed}
    for k in keyed:
        prev = by_ply.get(k.ply - 1)
        r = reviews[k.ply]
        if prev is None or prev.delta_pct > -10 or r.quality not in (MoveQuality.BEST, MoveQuality.GOOD):
            continue
        cur = punished[k.color]
        if cur is None or prev.delta_pct < by_ply[cur.ply - 1].delta_pct:
            punished[k.color] = k
    s = GameSummary(accuracy, counts, decisive, worst, punished)
    for color, name in ((chess.WHITE, "Brancas"), (chess.BLACK, "Pretas")):
        a = accuracy[color]
        c = counts[color]
        acc = f"{a:.0f}%" if a is not None else "—"
        s.lines.append(
            f"{name}: precisão {acc} · {c[MoveQuality.BEST]} melhores · {c[MoveQuality.INACCURACY]} imprecisões"
            f" · {c[MoveQuality.MISTAKE]} erros · {c[MoveQuality.BLUNDER]} erros graves"
        )
    if decisive is not None:
        s.lines.append(f"Momento decisivo: {decisive.text()}")
    for color, name in ((chess.WHITE, "Brancas"), (chess.BLACK, "Pretas")):
        p = punished[color]
        if p is not None:
            s.lines.append(f"Melhor momento das {name}: {p.text()} aproveitou o erro do adversário")
    if result != "*":
        s.lines.insert(0, f"Resultado: {result}")
    return s
