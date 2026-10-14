"""Análise de vários jogos (PGN) e os agregados do relatório.

* Filtro por jogador: nome comparado aos cabeçalhos White/Black (sem acentos e sem caixa; nome
  contido também vale — "Carlsen" acha "Carlsen, Magnus"); partidas sem o jogador são puladas.
* Um cache por posição (``AnalysisCache``) é compartilhado entre as partidas: aberturas repetidas
  não são analisadas de novo.
* Ordem cronológica pelos cabeçalhos ``UTCDate``/``Date`` (+ hora) quando todas as partidas têm
  data completa; senão, a ordem do arquivo. A tendência é a inclinação da reta de mínimos
  quadrados da precisão por partida nessa ordem (pontos de precisão por partida).
"""

from __future__ import annotations

import io
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import chess
import chess.pgn

from argus.analysis.game_report import (
    ERROR_MIN_CP,
    AnalysisCache,
    AnalysisEngine,
    CancelFlag,
    ErrorCategory,
    GameReport,
    MoveAnalysis,
    Phase,
    ProgressFn,
    analyze_game,
    is_cancelled,
    match_player,
)
from argus.chess.coach import MoveQuality
from argus.chess.openings import OpeningBook, default_book

TREND_FLAT = 0.5  # |inclinação| abaixo disso (pontos de precisão por partida) = estável


@dataclass(frozen=True)
class PhaseStats:
    phase: Phase
    moves: int
    mean_loss: float | None  # perda efetiva média (cp por lance)
    accuracy: float | None  # média da precisão dos lances
    errors: int  # lances com perda ≥ 80 cp


@dataclass(frozen=True)
class OpeningStats:
    name: str  # família da abertura ("Sicilian Defense")
    games: int
    points: float
    scored_games: int  # partidas com resultado conhecido
    accuracy: float | None
    variations: tuple[str, ...]

    @property
    def score_pct(self) -> float | None:
        return 100.0 * self.points / self.scored_games if self.scored_games else None


@dataclass(frozen=True)
class Moment:
    game_index: int  # posição em ``BatchReport.games``
    game_label: str
    move: MoveAnalysis


def _mean(values: Iterable[float]) -> float | None:
    vals = list(values)
    return sum(vals) / len(vals) if vals else None


def _date_key(report: GameReport) -> str | None:
    h = report.headers
    date = h.get("UTCDate") or h.get("Date") or ""
    if len(date) != 10 or "?" in date:
        return None
    time = h.get("UTCTime") or h.get("Time") or "00:00:00"
    return f"{date} {time if '?' not in time else '00:00:00'}"


def slope(values: list[float]) -> float | None:
    """Inclinação da reta de mínimos quadrados de ``values`` (x = 0, 1, 2, …)."""
    n = len(values)
    if n < 2:
        return None
    mx = (n - 1) / 2
    my = sum(values) / n
    den = sum((i - mx) ** 2 for i in range(n))
    return sum((i - mx) * (v - my) for i, v in enumerate(values)) / den


