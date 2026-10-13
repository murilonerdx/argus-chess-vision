from __future__ import annotations

import itertools
import json
import shutil
import time

import numpy as np
import pytest

from argus.capture.base import CaptureError
from argus.capture.change_detector import GateDecision, StabilityGate
from argus.capture.monitors import MonitorInfo
from argus.capture.replay_provider import CallableCapture, RecordedFramesCapture
from argus.domain.types import Region
from argus.execution.coordinate_transform import build_mapping
from argus.storage.settings import RegionProfile, Settings, load_settings, save_settings
from argus.ui.hotkeys import parse_hotkey
from argus.vision.interfaces import ModelUnavailableError
from argus.vision.onnx_classifier import load_manifest, verify_model


def _img(v: int, size: int = 64) -> np.ndarray:
    return np.full((size, size, 3), v, np.uint8)


# ---------------------------------------------------------------- captura
def test_region_validation():
    with pytest.raises(ValueError):
        Region("m", 0, 0, 0, 10)
    r = Region("m", -1920, -200, 100, 50)
    assert r.as_ltrb() == (-1920, -200, -1820, -150)


def test_recorded_capture_delivers_latest_and_finishes():
    frames = [_img(i * 20) for i in range(5)]
    cap = RecordedFramesCapture(frames, target_fps=200, hold=2)
    cap.start()
    got = []
    t0 = time.monotonic()
    while time.monotonic() - t0 < 5:
        f = cap.get_frame(timeout=0.5)
        if f is None:
            if cap.finished:
                break
            continue
        got.append(f)
    cap.stop()
    assert got and all(a.frame_id < b.frame_id for a, b in itertools.pairwise(got))
    m = cap.get_metrics()
    assert m.frames_captured == 10 and m.backend == "replay"


def test_stale_frames_are_dropped_not_queued():
    cap = CallableCapture(lambda: _img(1), (64, 64), target_fps=500)
    cap.start()
    time.sleep(0.3)  # consumidor lento
    f1 = cap.get_frame(timeout=1)
    cap.stop()
    m = cap.get_metrics()
    assert f1 is not None and f1.frame_id >= m.frames_captured - 2  # sempre o mais novo
    assert m.frames_dropped > 0


def test_capture_requires_region():
    from argus.capture.mss_provider import MssCapture

    with pytest.raises(CaptureError):
        MssCapture(None).start()


def test_stability_gate_waits_for_stable_change():
    g = StabilityGate(stable_frames=3, change_threshold=5)
    seq = [g.feed(_img(10)).decision for _ in range(3)]
    assert seq == [GateDecision.CHANGING, GateDecision.CHANGING, GateDecision.STABLE]
    assert g.feed(_img(10)).decision == GateDecision.IDLE
    assert g.feed(_img(200)).decision == GateDecision.CHANGING  # mudança (animação)
    assert g.feed(_img(200)).decision == GateDecision.CHANGING
    assert g.feed(_img(200)).decision == GateDecision.STABLE
    g.force_recognition()  # tela já estável: reconhece de imediato no próximo frame
    assert g.feed(_img(200)).decision == GateDecision.STABLE
    assert g.feed(_img(200)).decision == GateDecision.IDLE


# ------------------------------------------------------ coordenadas / DPI
def test_mapping_dpi_150_and_negative_origin():
    mons = [
        MonitorInfo("\\\\.\\DISPLAY2", -2880, -200, 2880, 1620),
        MonitorInfo("\\\\.\\DISPLAY1", 0, 0, 1920, 1080, True),
    ]
    m = build_mapping("\\\\.\\DISPLAY2", (-1920, -133, 1920, 1080), 1.5, mons)
    assert (m.physical_x, m.physical_y) == (-2880, -200)
    r = m.logical_rect_to_region(-1920 + 100, -133 + 50, 200, 100)
    assert (r.left, r.top, r.width, r.height) == (-2880 + 150, -200 + 75, 300, 150)
    assert r.monitor_id == "\\\\.\\DISPLAY2"
    # recorta nos limites do monitor
    r2 = m.logical_rect_to_region(-1920 - 50, -133, 100, 100)
    assert r2.left == -2880 and r2.width == 75
    x, y, w, h = m.region_to_logical_rect(r)
    assert (round(x), round(y), round(w), round(h)) == (-1820, -83, 200, 100)


def test_mapping_by_size_and_fallback():
    mons = [MonitorInfo("mss:1", 0, 0, 2560, 1440, True)]
    m = build_mapping("HDMI-1", (0, 0, 1280, 720), 2.0, mons)
    assert m.monitor_id == "mss:1"
    m2 = build_mapping("X", (100, 0, 800, 600), 1.25, [])
    assert (m2.physical_x, m2.monitor_id) == (125, "X")


# ------------------------------------------------------------- persistência
def test_settings_roundtrip_and_corruption(tmp_path):
    p = tmp_path / "s.json"
    s = Settings(target_fps=12, last_region=RegionProfile("m", -10, 5, 300, 300, (1, 2, 3, 4)))
    save_settings(s, p)
    loaded = load_settings(p)
    assert loaded.target_fps == 12 and loaded.last_region and loaded.last_region.corners == (1, 2, 3, 4)
    p.write_text("{corrompido")
    assert load_settings(p) == Settings()
    p.write_text(json.dumps({"target_fps": 9, "chave_desconhecida": 1}))
    assert load_settings(p).target_fps == 9


def test_session_store(tmp_path):
    from argus.storage.sqlite import SessionRecord, SessionStore

    st = SessionStore(tmp_path / "db.sqlite3")
    st.save(SessionRecord("a", 1.0, 2.0, "observe", "tela", "1. e4 *", 1, {"x": 1}, {"m": 2.0}))
    rec = st.recent()
    assert rec[0].incidents == {"x": 1} and rec[0].pgn == "1. e4 *"
    st.clear()
    assert st.recent() == []


# ----------------------------------------------------------------- modelo
def test_model_hash_verification(tmp_path):
    spec = load_manifest()["fenshot-chess-tiles-v2"]
    verify_model(spec)  # hash real confere
    bad = tmp_path / "m.onnx"
    shutil.copy(spec.path, bad)
    with bad.open("ab") as f:
        f.write(b"x")
    import dataclasses

    with pytest.raises(ModelUnavailableError):
        verify_model(dataclasses.replace(spec, path=bad))
    with pytest.raises(ModelUnavailableError):
        verify_model(dataclasses.replace(spec, path=tmp_path / "nao_existe.onnx"))


def test_hotkey_parse():
    assert parse_hotkey("Ctrl+Alt+F12") == (0x0002 | 0x0001, 0x7B)
    assert parse_hotkey("ctrl+shift+x") == (0x0002 | 0x0004, ord("X"))
    with pytest.raises(ValueError):
        parse_hotkey("Ctrl+Alt")
