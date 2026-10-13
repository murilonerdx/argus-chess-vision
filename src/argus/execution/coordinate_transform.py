"""Transformações explícitas entre referenciais de coordenadas.

Referenciais:
1. **físico do desktop** — pixels reais do desktop virtual (origem pode ser negativa); é
   o que DXcam/MSS capturam (``Region``);
2. **lógico da GUI** — pixels independentes de DPI do Qt (``QScreen.geometry``);
3. **imagem** — pixels do frame capturado (0,0 = canto superior-esquerdo da região);
4. **grade** — casas a1..h8 (ver ``argus.vision.grid.BoardGeometry``).

Com escalas diferentes por monitor, o Qt 6 posiciona cada tela no espaço lógico com a
origem física dividida pela escala apenas para a tela primária; por isso a conversão é
feita POR TELA, ancorada na origem física real do monitor (obtida do sistema).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from argus.capture.monitors import MonitorInfo
from argus.domain.types import Region


@dataclass(frozen=True)
class ScreenMapping:
    monitor_id: str
    logical_x: int
    logical_y: int
    logical_w: int
    logical_h: int
    physical_x: int
    physical_y: int
    dpr: float  # devicePixelRatio da tela (1.0 = 100%, 1.5 = 150%...)

    def to_physical_point(self, lx: float, ly: float) -> tuple[int, int]:
        px = self.physical_x + (lx - self.logical_x) * self.dpr
        py = self.physical_y + (ly - self.logical_y) * self.dpr
        return (round(px), round(py))

    def to_logical_point(self, px: float, py: float) -> tuple[float, float]:
        return (
            self.logical_x + (px - self.physical_x) / self.dpr,
            self.logical_y + (py - self.physical_y) / self.dpr,
        )

    def logical_rect_to_region(self, lx: float, ly: float, lw: float, lh: float) -> Region:
        """Retângulo lógico (dentro desta tela) -> ``Region`` física, recortada aos limites do monitor."""
        x0 = self.physical_x + (lx - self.logical_x) * self.dpr
        y0 = self.physical_y + (ly - self.logical_y) * self.dpr
        x1 = self.physical_x + (lx + lw - self.logical_x) * self.dpr
        y1 = self.physical_y + (ly + lh - self.logical_y) * self.dpr
        mx1 = self.physical_x + round(self.logical_w * self.dpr)
        my1 = self.physical_y + round(self.logical_h * self.dpr)
        left = max(self.physical_x, math.floor(x0))
        top = max(self.physical_y, math.floor(y0))
        right = min(mx1, math.ceil(x1))
        bottom = min(my1, math.ceil(y1))
        return Region(self.monitor_id, left, top, max(1, right - left), max(1, bottom - top))

    def region_to_logical_rect(self, region: Region) -> tuple[float, float, float, float]:
        x, y = self.to_logical_point(region.left, region.top)
        return (x, y, region.width / self.dpr, region.height / self.dpr)


def build_mapping(
    name: str,
    logical: tuple[int, int, int, int],
    dpr: float,
    monitors: list[MonitorInfo],
    index: int = 0,
) -> ScreenMapping:
    """Associa uma tela Qt a um monitor físico: por nome (Windows), por tamanho físico, ou estimativa."""
    lx, ly, lw, lh = logical
    pw, ph = round(lw * dpr), round(lh * dpr)
    chosen: MonitorInfo | None = next((m for m in monitors if m.monitor_id == name), None)
    if chosen is None:
        same_size = [m for m in monitors if abs(m.width - pw) <= 2 and abs(m.height - ph) <= 2]
        if len(same_size) == 1:
            chosen = same_size[0]
        elif same_size:
            # vários monitores iguais: o mais próximo da origem estimada
            chosen = min(same_size, key=lambda m: abs(m.left - lx * dpr) + abs(m.top - ly * dpr))
    if chosen is not None:
        return ScreenMapping(chosen.monitor_id, lx, ly, lw, lh, chosen.left, chosen.top, dpr)
    return ScreenMapping(name or f"screen:{index}", lx, ly, lw, lh, round(lx * dpr), round(ly * dpr), dpr)


def physical_to_image(region: Region, px: int, py: int) -> tuple[int, int]:
    return (px - region.left, py - region.top)


def image_to_physical(region: Region, ix: float, iy: float) -> tuple[int, int]:
    return (round(region.left + ix), round(region.top + iy))