@dataclass
class BatchReport:
    games: list[GameReport]
    player_name: str | None = None
    player_color: chess.Color | None = None
    time_s: float = 0.1
    multipv: int = 2
    skipped: int = 0  # partidas lidas sem o jogador (ou sem lances)
    parse_errors: list[str] = field(default_factory=list)
    cancelled: bool = False

    # ------------------------------------------------------------ partidas
    def chronological(self) -> list[GameReport]:
        keys = [_date_key(g) for g in self.games]
        if any(k is None for k in keys):
            return list(self.games)
        order = sorted(range(len(self.games)), key=lambda i: (keys[i] or "", i))
        return [self.games[i] for i in order]

    def player_label(self) -> str:
        if self.player_name:
            return self.player_name
        if self.player_color is not None:
            return "Brancas" if self.player_color == chess.WHITE else "Pretas"
        return "os dois lados"

    def player_moves(self) -> list[tuple[int, MoveAnalysis]]:
        return [(i, m) for i, g in enumerate(self.games) for m in g.player_moves()]

    # ------------------------------------------------------------ precisão
    def accuracy_by_game(self) -> list[tuple[GameReport, float]]:
        """(partida, precisão do jogador) em ordem cronológica, só partidas com precisão."""
        return [(g, a) for g in self.chronological() if (a := g.accuracy) is not None]

    @property
    def mean_accuracy(self) -> float | None:
        return _mean(a for _g, a in self.accuracy_by_game())

    @property
    def trend(self) -> float | None:
        """Pontos de precisão por partida (≥ 3 partidas com precisão); None se não der para medir."""
        accs = [a for _g, a in self.accuracy_by_game()]
        return slope(accs) if len(accs) >= 3 else None

    def trend_text(self) -> str:
        t = self.trend
        if t is None:
            return "tendência: poucas partidas para medir (mínimo 3)"
        word = "estável" if abs(t) < TREND_FLAT else "subindo" if t > 0 else "caindo"
        return f"tendência: {word} ({t:+.1f} pontos de precisão por partida)".replace(".", ",")

    # -------------------------------------------------------------- erros
    def quality_counts(self) -> Counter[MoveQuality]:
        return Counter(m.quality for _i, m in self.player_moves())

    @property
    def blunders(self) -> int:
        return self.quality_counts()[MoveQuality.BLUNDER]

    def phase_stats(self) -> dict[Phase, PhaseStats]:
        out: dict[Phase, PhaseStats] = {}
        moves = [m for _i, m in self.player_moves()]
        for phase in Phase:
            ms = [m for m in moves if m.phase == phase and m.loss_cp is not None]
            out[phase] = PhaseStats(
                phase,
                len(ms),
                _mean(float(m.loss_cp) for m in ms if m.loss_cp is not None),
                _mean(m.accuracy for m in ms if m.accuracy is not None),
                sum(1 for m in ms if (m.loss_cp or 0) >= ERROR_MIN_CP),
            )
        return out

    def category_counts(self) -> Counter[ErrorCategory]:
        return Counter(m.category for _i, m in self.player_moves() if m.category is not None)

    def category_mean_loss(self) -> dict[ErrorCategory, float]:
        acc: dict[ErrorCategory, list[float]] = {}
        for _i, m in self.player_moves():
            if m.category is not None and m.loss_cp is not None:
                acc.setdefault(m.category, []).append(float(m.loss_cp))
        return {c: sum(v) / len(v) for c, v in acc.items()}

    def errors(self) -> list[Moment]:
        return [Moment(i, self.games[i].label(), m) for i, m in self.player_moves() if m.category is not None]

    def worst_moments(self, n: int = 10) -> list[Moment]:
        """Lances do jogador que mais derrubaram a chance de vitória (desempate: perda em cp)."""
        ranked = [
            (i, m)
            for i, m in self.player_moves()
            if m.loss_cp is not None and m.loss_cp >= ERROR_MIN_CP and m.win_drop is not None
        ]
        ranked.sort(key=lambda im: (-(im[1].win_drop or 0.0), -(im[1].loss_cp or 0)))
        return [Moment(i, self.games[i].label(), m) for i, m in ranked[:n]]

    # ------------------------------------------------------------ aberturas
    def opening_stats(self) -> list[OpeningStats]:
        groups: dict[str, list[GameReport]] = {}
        for g in self.games:
            groups.setdefault(g.opening_family, []).append(g)
        out: list[OpeningStats] = []
        for name, games in groups.items():
            scores = [s for g in games if (s := g.score) is not None]
            variations = tuple(sorted({g.opening.name for g in games if g.opening is not None}))
            out.append(
                OpeningStats(
                    name,
                    len(games),
                    sum(scores),
                    len(scores),
                    _mean(a for g in games if (a := g.accuracy) is not None),
                    variations,
                )
            )
        out.sort(key=lambda o: (-o.games, o.name))
        return out


# ================================================================ leitura
def iter_games(text: str) -> Iterator[chess.pgn.Game]:
    stream = io.StringIO(text)
    while True:
        game = chess.pgn.read_game(stream)
        if game is None:
            return
        yield game


def read_games(text: str, max_games: int | None = None) -> list[chess.pgn.Game]:
    out: list[chess.pgn.Game] = []
    for g in iter_games(text):
        out.append(g)
        if max_games is not None and len(out) >= max_games:
            break
    return out


def scan_players(text: str, limit: int = 5000) -> tuple[int, Counter[str]]:
    """Conta partidas e quantas vezes cada nome aparece em White/Black (só cabeçalhos; rápido)."""
    stream = io.StringIO(text)
    names: Counter[str] = Counter()
    games = 0
    while games < limit:
        headers = chess.pgn.read_headers(stream)
        if headers is None:
            break
        games += 1
        for side in ("White", "Black"):
            name = (headers.get(side) or "").strip()
            if name and name != "?":
                names[name] += 1
    return games, names


