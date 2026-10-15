"""Partidas bot × bot (sem visão) e torneio entre personalidades, com classificação e rating.

Cada bot = personalidade + força (0–100), uma rede Maia ou um espelho aprendido por observação
(``espelho:<jogador>``, força do perfil). As partidas usam a mesma política dos
bots do laboratório; o Stockfish é compartilhado (uma análise MultiPV por lance; o Armadilheiro faz
também a sua busca curta de chances práticas com ele).
"""

from __future__ import annotations

import itertools
import logging
import math
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import chess

from argus.chess.analysis import AnalysisProfile
from argus.chess.observation import mirror_player
from argus.chess.openings import OpeningBook
from argus.chess.personality import personality
from argus.chess.stockfish_client import StockfishClient
from argus.chess.strength import MovePolicy, line_value, strength_from_value
from argus.chess.traps import TrapEngine, TrapPolicy, model_for_rating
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
        if (player := mirror_player(self.personality)) is not None:
            return f"Espelho: {player}"  # a força vem do perfil aprendido
        return f"{personality(self.personality).label} {self.strength}"

    @property
    def default_rating(self) -> float:
        if self.maia is not None:
            return float(self.maia)
        if (player := mirror_player(self.personality)) is not None:
            from argus.storage.observation_store import ObservationStore

            prof = ObservationStore().profile(player)
            return prof.rating if prof is not None else initial_bot_rating(self.strength)
        return initial_bot_rating(self.strength)


class _Policy:
    """Adapta MovePolicy/MaiaPolicy/TrapPolicy para o laço de partida.

    ``engine``: o motor compartilhado do torneio — o Armadilheiro o usa (na mesma thread, entre as
    análises do lance) para as chances práticas.
    """

    def __init__(
        self, spec: BotSpec, openings: OpeningBook | None, seed: int | None, engine: TrapEngine | None = None
    ) -> None:
        self.spec = spec
        self.maia_client = None
        self.trap_policy: TrapPolicy | None = None
        if spec.maia is not None:
            from argus.chess.maia import MaiaClient, MaiaPolicy

            self.maia_client = MaiaClient(spec.maia)
            self.policy: object = MaiaPolicy(self.maia_client, seed=seed)
            self.multipv = 1
        elif mirror_player(spec.personality) is not None:
            from argus.sandbox.bots import make_policy

            mirror: MovePolicy = make_policy(
                "custom", spec.strength, spec.personality, natural=True, seed=seed
            )
            self.policy = mirror
            self.multipv = max(1, mirror.strength.multipv)
        else:
            pers = personality(spec.personality)
            strength = strength_from_value(spec.strength)
            if pers.trap_weight > 0:
                # sem relógio no torneio: orçamento curto fixo (``traps.trap_budget(None)``)
                self.trap_policy = TrapPolicy(
                    strength,
                    seed=seed,
                    personality=pers,
                    openings=openings,
                    natural=True,
                    engine=engine,
                    human_model=model_for_rating(spec.default_rating),
                )
                pol: MovePolicy = self.trap_policy
            else:
                pol = MovePolicy(strength, seed=seed, personality=pers, openings=openings, natural=True)
            self.policy = pol
            self.multipv = max(1, pol.strength.multipv)

    def close(self) -> None:
        if self.maia_client is not None:
            self.maia_client.close()
        if self.trap_policy is not None:
            self.trap_policy.close()


ADJ_WIN_CP = 700  # adjudicação (como em torneios de motores): vantagem decisiva…
ADJ_WIN_PLIES = 6  # …por 6 lances analisados seguidos
ADJ_DRAW_CP = 20  # empate: avaliação perto de zero…
ADJ_DRAW_PLIES = 12  # …por 12 lances analisados seguidos…
ADJ_DRAW_AFTER = 80  # …depois do lance 40


