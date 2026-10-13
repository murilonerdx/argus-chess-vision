"""Captura Windows via DXcam (Desktop Duplication API), backend preferencial no Windows.

DXcam recebe regiões RELATIVAS ao output (monitor). A região física do desktop virtual
é convertida usando ``DesktopCoordinates`` do output DXGI que a contém. Uma região que
atravessa dois monitores não é suportada por DXGI: o seletor de região restringe a
seleção a um monitor e este provedor rejeita regiões cruzadas com erro claro.

Estado de validação: escrito contra DXcam 0.3.x (API ``create``/``grab``); NÃO validado
em desktop Windows nesta infraestrutura (Linux sem GPU). Ver IMPLEMENTATION_STATUS.md.
"""

from __future__ import annotations

import sys
from typing import Any

import numpy as np

from argus.capture.base import CaptureError, ThreadedCapture
from argus.domain.types import Region


def dxcam_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import dxcam  # noqa: F401
    except Exception:
        return False
    return True


def _find_output(region: Region) -> tuple[int, int, tuple[int, int, int, int]]:
    """(device_idx, output_idx, desktop_rect) do output que contém a região inteira."""
    import dxcam

    factory: Any = getattr(dxcam, "__factory", None)
    if factory is None:
        raise CaptureError("API interna do DXcam mudou (factory ausente); use MSS")
    for d_idx, outputs in enumerate(factory.outputs):
        for o_idx, output in enumerate(outputs):
            output.update_desc()
            dc = output.desc.DesktopCoordinates
            rect = (int(dc.left), int(dc.top), int(dc.right), int(dc.bottom))
            if (
                rect[0] <= region.left
                and rect[1] <= region.top
                and region.right <= rect[2]
                and region.bottom <= rect[3]
            ):
                return d_idx, o_idx, rect
    raise CaptureError(
        "A região não está contida em um único monitor (DXGI captura por monitor). Ajuste a seleção."
    )


class DxcamCapture(ThreadedCapture):
    name = "dxcam"

    def __init__(self, region: Region | None = None, target_fps: float = 15.0) -> None:
        super().__init__(region, target_fps)
        self._camera: Any = None
        self._origin = (0, 0)
        self._key: tuple[int, int] | None = None

    def _open(self) -> None:
        if not dxcam_available():
            raise CaptureError("DXcam indisponível (somente Windows)")
        if self._region is not None:
            self._bind(self._region)

    def _bind(self, region: Region) -> None:
        import dxcam

        d_idx, o_idx, rect = _find_output(region)
        if self._key != (d_idx, o_idx) or self._camera is None:
            if self._camera is not None:
                self._camera.release()
            self._camera = dxcam.create(device_idx=d_idx, output_idx=o_idx, output_color="RGB")
            self._key = (d_idx, o_idx)
        self._origin = (rect[0], rect[1])

    def _on_region_changed(self, region: Region) -> None:
        self._bind(region)

    def _close(self) -> None:
        if self._camera is not None:
            try:
                self._camera.release()
            finally:
                self._camera = None
                self._key = None

    def _grab(self, region: Region) -> np.ndarray | None:
        if self._camera is None:
            self._bind(region)
        ox, oy = self._origin
        rel = (region.left - ox, region.top - oy, region.right - ox, region.bottom - oy)
        # new_frame_only=False: DXGI só entrega frame quando a tela muda; reutilizamos o último
        # para manter o ritmo e as métricas (o detector de mudança descarta duplicatas).
        frame = self._camera.grab(region=rel, new_frame_only=False)
        if frame is None:
            return None
        return np.ascontiguousarray(frame[:, :, :3])
