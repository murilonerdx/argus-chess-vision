"""Mede bots do laboratório entre si: força contínua (0–100), personalidades e Maia.

Gera uma matriz de confronto (pontuação de A contra B) e a pontuação total de cada bot, para
ver se forças vizinhas ficam equilibradas e onde o Maia se encaixa. Não é medida de Elo.

    uv run python scripts/bot_ladder.py --values 30,45,60,75 --maia 1100,1500,1900 --games 6
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

from argus.chess.openings import default_book
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.sandbox.tournament import BotSpec, fit_ratings, run_tournament
from argus.storage.progress import ProgressStore


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--values", default="30,45,60,75")
    ap.add_argument("--personality", default="equilibrado")
    ap.add_argument("--maia", default="")
    ap.add_argument("--games", type=int, default=6, help="partidas por par (cores alternadas)")
    ap.add_argument("--time", type=float, default=0.05)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--out", type=Path, default=Path("docs/benchmarks/bots"))
    args = ap.parse_args()
    bots = [BotSpec(args.personality, int(v)) for v in args.values.split(",") if v.strip()]
    bots += [BotSpec(maia=int(r)) for r in args.maia.split(",") if r.strip()]
    client = StockfishClient(options=EngineOptions(threads=1, hash_mb=32))
    client.start()
    store = ProgressStore(Path(tempfile.mkdtemp()) / "ladder.sqlite3")
    t0 = time.perf_counter()
    res = run_tournament(
        bots,
        client,
        args.games,
        args.time,
        store=store,
        openings=default_book(),
        on_game=lambda d, n, w, b, r: print(f"[{d}/{n}] {w} × {b}: {r}", flush=True),
        seed=args.seed,
    )
    client.close()
    names = [b.name for b in bots]
    anchor = next((n for n in names if n == "Maia 1500"), None)
    elo = fit_ratings(res.games, anchor, 1500.0)
    h2h: dict[str, dict[str, float]] = {a: {b: 0.0 for b in names} for a in names}
    for white, black, result in res.games:
        sw = {"1-0": 1.0, "0-1": 0.0}.get(result, 0.5)
        h2h[white][black] += sw
        h2h[black][white] += 1 - sw
    data = {
        "games_per_pair": args.games,
        "time_per_move_s": args.time,
        "seed": args.seed,
        "engine": client.id_name,
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "standings": [
            {"bot": s.name, "points": s.points, "games": s.games, "w": s.wins, "d": s.draws, "l": s.losses}
            for s in res.standings
        ],
        "head_to_head": h2h,
        "elo_estimate": {
            "anchor": anchor or "média = 1500",
            "ratings": {n: round(r) for n, r in elo.items()},
        },
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "ladder.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    md = [
        f"# Bots do laboratório — {args.games} partidas por par, {args.time}s/lance",
        "",
        f"Motor: {client.id_name} · {data['elapsed_s']:.0f} s · seed {args.seed} · personalidade {args.personality}",
        "",
        f"Elo estimado por Bradley–Terry com âncora {anchor or 'na média = 1500'} (aproximado; poucas partidas).",
        "",
        "| Bot | Pontos | Partidas | V | E | D | % | Elo estimado |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for s in res.standings:
        md.append(
            f"| {s.name} | {s.points:g} | {s.games} | {s.wins} | {s.draws} | {s.losses} | {100 * s.points / max(1, s.games):.0f}% | {elo.get(s.name, 0):.0f} |"
        )
    md += ["", "Matriz (pontos da linha contra a coluna):", "", "| | " + " | ".join(names) + " |"]
    md.append("|---" * (len(names) + 1) + "|")
    for a in names:
        md.append(f"| {a} | " + " | ".join("—" if a == b else f"{h2h[a][b]:g}" for b in names) + " |")
    (args.out / "ladder.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
