"""Laço de N partidas no laboratório headless (critério da spec: 100 partidas, zero lances ilegais).

Uso: python scripts/sandbox_loop.py --games 100 --out docs/benchmarks/sandbox-100
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=100)
    ap.add_argument("--out", default="benchmark-results/sandbox-loop")
    ap.add_argument("--agent-level", default=None, help="iniciante|convencional|forte|super")
    ap.add_argument("--opponent-level", default=None, help="idem; padrão: Skill Level 3 do Stockfish")
    ap.add_argument("--learn", action="store_true", help="registrar e usar o aprendizado local")
    args = ap.parse_args()
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication(sys.argv[:1])
    _ = app
    from argus.observability.benchmarks import environment_info
    from argus.observability.metrics import summarize
    from argus.sandbox.headless import run_sandbox_games

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    learning = None
    if args.learn:
        from argus.storage.learning import LearningStore

        learning = LearningStore()
    rep = run_sandbox_games(
        args.games,
        game_timeout_s=300,
        agent_level=args.agent_level,
        opponent_level=args.opponent_level,
        learning=learning,
    )
    games = [g.__dict__ for g in rep.games]
    summary = {
        "environment": environment_info(),
        "games_requested": args.games,
        "games_played": len(rep.games),
        "games_completed": sum(g.completed for g in rep.games),
        "results": {r: sum(g.result == r for g in rep.games) for r in ("1-0", "0-1", "1/2-1/2", "*")},
        "agent_results": {
            "wins": sum(
                (g.result == "1-0") == (g.agent_color == "white") and g.result in ("1-0", "0-1")
                for g in rep.games
            ),
            "draws": sum(g.result == "1/2-1/2" for g in rep.games),
        },
        "plies_total": sum(g.plies for g in rep.games),
        "agent_moves_total": sum(g.agent_moves for g in rep.games),
        "verified_agent_moves": rep.verified_moves,
        "illegal_or_failed_executions": rep.illegal_moves_sent,
        "sandbox_rejected_actions": rep.rejected_actions,
        "incidents": rep.incidents,
        "errors": rep.errors,
        "decision_ms": summarize(rep.decision_ms),
        "recognition_ms": summarize(rep.recognition_ms),
        "wall_clock_s": round(time.time() - t0, 1),
        "agent_level": args.agent_level or "melhor linha (super)",
        "opponent_level": args.opponent_level or "Stockfish Skill Level 3",
        "learning": args.learn,
        "agent_acpl_mean": (
            round(sum(a) / len(a), 1)
            if (a := [g.agent_acpl for g in rep.games if g.agent_acpl is not None])
            else None
        ),
        "method": "agente observa pixels renderizados (CallableCapture 30 FPS, 2 frames estáveis), CNN ONNX, "
        "reconciliação legal, Stockfish 50 ms/lance (MultiPV do nível), cliques sintéticos no modelo do "
        "laboratório; adversário 20 ms/lance; cores alternadas; limite 160 meios-lances (=partida 'completed' por limite)",
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "games.json").write_text(json.dumps(games, indent=2, ensure_ascii=False), encoding="utf-8")
    with (out / "games.pgn").open("w", encoding="utf-8") as f:
        for g in rep.games:
            f.write(g.pgn + "\n\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "environment"}, indent=2, ensure_ascii=False))
    ok = summary["illegal_or_failed_executions"] == 0 and summary["sandbox_rejected_actions"] == 0
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
