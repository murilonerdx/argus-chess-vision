"""Captura multiplataforma via python-mss (fallback do DXcam; padrão fora do Windows)."""

from __future__ import annotations

from typing import Any

import numpy as np

from argus.capture.base import ThreadedCapture
from argus.domain.types import Region


class MssCapture(ThreadedCapture):
    name = "mss"

    def __init__(self, region: Region | None = None, target_fps: float = 15.0) -> None:
        super().__init__(region, target_fps)
        self._sct: Any = None

    def _open(self) -> None:
        import mss

        self._sct = _mss_factory(mss)()

    def _close(self) -> None:
        if self._sct is not None:
            self._sct.close()
            self._sct = None

    def _grab(self, region: Region) -> np.ndarray | None:
        shot = self._sct.grab(
            {"left": region.left, "top": region.top, "width": region.width, "height": region.height}
        )
        bgra = np.asarray(shot)  # HxWx4 BGRA, coordenadas físicas
        return np.ascontiguousarray(bgra[:, :, 2::-1])


def _mss_factory(module: Any) -> Any:
    """``mss.MSS`` (>= 10.2) ou ``mss.mss`` (versões anteriores)."""
    return getattr(module, "MSS", None) or module.mss
