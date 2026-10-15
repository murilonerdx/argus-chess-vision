"""Mede o aprendizado por observação com jogadores de parâmetros CONHECIDOS.

Bots do laboratório com personalidade e força conhecidas jogam contra o Equilibrado; o ARGUS
"observa" só os lances do alvo, estuda as partidas com o Stockfish (como faria com você ou com um
adversário), ajusta o perfil com 75% das partidas e é avaliado nos 25% que não viu:

* força recuperada × força verdadeira;
* log-verossimilhança por lance e acerto do 1º palpite no conjunto de teste para o espelho
  (força + estilo), para "só a força ajustada" e para "joga a melhor linha do motor";
* os gostos aprendidos × os da personalidade verdadeira.

Uso: uv run python scripts/observation_eval.py --games 16 --out docs/benchmarks/observation
"""

from __future__ import annotations

import argparse
import io
import json
import time
from pathlib import Path

import chess
import chess.pgn

from argus.chess.observation import Decision, fit_profile, holdout_report, study_game
from argus.chess.personality import personality
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.sandbox.tournament import BotSpec, _Policy, play_bot_game

TARGETS = [("atacante", 40), ("muralha", 40), ("posicional", 65), ("equilibrado", 20)]


def parse_targets(text: str | None) -> list[tuple[str, int]]:
    """``"posicional:65,equilibrado:80"`` → [("posicional", 65), ("equilibrado", 80)]."""
    if not text:
        return TARGETS
    out = []
    for part in text.split(","):
        key, value = part.split(":")
        out.append((key.strip(), int(value)))
    return out


def run(
    games: int,
    play_time: float,
    study_time: float,
    multipv: int,
    cache: Path | None = None,
    targets: list[tuple[str, int]] | None = None,
) -> list[dict[str, object]]:
    """``cache``: pasta com as partidas (``.pgn``) e as decisões estudadas (``.jsonl``) de cada alvo;
    o que já existe é reaproveitado (dá para reestudar as mesmas partidas com outro tempo)."""
    player = StockfishClient(None, EngineOptions(threads=1, hash_mb=32))
    studier = StockfishClient(None, EngineOptions(threads=1, hash_mb=32))
    rows: list[dict[str, object]] = []
    try:
        for t_i, (pers_key, value) in enumerate(targets or TARGETS):
            target = BotSpec(pers_key, value)
            opp = BotSpec("equilibrado", value)
            per_game: list[list[Decision]] = []
            t0 = time.monotonic()
            plies = 0
            stem = f"{pers_key}-{value}-{games}-p{play_time}"
            games_file = cache / f"{stem}.pgn" if cache is not None else None
            cached = cache / f"{stem}-s{study_time}-m{multipv}.jsonl" if cache is not None else None
            boards: list[tuple[chess.Board, chess.Color]] = []
            have_decisions = cached is not None and cached.exists()
            if have_decisions:
                plies = -1  # decisões já estudadas: não precisa das partidas
            elif games_file is not None and games_file.exists():
                stream = io.StringIO(games_file.read_text(encoding="utf-8"))
                while (game := chess.pgn.read_game(stream)) is not None:
                    b = game.board()
                    for mv in game.mainline_moves():
                        b.push(mv)
                    boards.append((b, chess.WHITE if game.headers.get("Target") == "w" else chess.BLACK))
                plies = -1  # não medido nesta execução
            for g in range(games if not boards and not have_decisions else 0):
                seed = 1000 * t_i + 2 * g
                target_white = g % 2 == 0
                pw = _Policy(target if target_white else opp, None, seed, player)
                pb = _Policy(opp if target_white else target, None, seed + 1, player)
                try:
                    board, _res = play_bot_game(pw, pb, player, play_time, 160)
                finally:
                    pw.close()
                    pb.close()
                plies += len(board.move_stack)
                boards.append((board, chess.WHITE if target_white else chess.BLACK))
            if games_file is not None and plies >= 0 and boards:
                games_file.parent.mkdir(parents=True, exist_ok=True)
                texts = []
                for b, color in boards:
                    pgn = chess.pgn.Game.from_board(b)
                    pgn.headers["Target"] = "w" if color == chess.WHITE else "b"
                    texts.append(str(pgn))
                games_file.write_text("\n\n".join(texts), encoding="utf-8")
            if cached is not None and cached.exists():
                for line in cached.read_text(encoding="utf-8").splitlines():
                    per_game.append([Decision.from_json(json.dumps(d)) for d in json.loads(line)])
            else:
                for b, color in boards:
                    per_game.append(study_game(b, color, studier, study_time, multipv))
                if cached is not None:
                    cached.parent.mkdir(parents=True, exist_ok=True)
                    cached.write_text(
                        "\n".join(json.dumps([json.loads(d.to_json()) for d in gd]) for gd in per_game),
                        encoding="utf-8",
                    )
            cut = max(1, round(len(per_game) * 0.75))
            train = [d for gd in per_game[:cut] for d in gd]
            test = [d for gd in per_game[cut:] for d in gd]
            prof = fit_profile(train, target.name, cut)
            rep = holdout_report(train, test, target.name)
            true_bonus = {t.value: v for t, v in personality(pers_key).tag_bonus.items()}
            rows.append(
                {
                    "target": target.name,
                    "true_strength": value,
                    "games": games,
                    "plies": plies,
                    "train_decisions": len(train),
                    "test_decisions": len(test),
                    "seconds": round(time.monotonic() - t0, 1),
                    "fitted_strength": prof.strength if prof else None,
                    "learned_bonus": {
                        k: v for k, v in (prof.tag_bonus if prof else {}).items() if abs(v) >= 5
                    },
                    "style_prior": prof.style_prior if prof else None,
                    "true_bonus": true_bonus,
                    "acpl": round(prof.acpl, 1) if prof else None,
                    **{k: round(v, 4) for k, v in rep.items()},
                }
            )
            print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    finally:
        player.close()
        studier.close()
    return rows


