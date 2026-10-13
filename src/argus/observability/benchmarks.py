"""Benchmarks reproduzíveis (CPU-only): reconhecimento, captura, motor e laço de partidas.

Uso:
    python -m argus.observability.benchmarks --suite all --out docs/benchmarks/latest

Os relatórios incluem hardware, versões, nº de amostras, p50/p95/p99 e método. Nada aqui
é estimado: todos os números vêm de execuções reais na máquina que roda o comando.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import random
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import chess
import numpy as np

from argus.chess.fen import placement_to_labels
from argus.domain.types import PIECE_LABELS, BoardCorners, Orientation
from argus.observability.metrics import summarize


def environment_info() -> dict[str, Any]:
    import cv2
    import onnxruntime
    import psutil

    try:
        import PySide6

        qt = PySide6.__version__
    except Exception:
        qt = "?"
    return {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "cpu": platform.processor() or platform.machine(),
        "logical_cpus": os.cpu_count(),
        "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
        "onnxruntime": onnxruntime.__version__,
        "opencv": cv2.__version__,
        "python_chess": chess.__version__,
        "numpy": np.__version__,
        "pyside6": qt,
    }


def random_position(rng: random.Random, max_plies: int = 90) -> chess.Board:
    b = chess.Board()
    for _ in range(rng.randint(0, max_plies)):
        moves = list(b.legal_moves)
        if not moves:
            break
        b.push(rng.choice(moves))
    return b


@dataclass
class RecognitionCase:
    backend: str
    theme: str
    size: int
    calibrated_on: str
    boards: int = 0
    cells_wrong: int = 0
    exact: int = 0
    reliable_but_wrong: int = 0  # leituras marcadas confiáveis com erro (pior caso)
    rejected: int = 0  # leituras marcadas NÃO confiáveis
    times_ms: list[float] = field(default_factory=list)
    min_conf: list[float] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)

    def row(self) -> dict[str, Any]:
        t = summarize(self.times_ms)
        cells = max(1, self.boards * 64)
        return {
            "backend": self.backend,
            "theme": self.theme,
            "size_px": self.size,
            "calibrated_on": self.calibrated_on,
            "boards": self.boards,
            "cell_accuracy": round(1 - self.cells_wrong / cells, 5),
            "exact_board_rate": round(self.exact / max(1, self.boards), 4),
            "reliable_but_wrong": self.reliable_but_wrong,
            "rejected_unreliable": self.rejected,
            "ms_p50": round(t["p50"], 2),
            "ms_p95": round(t["p95"], 2),
            "ms_p99": round(t["p99"], 2),
            "min_conf_p05": round(float(np.percentile(self.min_conf, 5)) if self.min_conf else 0.0, 3),
        }


def bench_recognition(
    boards_per_case: int = 40,
    themes: tuple[str, ...] = ("brown", "green", "blue", "slate"),
    sizes: tuple[int, ...] = (256, 400, 640),
    seed: int = 7,
    margin: int = 20,
) -> list[RecognitionCase]:
    """CNN ONNX vs. templates (calibrados na posição inicial do MESMO tema e do tema 'brown')."""
    from argus.sandbox.render import render_board_rgb
    from argus.vision.grid import rgb_to_gray
    from argus.vision.onnx_classifier import OnnxTileClassifier
    from argus.vision.recognizer import BoardRecognizer
    from argus.vision.templates import TemplateMatchClassifier

    onnx = BoardRecognizer(OnnxTileClassifier())
    cases: list[RecognitionCase] = []
    for size in sizes:
        corners = BoardCorners(margin, margin, margin + size, margin + size)
        start = chess.Board()
        brown_tm = TemplateMatchClassifier()
        brown_img = render_board_rgb(start, size, Orientation.WHITE_BOTTOM, "brown", margin=margin)
        brown_tm.calibrate(rgb_to_gray(brown_img), corners, "".join(placement_to_labels(start.board_fen())))
        for theme in themes:
            same_tm = TemplateMatchClassifier()
            img0 = render_board_rgb(start, size, Orientation.WHITE_BOTTOM, theme, margin=margin)
            same_tm.calibrate(rgb_to_gray(img0), corners, "".join(placement_to_labels(start.board_fen())))
            backends = [
                ("onnx-cnn", onnx, "-"),
                ("templates", BoardRecognizer(same_tm), theme),
            ]
            if theme != "brown":
                backends.append(("templates", BoardRecognizer(brown_tm), "brown"))
            rng = random.Random(f"{seed}-{size}-{theme}")
            samples = []
            for i in range(boards_per_case):
                b = random_position(rng)
                orient = Orientation.WHITE_BOTTOM if i % 2 == 0 else Orientation.BLACK_BOTTOM
                hl = (rng.randrange(64), rng.randrange(64)) if i % 3 else ()
                img = render_board_rgb(
                    b, size, orient, theme, margin=margin, highlights=hl, coordinates=i % 4 == 0
                )
                samples.append((b, orient, img))
            for name, rec, cal in backends:
                case = RecognitionCase(name, theme, size, cal)
                for b, orient, img in samples:
                    t0 = time.perf_counter()
                    obs = rec.observe(img, 0, corners, orient)
                    case.times_ms.append((time.perf_counter() - t0) * 1000)
                    assert obs is not None and obs.probs is not None
                    got = [PIECE_LABELS[i] for i in obs.probs.argmax(axis=1)]
                    exp = placement_to_labels(b.board_fen())
                    wrong = [i for i in range(64) if got[i] != exp[i]]
                    case.boards += 1
                    case.cells_wrong += len(wrong)
                    case.exact += not wrong
                    case.min_conf.append(obs.confidence)
                    if obs.reliable and wrong:
                        case.reliable_but_wrong += 1
                    if not obs.reliable:
                        case.rejected += 1
                    if wrong and len(case.failures) < 5:
                        case.failures.append(
                            {
                                "fen": b.board_fen(),
                                "orientation": str(orient),
                                "wrong_squares": [
                                    chess.SQUARE_NAMES[i] + f":{exp[i]}->{got[i]}" for i in wrong[:8]
                                ],
                            }
                        )
                cases.append(case)
    return cases


FENSHOT_COMMIT = "204f4ae8603530b1c32eaafdf77f4af20a8a9af9"


def bench_fenshot_fixtures(fixture_dir: Path) -> list[dict[str, Any]]:
    """Pipeline completo (detecção + CNN) nas capturas reais do fenshot, se baixadas."""
    import cv2

    from argus.chess.fen import flip_placement
    from argus.vision.onnx_classifier import OnnxTileClassifier
    from argus.vision.recognizer import BoardRecognizer

    manifest = fixture_dir / "testset-manifest.json"
    if not manifest.is_file():
        return []
    spec = json.loads(manifest.read_text(encoding="utf-8"))
    rec = BoardRecognizer(OnnxTileClassifier())
    rows = []
    for name, s in spec.items():
        bgr = cv2.imread(str(fixture_dir / name))
        if bgr is None:
            rows.append({"fixture": name, "ok": False, "error": "não foi possível ler"})
            continue
        t0 = time.perf_counter()
        obs = rec.observe(np.ascontiguousarray(bgr[:, :, ::-1]))
        ms = (time.perf_counter() - t0) * 1000
        got = obs.raw_piece_placement if obs else None
        ok = got == s["fen"] if s["expect"] == "match" else (obs is None or not obs.reliable)
        rows.append(
            {
                "fixture": name,
                "expect": s["expect"],
                "ok": ok,
                "ms_total_with_detection": round(ms, 1),
                "min_conf": round(obs.confidence, 3) if obs else None,
                "orientation_detected": str(obs.orientation) if obs else None,
                "orientation_expected": s["orientation"],
                "flipped_check": flip_placement(got) if got else None,
            }
        )
    return rows


def bench_engine(
    times: tuple[float, ...] = (0.1, 0.45, 2.0), positions: int = 6, seed: int = 3
) -> list[dict[str, Any]]:
    from argus.chess.analysis import AnalysisProfile
    from argus.chess.stockfish_client import EngineOptions, StockfishClient

    rng = random.Random(seed)
    boards = [random_position(rng, 40) for _ in range(positions)]
    boards = [b for b in boards if not b.is_game_over()]
    rows = []
    with StockfishClient(options=EngineOptions(threads=2, hash_mb=64)) as sf:
        sf.analyse(chess.Board(), "warmup", AnalysisProfile("w", 0.1, 1))
        for t in times:
            lat, depth, nps = [], [], []
            for i, b in enumerate(boards):
                a = sf.analyse(b, f"p{i}", AnalysisProfile(f"{t}s", t, 3))
                lat.append(a.time_ms)
                depth.append(a.depth)
                nps.append(a.nps)
            s = summarize(lat)
            rows.append(
                {
                    "engine": sf.id_name,
                    "budget_s": t,
                    "multipv": 3,
                    "positions": len(boards),
                    "ms_p50": round(s["p50"], 1),
                    "ms_p95": round(s["p95"], 1),
                    "depth_mean": round(float(np.mean(depth)), 1),
                    "nps_mean": int(np.mean(nps)),
                }
            )
    return rows


def bench_capture(
    backend: str, width: int, height: int, frames: int = 120, fps: float = 1000.0
) -> dict[str, Any]:
    """Captura real de uma região do monitor principal (requer display)."""
    from argus.capture.factory import create_capture
    from argus.capture.monitors import list_monitors
    from argus.domain.types import Region

    mons = list_monitors()
    if not mons:
        return {"backend": backend, "error": "nenhum monitor"}
    m = next((x for x in mons if x.primary), mons[0])
    region = Region(
        m.monitor_id, m.left + 10, m.top + 10, min(width, m.width - 20), min(height, m.height - 20)
    )
    cap = create_capture(backend, region, fps)
    cap.start()
    got = 0
    t0 = time.perf_counter()
    try:
        while got < frames and time.perf_counter() - t0 < 30:
            if cap.get_frame(timeout=1.0) is not None:
                got += 1
        elapsed = time.perf_counter() - t0
        met = cap.get_metrics()
    finally:
        cap.stop()
    return {
        "backend": cap.name,
        "region": f"{region.width}x{region.height}",
        "frames": got,
        "delivered_fps": round(got / elapsed, 1),
        "capture_ms_p50": round(met.capture_ms_p50, 2),
        "capture_ms_p95": round(met.capture_ms_p95, 2),
        "errors": met.errors,
    }


def bench_sandbox(games: int) -> dict[str, Any]:
    from argus.sandbox.headless import run_sandbox_games

    t0 = time.perf_counter()
    rep = run_sandbox_games(games)
    return {
        "games": len(rep.games),
        "completed": sum(g.completed for g in rep.games),
        "results": [g.result for g in rep.games],
        "plies_total": sum(g.plies for g in rep.games),
        "verified_agent_moves": rep.verified_moves,
        "illegal_or_failed_executions": rep.illegal_moves_sent,
        "sandbox_rejected_actions": rep.rejected_actions,
        "incidents": rep.incidents,
        "errors": rep.errors,
        "decision_ms": summarize(rep.decision_ms),
        "recognition_ms": summarize(rep.recognition_ms),
        "wall_s": round(time.perf_counter() - t0, 1),
        "pgn_first_game": rep.games[0].pgn if rep.games else "",
    }


def write_report(out: Path, report: dict[str, Any]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )
    rows = report.get("recognition", [])
    if rows:
        with (out / "recognition.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Benchmarks do ARGUS Chess Vision")
    ap.add_argument(
        "--suite", default="all", help="all | recognition | fixtures | engine | capture | sandbox"
    )
    ap.add_argument("--out", default="benchmark-results")
    ap.add_argument("--boards", type=int, default=40)
    ap.add_argument("--games", type=int, default=4)
    ap.add_argument("--capture-backend", default="auto")
    ap.add_argument("--fixtures", default="tests/fixtures/external/fenshot")
    args = ap.parse_args(argv)

    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])  # renderização SVG
    _ = app
    suites = (
        {args.suite} if args.suite != "all" else {"recognition", "fixtures", "engine", "capture", "sandbox"}
    )
    report: dict[str, Any] = {
        "environment": environment_info(),
        "method": {
            "recognition": "posições aleatórias legais (seed fixa) renderizadas com peças cburnett; caixa do tabuleiro "
            "conhecida (calibrada); orientação alternada; destaques/coordenadas em parte das amostras; "
            "tempo = pré-processamento + inferência + pós-processamento (sem detecção)",
            "fixtures": "pipeline completo com detecção nas capturas reais do repositório fenshot (MIT)",
            "engine": "Stockfish via UCI, MultiPV 3, 2 threads, 64 MB, orçamento por tempo",
            "capture": "região do monitor principal, ritmo livre, frames entregues ao consumidor",
            "sandbox": "partidas completas no laboratório headless: agente observa pixels e executa por cliques sintéticos",
        },
    }
    if "recognition" in suites:
        cases = bench_recognition(args.boards)
        report["recognition"] = [c.row() for c in cases]
        report["recognition_failures"] = [
            {"backend": c.backend, "theme": c.theme, "size": c.size, "cal": c.calibrated_on, "examples": c.failures}
            for c in cases if c.failures
        ]  # fmt: skip
    if "fixtures" in suites:
        report["fenshot_fixtures"] = bench_fenshot_fixtures(Path(args.fixtures))
    if "engine" in suites:
        try:
            report["engine"] = bench_engine()
        except Exception as exc:
            report["engine"] = {"error": str(exc)}
    if "capture" in suites:
        try:
            report["capture"] = [bench_capture(args.capture_backend, w, w) for w in (320, 640)]
        except Exception as exc:
            report["capture"] = {"error": f"{type(exc).__name__}: {exc}"}
    if "sandbox" in suites:
        try:
            report["sandbox"] = bench_sandbox(args.games)
        except Exception as exc:
            report["sandbox"] = {"error": f"{type(exc).__name__}: {exc}"}
    write_report(Path(args.out), report)
    print(
        json.dumps({k: v for k, v in report.items() if k != "recognition_failures"}, indent=2, default=str)[
            :20000
        ]
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