# ================================================================= análise
def analyze_games(
    games: Iterable[chess.pgn.Game],
    engine: AnalysisEngine,
    player_name: str | None = None,
    player_color: chess.Color | None = None,
    time_s: float = 0.1,
    multipv: int = 2,
    cancel: CancelFlag = None,
    progress: ProgressFn | None = None,
    cache: AnalysisCache | None = None,
    book: OpeningBook | None = None,
    max_games: int | None = None,
) -> BatchReport:
    """Analisa as partidas (até ``max_games`` que tenham o jogador), na ordem recebida.

    ``progress(posições feitas, total de posições, rótulo)``; ``cancel`` interrompe entre
    posições e devolve o que já foi analisado (``cancelled=True``).
    """
    if book is None:
        book = default_book()
    cache = cache if cache is not None else AnalysisCache()
    report = BatchReport([], player_name, player_color, time_s, multipv)
    selected: list[tuple[chess.pgn.Game, chess.Color | None, int]] = []
    for n, g in enumerate(games, start=1):
        report.parse_errors.extend(f"partida {n}: {e}" for e in g.errors)
        variant = g.board().uci_variant
        if variant != "chess":  # o Stockfish padrão só analisa xadrez normal (e Chess960)
            report.parse_errors.append(f"partida {n}: variante {variant} não suportada")
            report.skipped += 1
            continue
        plies = sum(1 for _ in g.mainline_moves())
        if plies == 0:
            report.skipped += 1
            continue
        color = player_color
        if player_name:
            color = match_player(g.headers, player_name)
            if color is None:
                report.skipped += 1
                continue
        selected.append((g, color, plies))
        if max_games is not None and len(selected) >= max_games:
            break
    total = sum(p + 1 for _g, _c, p in selected)
    done = 0
    for idx, (g, color, plies) in enumerate(selected):
        if is_cancelled(cancel):
            report.cancelled = True
            break

        def step(d: int, _t: int, label: str, offset: int = done, k: int = idx) -> None:
            if progress is not None:
                progress(offset + d, total, f"Partida {k + 1}/{len(selected)}: {label}")

        rep = analyze_game(
            g,
            engine,
            player_color=color,
            time_s=time_s,
            multipv=multipv,
            cancel=cancel,
            progress=step,
            cache=cache,
            book=book,
            index=len(report.games),
        )
        done += plies + 1
        if rep.moves:
            report.games.append(rep)
        if not rep.complete:
            report.cancelled = True
            break
    return report


def analyze_pgn_text(
    text: str,
    engine: AnalysisEngine,
    player_name: str | None = None,
    player_color: chess.Color | None = None,
    time_s: float = 0.1,
    multipv: int = 2,
    cancel: CancelFlag = None,
    progress: ProgressFn | None = None,
    cache: AnalysisCache | None = None,
    book: OpeningBook | None = None,
    max_games: int | None = None,
) -> BatchReport:
    """``analyze_games`` sobre as partidas de um texto PGN (lidas sob demanda)."""
    return analyze_games(
        iter_games(text),
        engine,
        player_name=player_name,
        player_color=player_color,
        time_s=time_s,
        multipv=multipv,
        cancel=cancel,
        progress=progress,
        cache=cache,
        book=book,
        max_games=max_games,
    )


def analyze_pgn_file(
    path: str | Path,
    engine: AnalysisEngine,
    player_name: str | None = None,
    player_color: chess.Color | None = None,
    time_s: float = 0.1,
    multipv: int = 2,
    cancel: CancelFlag = None,
    progress: ProgressFn | None = None,
    cache: AnalysisCache | None = None,
    book: OpeningBook | None = None,
    max_games: int | None = None,
) -> BatchReport:
    """Como ``analyze_pgn_text``, lendo o arquivo (UTF-8; bytes inválidos viram "�")."""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return analyze_pgn_text(
        text,
        engine,
        player_name=player_name,
        player_color=player_color,
        time_s=time_s,
        multipv=multipv,
        cancel=cancel,
        progress=progress,
        cache=cache,
        book=book,
        max_games=max_games,
    )
