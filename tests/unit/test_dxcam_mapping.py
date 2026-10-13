"""Conversão de região física -> região relativa ao output DXGI, com um DXcam SIMULADO.

Isto NÃO valida o DXcam real (exige Windows); valida apenas a nossa lógica de seleção de output
e de coordenadas, inclusive monitor secundário com origem negativa.
"""

from __future__ import annotations

import sys
import types
from types import SimpleNamespace

import numpy as np
import pytest

from argus.capture import dxcam_provider
from argus.capture.base import CaptureError
from argus.domain.types import Region


class FakeOutput:
    def __init__(self, left, top, right, bottom):
        self.desc = SimpleNamespace(
            DesktopCoordinates=SimpleNamespace(left=left, top=top, right=right, bottom=bottom)
        )

    def update_desc(self):
        pass


class FakeCamera:
    def __init__(self, key):
        self.key = key
        self.grabs = []
        self.released = False

    def grab(self, region, new_frame_only=True):
        self.grabs.append(region)
        left, t, r, b = region
        return np.zeros((b - t, r - left, 3), np.uint8)

    def release(self):
        self.released = True


@pytest.fixture
def fake_dxcam(monkeypatch):
    mod = types.ModuleType("dxcam")
    factory = SimpleNamespace(outputs=[[FakeOutput(0, 0, 1920, 1080), FakeOutput(-2560, -360, 0, 1080)]])
    setattr(mod, "__factory", factory)
    created = []

    def create(device_idx=0, output_idx=0, output_color="RGB"):
        cam = FakeCamera((device_idx, output_idx))
        created.append(cam)
        return cam

    mod.create = create
    monkeypatch.setitem(sys.modules, "dxcam", mod)
    monkeypatch.setattr(dxcam_provider, "dxcam_available", lambda: True)
    return created


def test_region_on_negative_origin_monitor(fake_dxcam):
    cap = dxcam_provider.DxcamCapture(Region("\\\\.\\DISPLAY2", -2000, -100, 640, 640))
    cap._open()
    rgb = cap._grab(cap.region)
    assert rgb.shape == (640, 640, 3)
    cam = fake_dxcam[-1]
    assert cam.key == (0, 1)
    assert cam.grabs[-1] == (560, 260, 1200, 900)  # relativo à origem (-2560, -360)


def test_region_change_rebinds_output(fake_dxcam):
    cap = dxcam_provider.DxcamCapture(Region("m", 100, 100, 200, 200))
    cap._open()
    assert fake_dxcam[-1].key == (0, 0)
    cap._on_region_changed(Region("m", -500, 0, 200, 200))
    assert fake_dxcam[0].released and fake_dxcam[-1].key == (0, 1)


def test_region_spanning_monitors_is_rejected(fake_dxcam):
    cap = dxcam_provider.DxcamCapture(Region("m", -100, 0, 300, 300))
    with pytest.raises(CaptureError):
        cap._open()