def play_bot_game(
    white: _Policy,
    black: _Policy,
    client: StockfishClient,
    time_s: float = 0.05,
    max_plies: int = 200,
    stop: threading.Event | None = None,
    adjudicate: bool = True,
) -> tuple[chess.Board, str]:
    """Joga uma partida e devolve (tabuleiro, resultado). Com ``adjudicate`` a partida termina
    cedo quando a avaliação do Stockfish fica decisiva (ou morta no empate) por vários lances."""
    board = chess.Board()
    win_streak = draw_streak = 0
    last_sign = 0
    while not board.is_game_over(claim_draw=True) and len(board.move_stack) < max_plies:
        if stop is not None and stop.is_set():
            return board, "*"
        side = white if board.turn == chess.WHITE else black
        analysis = None
        if side.spec.maia is None:
            analysis = client.analyse(board, "bot", AnalysisProfile("bot", time_s, side.multipv))
            if adjudicate and analysis.lines:
                cp = line_value(analysis.lines[0], chess.WHITE)
                if cp is not None:
                    sign = 1 if cp > 0 else -1
                    win_streak = (
                        win_streak + 1
                        if abs(cp) >= ADJ_WIN_CP and sign == last_sign
                        else (1 if abs(cp) >= ADJ_WIN_CP else 0)
                    )
                    last_sign = sign
                    draw_streak = draw_streak + 1 if abs(cp) <= ADJ_DRAW_CP else 0
                    if win_streak >= ADJ_WIN_PLIES:
                        return board, "1-0" if sign > 0 else "0-1"
                    if draw_streak >= ADJ_DRAW_PLIES and len(board.move_stack) >= ADJ_DRAW_AFTER:
                        return board, "1/2-1/2"
        choice = side.policy.choose(board, analysis)  # type: ignore[attr-defined]
        if choice is None:
            break
        board.push(choice.move)
    return board, board.result(claim_draw=True)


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
            pw = _Policy(white_spec, openings, seed, client)
            pb = _Policy(black_spec, openings, seed + 1000, client)
            try:
                _board, result = play_bot_game(pw, pb, client, time_s, max_plies, stop)
            finally:
                pw.close()
                pb.close()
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


def fit_ratings(
    games: list[tuple[str, str, str]],
    anchor: str | None = None,
    anchor_rating: float = 1500.0,
    iters: int = 2000,
) -> dict[str, float]:
    """Ratings Elo por máxima verossimilhança (Bradley–Terry) a partir de (brancas, pretas, resultado).

    Empates contam meio ponto; um prior fraco (1 empate virtual contra a média) evita infinitos
    quando alguém vence tudo. ``anchor`` fixa a escala (ex.: "Maia 1500" = 1500).
    """
    names = sorted({w for w, _, _ in games} | {b for _, b, _ in games})
    if not names:
        return {}
    idx = {n: i for i, n in enumerate(names)}
    score = [0.0] * len(names)
    pairs: dict[tuple[int, int], int] = {}
    for w, b, r in games:
        sw = {"1-0": 1.0, "0-1": 0.0, "1/2-1/2": 0.5}.get(r)
        if sw is None:
            continue
        i, j = idx[w], idx[b]
        score[i] += sw
        score[j] += 1 - sw
        key = (min(i, j), max(i, j))
        pairs[key] = pairs.get(key, 0) + 1
    gamma = [1.0] * len(names)
    for _ in range(iters):  # algoritmo MM de Hunter (2004) com prior de 1 empate contra "média"
        new = []
        for i in range(len(names)):
            den = 2.0 / (gamma[i] + 1.0)  # prior: 1 jogo contra oponente de força 1, meio ponto
            for (pa, pb), n in pairs.items():
                if i in (pa, pb):
                    o = pb if i == pa else pa
                    den += n / (gamma[i] + gamma[o])
            new.append((score[i] + 1.0) / den)
        mean = sum(math.log(g) for g in new) / len(new)
        gamma = [g / math.exp(mean) for g in new]
    ratings = {n: 400.0 * math.log10(gamma[idx[n]]) for n in names}
    shift = anchor_rating - ratings[anchor] if anchor in ratings else 1500.0
    return {n: r + shift for n, r in ratings.items()}
