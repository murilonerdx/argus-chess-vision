"""Mede o localizador de tabuleiros (``capture/board_finder.py``) em telas sintéticas e reais.

Telas sintéticas: as mesmas dos testes (``tests/binds_screens.py``): fundo com gradiente e ruído,
painéis, texto, planilha e grade quadrada como distratores, 1–2 tabuleiros de 120–1000 px com
temas, orientações, coordenadas e molduras sorteados. Mede tempo (mediana/p95/máx), acerto
(IoU ≥ 0,9) e falsos positivos (telas sem tabuleiro). Com ``--real`` inclui as capturas do
fenshot (``scripts/fetch_fixtures.py``).

Uso: python scripts/bench_board_finder.py [--screens 60] [--empty 30] [--size 1920x1080] [--real]
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--screens", type=int, default=60)
    ap.add_argument("--empty", type=int, default=30)
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--real", action="store_true")
    ap.add_argument("--seed", type=int, default=2026)
    args = ap.parse_args()
    w, h = (int(v) for v in args.size.lower().split("x"))

    from PySide6.QtGui import QGuiApplication

    _app = QGuiApplication.instance() or QGuiApplication([])
    from tests.binds_screens import background, iou, screen_with_boards

    from argus.capture.board_finder import find_boards

    rng = random.Random(args.seed)
    sizes_pool = [120, 136, 150, 200, 260, 333, 400, 512, 640, 800, 960, 1000]
    times: list[float] = []
    found = total = extra = 0
    ious: list[float] = []
    for i in range(args.screens):
        sizes = [s for s in [rng.choice(sizes_pool)] if s <= min(w, h) - 40]
        if rng.random() < 0.5:
            sizes.append(rng.randrange(120, 420))
        try:
            screen, placed = screen_with_boards(args.seed * 1000 + i, sizes, w, h)
        except RuntimeError:
            continue
        t0 = time.perf_counter()
        res = find_boards(screen)
        times.append(time.perf_counter() - t0)
        for p in placed:
            best = max((iou(p.box(), r.as_tuple()[:4]) for r in res), default=0.0)
            total += 1
            found += best >= 0.9
            ious.append(best)
        extra += sum(1 for r in res if max(iou(p.box(), r.as_tuple()[:4]) for p in placed) < 0.5)
    empty_fp = 0
    empty_times: list[float] = []
    for i in range(args.empty):
        screen = background(random.Random(args.seed * 7 + i), w, h)
        t0 = time.perf_counter()
        empty_fp += len(find_boards(screen))
        empty_times.append(time.perf_counter() - t0)
    times.sort()
    report: dict[str, object] = {
        "screen": f"{w}x{h}",
        "cpu": platform.processor() or platform.machine(),
        "cpus": os.cpu_count(),
        "screens_with_boards": len(times),
        "boards": total,
        "found_iou_ge_0_9": found,
        "mean_iou": round(statistics.mean(ious), 4) if ious else None,
        "extra_detections": extra,
        "empty_screens": args.empty,
        "empty_false_positives": empty_fp,
        "time_ms_median": round(statistics.median(times) * 1000, 1),
        "time_ms_p95": round(times[int(0.95 * (len(times) - 1))] * 1000, 1),
        "time_ms_max": round(times[-1] * 1000, 1),
        "empty_time_ms_median": round(statistics.median(empty_times) * 1000, 1) if empty_times else None,
    }
    if args.real:
        import cv2

        ext = ROOT / "tests" / "fixtures" / "external" / "fenshot"
        real = {}
        for p in sorted(ext.glob("*.png")):
            rgb = cv2.imread(str(p), cv2.IMREAD_COLOR)[:, :, ::-1].copy()
            t0 = time.perf_counter()
            res = find_boards(rgb)
            real[p.name] = {
                "shape": list(rgb.shape[:2]),
                "boards": [" ".join(str(v) for v in r.as_tuple()[:4]) for r in res],
                "ms": round((time.perf_counter() - t0) * 1000, 1),
            }
        report["real"] = real
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
