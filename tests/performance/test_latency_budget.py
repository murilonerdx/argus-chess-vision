"""Orçamentos de latência (metas da spec §12) medidos nesta máquina — falham se regredirem muito."""

from __future__ import annotations

import random
import time

import numpy as np

from argus.domain.types import BoardCorners, Orientation
from argus.observability.benchmarks import random_position


def test_recognition_p95_under_150ms_at_640(qgui, recognizer):
    from argus.sandbox.render import render_board_rgb

    rng = random.Random(42)
    size, margin = 640, 20
    corners = BoardCorners(margin, margin, margin + size, margin + size)
    imgs = [render_board_rgb(random_position(rng), size, margin=margin) for _ in range(30)]
    recognizer.observe(imgs[0], corners=corners, orientation=Orientation.WHITE_BOTTOM)  # aquecimento
    times = []
    for img in imgs:
        t0 = time.perf_counter()
        recognizer.observe(img, corners=corners, orientation=Orientation.WHITE_BOTTOM)
        times.append((time.perf_counter() - t0) * 1000)
    p95 = float(np.percentile(times, 95))
    print(f"reconhecimento 640px: p50={np.percentile(times, 50):.1f} ms p95={p95:.1f} ms")
    assert p95 < 150


def test_reconciliation_is_cheap():
    import chess

    from argus.chess.legal_reconciler import LegalReconciler
    from tests.conftest import probs_for_board

    b = chess.Board("r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4")
    target = b.copy()
    target.push_san("O-O")
    target.push_san("Nxe4")  # dois meios-lances: força a busca em profundidade 2
    probs = probs_for_board(target)
    rec = LegalReconciler()
    t0 = time.perf_counter()
    r = rec.reconcile(b, probs)
    ms = (time.perf_counter() - t0) * 1000
    print(f"reconciliação prof. 2: {ms:.1f} ms")
    assert len(r.moves) == 2 and ms < 250
