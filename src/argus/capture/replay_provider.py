"""Provedores determinísticos para testes e replay: frames gravados ou gerados.

``RecordedFramesCapture`` entrega uma sequência de imagens (lista em memória ou pasta
de PNGs) no ritmo alvo, repetindo cada uma ``hold`` vezes — simula uma tela estável
entre lances, como no uso real.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import numpy as np

from argus.capture.base import ThreadedCapture
from argus.domain.types import Region


def _load_png_rgb(path: Path) -> np.ndarray:
    import cv2

    bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if bgr is None:
        raise FileNotFoundError(path)
    return np.ascontiguousarray(bgr[:, :, ::-1])


class RecordedFramesCapture(ThreadedCapture):
    name = "replay"

    def __init__(
        self,
        frames: Sequence[np.ndarray] | Path,
        target_fps: float = 30.0,
        hold: int = 4,
        loop: bool = False,
    ) -> None:
        if isinstance(frames, Path):
            files = sorted(frames.glob("*.png"))
            if not files:
                raise FileNotFoundError(f"Nenhum PNG em {frames}")
            self._frames: list[np.ndarray] | None = None
            self._files: list[Path] | None = files
            h, w = _load_png_rgb(files[0]).shape[:2]
        else:
            self._frames = list(frames)
            self._files = None
            h, w = self._frames[0].shape[:2]
        super().__init__(Region("replay", 0, 0, w, h), target_fps)
        self.hold = max(1, hold)
        self.loop = loop
        self._cursor = 0

    @property
    def total(self) -> int:
        return len(self._frames) if self._frames is not None else len(self._files or [])

    @property
    def finished(self) -> bool:
        return not self.loop and self._cursor >= self.total * self.hold

    def _open(self) -> None:
        pass

    def _grab(self, region: Region) -> np.ndarray | None:
        n = self.total
        idx = self._cursor // self.hold
        if idx >= n:
            if not self.loop:
                return None
            self._cursor = 0
            idx = 0
        self._cursor += 1
        if self._frames is not None:
            return self._frames[idx]
        assert self._files is not None
        return _load_png_rgb(self._files[idx])


class CallableCapture(ThreadedCapture):
    """Captura de uma fonte própria do aplicativo (ex.: renderização do tabuleiro do laboratório)."""

    name = "internal"

    def __init__(
        self, source: Callable[[], np.ndarray | None], size: tuple[int, int], target_fps: float = 15.0
    ):
        super().__init__(Region("internal", 0, 0, size[0], size[1]), target_fps)
        self._source = source

    def _open(self) -> None:
        pass

    def _grab(self, region: Region) -> np.ndarray | None:
        return self._source()
