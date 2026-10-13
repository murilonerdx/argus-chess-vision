"""Seleção e diagnóstico do backend de captura."""

from __future__ import annotations

import logging
import sys

from argus.capture.base import CaptureError, ThreadedCapture
from argus.capture.dxcam_provider import DxcamCapture, dxcam_available
from argus.capture.mss_provider import MssCapture
from argus.domain.types import Region

log = logging.getLogger(__name__)


def available_backends() -> dict[str, str]:
    """backend -> diagnóstico legível."""
    out: dict[str, str] = {}
    if sys.platform == "win32":
        out["dxcam"] = "disponível" if dxcam_available() else "não instalado / falhou ao importar"
    else:
        out["dxcam"] = "indisponível (somente Windows)"
    try:
        import mss  # noqa: F401

        out["mss"] = "disponível"
    except Exception as exc:
        out["mss"] = f"indisponível: {exc}"
    return out


def create_capture(backend: str, region: Region, target_fps: float) -> ThreadedCapture:
    """``auto`` = DXcam no Windows (se disponível), senão MSS."""
    if backend == "auto":
        backend = "dxcam" if dxcam_available() else "mss"
    if backend == "dxcam":
        return DxcamCapture(region, target_fps)
    if backend == "mss":
        return MssCapture(region, target_fps)
    raise CaptureError(f"Backend de captura desconhecido: {backend}")


def start_with_fallback(backend: str, region: Region, target_fps: float) -> ThreadedCapture:
    cap = create_capture(backend, region, target_fps)
    try:
        cap.start()
        return cap
    except CaptureError:
        if cap.name == "mss":
            raise
        log.warning("Falha ao iniciar %s; usando MSS como fallback", cap.name, exc_info=True)
        fallback = MssCapture(region, target_fps)
        fallback.start()
        return fallback
