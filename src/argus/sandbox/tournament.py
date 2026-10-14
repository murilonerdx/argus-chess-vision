"""Partidas bot × bot (sem visão) e torneio entre personalidades, com classificação e rating.

Cada bot = personalidade + força (0–100) ou uma rede Maia. As partidas usam a mesma política dos
bots do laboratório; o Stockfish é compartilhado (uma análise MultiPV por lance).
"""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import chess

from argus.chess.analysis import AnalysisProfile
from argus.chess.openings import OpeningBook
from argus.chess.personality import personality
from argus.chess.stockfish_client import StockfishClient
from argus.chess.strength import MovePolicy, strength_from_value
from argus.storage.progress import ProgressStore, initial_bot_rating

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class BotSpec:
    personality: str = "equilibrado"
    strength: int = 50
    maia: int | None = None  # rating Maia (1100/1500/1900) em vez de Stockfish + personalidade

    @property
    def name(self) -> str:
        if self.maia is not None:
            return f"Maia {self.maia}"
        return f"{personality(self.personality).label} {self.strength}"

    @property
    def default_rating(self) -> float:
        return float(self.maia) if self.maia is not None else initial_bot_rating(self.strength)


class _Policy:
    """Adapta MovePolicy/MaiaPolicy para o laço de partida."""

    def __init__(self, spec: BotSpec, openings: OpeningBook | None, seed: int | None) -> None:
        self.spec = spec
        self.maia_client = None
        if spec.maia is not None:
            from argus.chess.maia import MaiaClient, MaiaPolicy

            self.maia_client = MaiaClient(spec.maia)
            self.policy: object = MaiaPolicy(self.maia_client, seed=seed)
            self.multipv = 1
        else:
            pol = MovePolicy(
                strength_from_value(spec.strength),
                seed=seed,
                personality=personality(spec.personality),
                openings=openings,
                natural=True,
            )
            self.policy = pol
            self.multipv = max(1, pol.strength.multipv)

    def close(self) -> None:
        if self.maia_client is not None:
            self.maia_client.close()


def play_bot_game(
    white: _Policy,
    black: _Policy,
    client: StockfishClient,
    time_s: float = 0.05,
    max_plies: int = 200,
    stop: threading.Event | None = None,
) -> chess.Board:
    board = chess.Board()
    while not board.is_game_over(claim_draw=True) and len(board.move_stack) < max_plies:
        if stop is not None and stop.is_set():
            break
        side = white if board.turn == chess.WHITE else black
        analysis = None
        if side.spec.maia is None:
            analysis = client.analyse(board, "bot", AnalysisProfile("bot", time_s, side.multipv))
        choice = side.policy.choose(board, analysis)  # type: ignore[attr-defined]
        if choice is None:
            break
        board.push(choice.move)
    return board


@dataclass
class Standing:
    name: str
    points: float = 0.0
    games: int = 0
    wins: int = 0
    draws: int = 0
    losses: int = 0
    rating: float = 0.0


@dataclass
class TournamentResult:
    standings: list[Standing] = field(default_factory=list)
    games: list[tuple[str, str, str]] = field(default_factory=list)  # (brancas, pretas, resultado)
    cancelled: bool = False


def run_tournament(
    bots: list[BotSpec],
    client: StockfishClient,
    games_per_pair: int = 2,
    time_s: float = 0.05,
    max_plies: int = 200,
    store: ProgressStore | None = None,
    openings: OpeningBook | None = None,
    on_game: Callable[[int, int, str, str, str], None] | None = None,
    stop: threading.Event | None = None,
    seed: int = 7,
) -> TournamentResult:
    """Todos contra todos, ``games_per_pair`` partidas por par alternando as cores."""
    table = {b.name: Standing(b.name) for b in bots}
    res = TournamentResult()
    pairs = list(itertools.combinations(bots, 2))
    total = len(pairs) * games_per_pair
    done = 0
    for a, b in pairs:
        for g in range(games_per_pair):
            if stop is not None and stop.is_set():
                res.cancelled = True
                break
            seed += 1
            white_spec, black_spec = (a, b) if g % 2 == 0 else (b, a)
            pw, pb = _Policy(white_spec, openings, seed), _Policy(black_spec, openings, seed + 1000)
            try:
                board = play_bot_game(pw, pb, client, time_s, max_plies, stop)
            finally:
                pw.close()
                pb.close()
            result = board.result(claim_draw=True)
            score_w = {"1-0": 1.0, "0-1": 0.0}.get(result, 0.5)
            for spec, s in ((white_spec, score_w), (black_spec, 1 - score_w)):
                st = table[spec.name]
                st.points += s
                st.games += 1
                st.wins += s == 1.0
                st.draws += s == 0.5
                st.losses += s == 0.0
            if store is not None and result != "*":
                store.record_result(
                    white_spec.name,
                    black_spec.name,
                    score_w,
                    white_spec.default_rating,
                    black_spec.default_rating,
                )
            res.games.append((white_spec.name, black_spec.name, result))
            done += 1
            if on_game is not None:
                on_game(done, total, white_spec.name, black_spec.name, result)
    for st in table.values():
        if store is not None:
            st.rating = store.rating(st.name)[0]
    res.standings = sorted(table.values(), key=lambda s: (-s.points, -s.wins, s.name))
    return res
