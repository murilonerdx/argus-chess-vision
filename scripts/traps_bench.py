"""Mede a busca de chances práticas (``argus.chess.traps``): tempo no Planejador e efeito do
Armadilheiro sobre os lances escolhidos.

1. Planejador: ``practical_chances`` com os valores padrão (k=6, 8 respostas, 60 ms) em posições
   fixas — tempo, avaliações do motor, armadilhas encontradas.
2. Armadilheiro × controle: o MESMO bot (força, personalidade, modelo humano) com peso de
   armadilha 1 (Armadilheiro) e 0 (controle, que só mede). Conta em quantos lances cada um escolheu
   um lance marcado como armadilha (``is_trap``) e o ganho esperado médio do lance escolhido.
   Não é medida de força (poucas partidas).

    uv run python scripts/traps_bench.py --games 4 --strength 45
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

import chess

from argus.chess.analysis import AnalysisProfile
from argus.chess.human_model import BookModel, MaiaModel
from argus.chess.maia import available_ratings
from argus.chess.openings import default_book
from argus.chess.personality import personality
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.chess.strength import strength_from_value
from argus.chess.traps import TrapPolicy, close_model, model_for_rating, planned_evals, practical_chances
from argus.storage.progress import initial_bot_rating

POSITIONS = {
    "Armadilha do Elefante (5...exd5)": "r1bqkb1r/pppn1ppp/4pn2/3P2B1/3P4/2N5/PP2PPPP/R2QKBNR b KQkq - 0 5",
    "Italiana, 3...? (Blackburne Shilling)": "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 3 3",
    "Posição inicial": chess.STARTING_FEN,
    "Siciliana Najdorf, 6.Bg5": "rnbqkb1r/1p2pppp/p2p1n2/6B1/3NP3/2N5/PPP2PPP/R2QKB1R b KQkq - 1 6",
    "Meio-jogo (Gambito da Dama Recusado)": "r2q1rk1/pp1nbppp/2p1pn2/3p4/2PP4/2NBPN2/PP3PPP/R2Q1RK1 w - - 0 10",
}


class _Counting:
    """Conta as chamadas ao motor."""

    def __init__(self, client: StockfishClient) -> None:
        self.client = client
        self.calls = 0

    def analyse(self, board, position_id, profile):  # type: ignore[no-untyped-def]
        self.calls += 1
        return self.client.analyse(board, position_id, profile)


def bench_planner(client: StockfishClient, rating: int | None) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    model = MaiaModel(rating) if rating is not None else BookModel(default_book())
    try:
        for name, fen in POSITIONS.items():
            board = chess.Board(fen)
            counting = _Counting(client)
            model.reply_distribution(board)  # aquece o lc0 fora da medição
            t0 = time.perf_counter()
            infos = practical_chances(board, counting, model)
            dt = time.perf_counter() - t0
            top = infos[0] if infos else None
            rows.append(
                {
                    "posição": name,
                    "s": round(dt, 2),
                    "avaliações": counting.calls,
                    "teto": planned_evals(6, 8),
                    "candidatos": len(infos),
                    "armadilhas": [i.san for i in infos if i.is_trap],
                    "melhor prático": top.san if top else None,
                    "p_erro": round(top.p_error, 2) if top else None,
                    "ganho": round(top.gain_cp) if top else None,
                }
            )
    finally:
        close_model(model)
    return rows


def play(white: TrapPolicy, black: TrapPolicy, client: StockfishClient, time_s: float, max_plies: int):
    board = chess.Board()
    stats = {id(white): [], id(black): []}  # (segundos, armadilha?, ganho do escolhido)
    while not board.is_game_over(claim_draw=True) and len(board.move_stack) < max_plies:
        pol = white if board.turn == chess.WHITE else black
        analysis = client.analyse(board, "bench", AnalysisProfile("bench", time_s, pol.strength.multipv))
        t0 = time.perf_counter()
        choice = pol.choose(board, analysis)
        dt = time.perf_counter() - t0
        if choice is None:
            break
        picked = next((i for i in pol.last_traps if i.move_uci == choice.move.uci()), None)
        if pol.last_traps:
            stats[id(pol)].append((dt, bool(picked and picked.is_trap), picked.gain_cp if picked else 0.0))
        board.push(choice.move)
    return board.result(claim_draw=True), stats[id(white)], stats[id(black)]


def bench_bots(client: StockfishClient, games: int, value: int, time_s: float, max_plies: int):
    strength = strength_from_value(value)
    rating = initial_bot_rating(value)
    acc: dict[str, list[tuple[float, bool, float]]] = {"armadilheiro": [], "controle": []}
    results = []
    for g in range(games):
        pols = {}
        for key, weight in (("armadilheiro", 1.0), ("controle", 0.0)):
            pols[key] = TrapPolicy(
                strength,
                seed=100 + 2 * g + (key == "controle"),
                personality=personality("armadilheiro"),
                openings=default_book(),
                natural=True,
                engine=client,
                human_model=model_for_rating(rating),
                trap_weight=weight,
            )
        white, black = ("armadilheiro", "controle") if g % 2 == 0 else ("controle", "armadilheiro")
        try:
            res, sw, sb = play(pols[white], pols[black], client, time_s, max_plies)
        finally:
            for p in pols.values():
                p.close()
        acc[white] += sw
        acc[black] += sb
        results.append((white, black, res))
        print(f"partida {g + 1}/{games}: {white} × {black} {res}", flush=True)
    summary = {}
    for key, rows in acc.items():
        times = sorted(r[0] for r in rows)
        summary[key] = {
            "lances com busca": len(rows),
            "lances-armadilha escolhidos": sum(r[1] for r in rows),
            "taxa": round(sum(r[1] for r in rows) / max(1, len(rows)), 3),
            "ganho esperado médio (cp)": round(statistics.fmean(r[2] for r in rows), 1) if rows else 0,
            "tempo mediano (s)": round(statistics.median(times), 3) if times else 0,
            "tempo p90 (s)": round(times[int(0.9 * (len(times) - 1))], 3) if times else 0,
        }
    return summary, results


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=4)
    ap.add_argument("--strength", type=int, default=45)
    ap.add_argument("--time", type=float, default=0.03, help="tempo da análise principal por lance")
    ap.add_argument("--max-plies", type=int, default=80)
    ap.add_argument("--out", type=Path, default=Path("docs/benchmarks/traps"))
    args = ap.parse_args()
    client = StockfishClient(options=EngineOptions(threads=1, hash_mb=32))
    client.start()
    rating = 1500 if 1500 in available_ratings() else None
    try:
        planner = bench_planner(client, rating)
        for row in planner:
            print(row, flush=True)
        bots, games = bench_bots(client, args.games, args.strength, args.time, args.max_plies)
    finally:
        client.close()
    data = {
        "motor": client.id_name,
        "modelo do Planejador": f"Maia {rating}" if rating else "livro de aberturas",
        "planejador": planner,
        "bots": bots,
        "partidas": games,
        "força": args.strength,
        "tempo por lance (s)": args.time,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "traps.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(bots, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
