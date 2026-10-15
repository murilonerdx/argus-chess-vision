"""Mede a mistura de lances: quanto custa em força, quanta variedade dá e se o aprendido cresce.

Um bot com mistura (força F, pesos muito bons/aprendidos/razoáveis) joga contra o MESMO bot sem
mistura, alternando as cores, com uma experiência (``LearningStore``) que começa vazia e é
alimentada a cada partida — como no laboratório. Relata: placar do bot com mistura, aberturas
diferentes (6 primeiros meios-lances) de cada lado, fonte dos lances por bloco de partidas
(o "aprendido" deve crescer conforme a experiência acumula) e a perda média dos lances de cada fonte.

Uso: uv run python scripts/move_mix_eval.py --games 24 --strength 60 --out docs/benchmarks/move_mix
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import chess

from argus.chess.move_mix import LearnedMoves, MixPolicy, MoveMix, Source
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.chess.strength import MovePolicy, strength_from_value
from argus.sandbox.tournament import BotSpec, play_bot_game
from argus.storage.learning import LearningStore


@dataclass
class _Side:
    spec: BotSpec
    policy: MovePolicy
    multipv: int


def run(
    games: int, strength: int, mix: MoveMix, play_time: float, opp_strength: int | None = None
) -> dict[str, object]:
    engine = StockfishClient(None, EngineOptions(threads=1, hash_mb=32))
    tmp = Path(tempfile.mkdtemp(prefix="argus-mix-"))
    store = LearningStore(tmp / "lab.sqlite3")
    level = strength_from_value(strength)
    opp_level = strength_from_value(strength if opp_strength is None else opp_strength)
    score = 0.0
    openings: dict[str, set[str]] = {"mistura": set(), "normal": set()}
    blocks: list[dict[str, int]] = []
    losses: dict[str, list[int]] = {s.value: [] for s in Source}
    t0 = time.monotonic()
    try:
        for g in range(games):
            mixer = MixPolicy(level, mix, LearnedMoves(None, store.move_stats), seed=100 + g, natural=True)
            plain = MovePolicy(opp_level, seed=500 + g, natural=True)
            mix_white = g % 2 == 0
            a = _Side(BotSpec("equilibrado", strength), mixer, mixer.strength.multipv)
            b = _Side(BotSpec("equilibrado", strength), plain, max(1, opp_level.multipv))
            white, black = (a, b) if mix_white else (b, a)
            board, result = play_bot_game(white, black, engine, play_time, 160)  # type: ignore[arg-type]
            s_white = {"1-0": 1.0, "0-1": 0.0}.get(result, 0.5)
            score += s_white if mix_white else 1.0 - s_white
            head = " ".join(m.uci() for m in board.move_stack[:6])
            openings["mistura" if mix_white else "normal"].add(head)
            block = g * 4 // games
            while len(blocks) <= block:
                blocks.append({s.value: 0 for s in Source})
            for s, n in mixer.counts.items():
                blocks[block][s.value] += n
            # partidas adjudicadas não têm "outcome" no tabuleiro: grava com o resultado declarado
            if board.outcome(claim_draw=True) is None and result in ("1-0", "0-1", "1/2-1/2"):
                _record_adjudicated(store, board, result)
            else:
                store.record_game(board, chess.WHITE, f"mistura-{strength}", f"normal-{strength}")
            for src, vals in mixer.losses.items():
                losses[src.value] += vals
    finally:
        engine.close()
    return {
        "games": games,
        "strength": strength,
        "opp_strength": strength if opp_strength is None else opp_strength,
        "mix": mix.to_dict(),
        "play_time_s": play_time,
        "mix_score_pct": round(100 * score / games, 1),
        "distinct_openings_6ply": {k: len(v) for k, v in openings.items()},
        "sources_by_quarter": blocks,
        "avg_loss_by_source_cp": {k: round(sum(v) / len(v), 1) if v else None for k, v in losses.items()},
        "seconds": round(time.monotonic() - t0, 1),
    }


def _record_adjudicated(store: LearningStore, board: chess.Board, result: str) -> None:
    """Mesmo registro do ``LearningStore`` para partidas encerradas por adjudicação."""
    import sqlite3

    replay = board.root()
    rows = []
    for mv in board.move_stack[: store.max_plies]:
        mover = replay.turn
        if result == "1/2-1/2":
            w, d, lo = 0, 1, 0
        elif (result == "1-0") == (mover == chess.WHITE):
            w, d, lo = 1, 0, 0
        else:
            w, d, lo = 0, 0, 1
        rows.append((replay.epd(), mv.uci(), w, d, lo))
        replay.push(mv)
    with sqlite3.connect(store.path) as con:
        con.executemany(
            "INSERT INTO lab_moves (position_key, move_uci, wins, draws, losses) VALUES (?,?,?,?,?) "
            "ON CONFLICT(position_key, move_uci) DO UPDATE SET wins = wins + excluded.wins, "
            "draws = draws + excluded.draws, losses = losses + excluded.losses",
            rows,
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=24)
    ap.add_argument("--strength", type=int, default=60)
    ap.add_argument("--mix", default="50,30,20", help="muito bons,aprendidos,razoáveis")
    ap.add_argument("--play-time", type=float, default=0.03)
    ap.add_argument(
        "--opp-strength", type=int, default=None, help="força do bot sem mistura (padrão: a mesma)"
    )
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    vg, le, re_ = (float(x) for x in args.mix.split(","))
    res = run(args.games, args.strength, MoveMix(vg, le, re_), args.play_time, args.opp_strength)
    print(json.dumps(res, ensure_ascii=False))
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        opp = args.strength if args.opp_strength is None else args.opp_strength
        name = f"mix-{args.strength}-{args.mix.replace(',', '-')}-vs{opp}-g{args.games}.json"
        (args.out / name).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