def to_markdown(rows: list[dict[str, object]], args: argparse.Namespace) -> str:
    lines = [
        "# Aprendizado por observação — medição com jogadores conhecidos",
        "",
        f"Gerado por `scripts/observation_eval.py --games {args.games}` (lance dos bots {args.play_time}s, "
        f"estudo {args.study_time}s MultiPV {args.multipv}; Stockfish 16, 1 thread). Cada alvo joga contra o "
        "Equilibrado da mesma força; 75% das partidas treinam, 25% testam (por partida).",
        "",
        "| Alvo | Força real | Força ajustada | Lances treino/teste | LL/lance espelho | LL/lance só força | "
        "1º palpite espelho | 1º palpite só força | 1º palpite = melhor do motor |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['target']} | {r['true_strength']} | {r['fitted_strength']} | "
            f"{r['train_decisions']}/{r['test_decisions']} | {r.get('ll_mirror', float('nan')):.3f} | "
            f"{r.get('ll_strength_only', float('nan')):.3f} | {r.get('top1_mirror', 0):.1%} | "
            f"{r.get('top1_strength_only', 0):.1%} | {r.get('top1_engine_best', 0):.1%} |"
        )
    lines += ["", "Gostos aprendidos (cp, |valor| ≥ 5) × personalidade verdadeira:", ""]
    for r in rows:
        lines.append(
            f"* **{r['target']}** — aprendido: `{r['learned_bonus']}` · verdadeiro: `{r['true_bonus']}`"
        )
    lines += [
        "",
        "Observações: os bots têm termos que o perfil não representa (risco V/E/D do Muralha e do Atacante,",
        "trocas quando à frente), então o ajuste é deliberadamente *mal especificado*, como seria com uma",
        "pessoa. LL = log-verossimilhança média por lance (nats; maior é melhor).",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=16)
    ap.add_argument("--play-time", type=float, default=0.03)
    ap.add_argument("--study-time", type=float, default=0.05)
    ap.add_argument("--multipv", type=int, default=20)
    ap.add_argument("--out", type=Path, default=Path("docs/benchmarks/observation"))
    ap.add_argument("--targets", default=None, help='ex.: "posicional:65,equilibrado:80"')
    ap.add_argument(
        "--cache", type=Path, default=None, help="pasta para guardar/reusar as decisões estudadas"
    )
    args = ap.parse_args()
    rows = run(
        args.games, args.play_time, args.study_time, args.multipv, args.cache, parse_targets(args.targets)
    )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    (args.out / "README.md").write_text(to_markdown(rows, args), encoding="utf-8")


if __name__ == "__main__":
    main()
