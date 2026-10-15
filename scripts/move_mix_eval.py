"""Mede a mistura de lances: quanto custa em força, quanta variedade dá e se o aprendido cresce.

Um bot com mistura (força F, pesos muito bons/aprendidos/razoáveis) joga contra o MESMO bot sem
mistura, alternando as cores, com uma experiência (``LearningStore``) que começa vazia e é
alimentada a cada partida — como no laboratório (posição exata + estrutura de peões; ``--no-structure``
desliga a estrutura para comparar). Relata: placar do bot com mistura, aberturas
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
    games: int,
    strength: int,
    mix: MoveMix,
    play_time: float,
    opp_strength: int | None = None,
    structure: bool = True,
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
            learned = LearnedMoves(None, store.move_stats, store.struct_move_stats if structure else None)
            mixer = MixPolicy(level, mix, learned, seed=100 + g, natural=True)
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
            store.record_game(board, chess.WHITE, f"mistura-{strength}", f"normal-{strength}", result=result)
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
        "structure_learning": structure,
        "mix_score_pct": round(100 * score / games, 1),
        "distinct_openings_6ply": {k: len(v) for k, v in openings.items()},
        "sources_by_quarter": blocks,
        "avg_loss_by_source_cp": {k: round(sum(v) / len(v), 1) if v else None for k, v in losses.items()},
        "seconds": round(time.monotonic() - t0, 1),
    }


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
    ap.add_argument("--no-structure", action="store_true", help="sem a experiência por estrutura de peões")
    args = ap.parse_args()
    vg, le, re_ = (float(x) for x in args.mix.split(","))
    res = run(
        args.games,
        args.strength,
        MoveMix(vg, le, re_),
        args.play_time,
        args.opp_strength,
        not args.no_structure,
    )
    print(json.dumps(res, ensure_ascii=False))
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        opp = args.strength if args.opp_strength is None else args.opp_strength
        tag = "-sem-estrutura" if args.no_structure else ""
        name = f"mix-{args.strength}-{args.mix.replace(',', '-')}-vs{opp}-g{args.games}{tag}.json"
        (args.out / name).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
