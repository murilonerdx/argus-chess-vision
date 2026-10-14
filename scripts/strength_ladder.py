"""Mede os níveis do laboratório entre si (round-robin motor × motor, sem visão).

Cada par de níveis joga ``--games`` partidas alternando as cores; registra placar e a perda
média por lance (em relação à melhor linha MultiPV vista pelo próprio jogador). Serve para
verificar que os níveis ficam de fato ordenados — não é uma medida de Elo.

    uv run python scripts/strength_ladder.py --games 10 --time 0.05 --out docs/benchmarks/strength
"""

from __future__ import annotations

import argparse
import itertools
import json
import time
from pathlib import Path

import chess

from argus.chess.analysis import AnalysisProfile
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.chess.strength import LEVELS, MovePolicy


def play_game(
    white: MovePolicy, black: MovePolicy, client: StockfishClient, time_s: float, max_plies: int
) -> tuple[str, dict[chess.Color, list[int]]]:
    board = chess.Board()
    losses: dict[chess.Color, list[int]] = {chess.WHITE: [], chess.BLACK: []}
    while not board.is_game_over(claim_draw=True) and len(board.move_stack) < max_plies:
        policy = white if board.turn == chess.WHITE else black
        profile = AnalysisProfile("ladder", time_s, max(1, policy.strength.multipv))
        analysis = client.analyse(board, "ladder", profile)
        choice = policy.choose(board, analysis)
        if choice is None:
            raise RuntimeError(f"sem lance em {board.fen()}")
        losses[board.turn].append(min(1000, choice.loss_cp))
        board.push(choice.move)
    return board.result(claim_draw=True), losses


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=10, help="partidas por par de níveis")
    ap.add_argument("--time", type=float, default=0.05, help="segundos por lance")
    ap.add_argument("--max-plies", type=int, default=200)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--levels", default=",".join(LEVELS))
    ap.add_argument("--out", type=Path, default=Path("docs/benchmarks/strength"))
    args = ap.parse_args()
    keys = [k.strip() for k in args.levels.split(",") if k.strip()]
    client = StockfishClient(options=EngineOptions(threads=1, hash_mb=32))
    client.start()
    table: dict[str, dict[str, float]] = {
        k: {"points": 0.0, "games": 0, "loss_sum": 0, "moves": 0} for k in keys
    }
    pairs = []
    t0 = time.perf_counter()
    seed = args.seed
    for a, b in itertools.combinations(keys, 2):
        pa = {"a_pts": 0.0, "b_pts": 0.0, "draws": 0, "unfinished": 0}
        for g in range(args.games):
            seed += 1
            a_white = g % 2 == 0
            pol_a = MovePolicy(LEVELS[a], seed=seed)
            pol_b = MovePolicy(LEVELS[b], seed=seed + 100_000)
            white, black = (pol_a, pol_b) if a_white else (pol_b, pol_a)
            result, losses = play_game(white, black, client, args.time, args.max_plies)
            a_color = chess.WHITE if a_white else chess.BLACK
            if result == "*":
                pa["unfinished"] += 1
                sa = 0.5
            elif result == "1/2-1/2":
                pa["draws"] += 1
                sa = 0.5
            else:
                sa = 1.0 if (result == "1-0") == a_white else 0.0
            pa["a_pts"] += sa
            pa["b_pts"] += 1 - sa
            for key, color in ((a, a_color), (b, not a_color)):
                table[key]["points"] += sa if key == a else 1 - sa
                table[key]["games"] += 1
                table[key]["loss_sum"] += sum(losses[color])
                table[key]["moves"] += len(losses[color])
            print(f"{a} × {b} #{g + 1}: {result} ({'A' if a_white else 'B'} de brancas)", flush=True)
        pairs.append({"a": a, "b": b, **pa, "games": args.games})
    client.close()
    elapsed = time.perf_counter() - t0
    summary = {
        k: {
            "games": int(v["games"]),
            "score_pct": round(100 * v["points"] / v["games"], 1) if v["games"] else None,
            "avg_loss_cp": round(v["loss_sum"] / v["moves"], 1) if v["moves"] else None,
        }
        for k, v in table.items()
    }
    data = {
        "games_per_pair": args.games,
        "time_per_move_s": args.time,
        "max_plies": args.max_plies,
        "seed": args.seed,
        "engine": client.id_name,
        "elapsed_s": round(elapsed, 1),
        "pairs": pairs,
        "levels": summary,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "ladder.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    md = [
        f"# Níveis do laboratório — round-robin ({args.games} partidas por par, {args.time}s/lance)",
        "",
        f"Motor: {client.id_name} · {elapsed:.0f} s · seed {args.seed} · limite {args.max_plies} meios-lances",
        "",
        "| Nível | Partidas | Pontuação | Perda média por lance (cp, vs. a melhor linha MultiPV do próprio jogador) |",
        "|---|---|---|---|",
    ]
    for k, v in summary.items():
        md.append(f"| {LEVELS[k].label} | {v['games']} | {v['score_pct']}% | {v['avg_loss_cp']} |")
    md += ["", "| A × B | A | B | empates | sem resultado |", "|---|---|---|---|---|"]
    for p in pairs:
        md.append(
            f"| {LEVELS[p['a']].label} × {LEVELS[p['b']].label} | {p['a_pts']} "
            f"| {p['b_pts']} | {p['draws']} | {p['unfinished']} |"
        )
    (args.out / "ladder.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
