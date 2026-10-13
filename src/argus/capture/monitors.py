"""Enumeração de monitores em coordenadas FÍSICAS do desktop virtual.

No Windows, o processo é declarado *Per-Monitor DPI Aware v2* (o Qt 6 faz isso por
padrão; ``ensure_dpi_awareness`` cobre execuções sem Qt), de modo que retângulos de
monitores e de captura estão em pixels reais, com origem possivelmente negativa.
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class MonitorInfo:
    monitor_id: str  # ex.: "\\\\.\\DISPLAY1" no Windows, "mss:1" em outros sistemas
    left: int
    top: int
    width: int
    height: int
    primary: bool = False

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.left + self.width and self.top <= y < self.top + self.height


def ensure_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    import ctypes

    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:  # Windows antigo
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            log.debug("Não foi possível definir DPI awareness", exc_info=True)


def _windows_monitors() -> list[MonitorInfo]:
    assert sys.platform == "win32"
    import ctypes
    from ctypes import wintypes

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    out: list[MonitorInfo] = []
    proc_type = ctypes.WINFUNCTYPE(
        ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
    )

    def cb(hmon, _hdc, _rect, _data):  # type: ignore[no-untyped-def]
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            out.append(
                MonitorInfo(
                    info.szDevice, r.left, r.top, r.right - r.left, r.bottom - r.top, bool(info.dwFlags & 1)
                )
            )
        return 1

    ctypes.windll.user32.EnumDisplayMonitors(None, None, proc_type(cb), 0)
    return out


def list_monitors() -> list[MonitorInfo]:
    ensure_dpi_awareness()
    if sys.platform == "win32":
        try:
            mons = _windows_monitors()
            if mons:
                return mons
        except Exception:
            log.warning("EnumDisplayMonitors falhou; usando MSS", exc_info=True)
    try:
        import mss

        with _mss_factory(mss)() as sct:
            mons_raw = sct.monitors[1:]
    except Exception:
        log.warning("MSS não conseguiu listar monitores", exc_info=True)
        return []
    return [
        MonitorInfo(f"mss:{i + 1}", m["left"], m["top"], m["width"], m["height"], i == 0)
        for i, m in enumerate(mons_raw)
    ]


def monitor_for_point(monitors: list[MonitorInfo], x: int, y: int) -> MonitorInfo | None:
    for m in monitors:
        if m.contains(x, y):
            return m
    return None


def _mss_factory(module: Any) -> Any:
    """``mss.MSS`` (>= 10.2) ou ``mss.mss`` (versões anteriores)."""
    return getattr(module, "MSS", None) or module.mss
