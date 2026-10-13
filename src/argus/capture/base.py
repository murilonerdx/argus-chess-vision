"""Contrato ``CaptureProvider`` e base com thread de captura, ring buffer limitado e métricas.

Cada provedor captura SOMENTE a região configurada, em ritmo alvo (10–20 FPS por
padrão). O consumidor sempre recebe o frame mais novo; frames não consumidos são
descartados (ring buffer de 2) — nunca se enfileiram imagens obsoletas.
"""

from __future__ import annotations

import abc
import collections
import logging
import threading
import time
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np

from argus.domain.types import CapturedFrame, Region
from argus.observability.metrics import RollingStats

log = logging.getLogger(__name__)


class CaptureError(RuntimeError):
    pass


@dataclass(frozen=True)
class CaptureMetrics:
    backend: str
    running: bool
    target_fps: float
    fps: float  # frames efetivamente capturados por segundo (janela móvel)
    capture_ms_p50: float
    capture_ms_p95: float
    frames_captured: int
    frames_dropped: int  # sobrescritos antes do consumo
    errors: int
    last_error: str
    region: Region | None


@runtime_checkable
class CaptureProvider(Protocol):
    name: str

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def set_region(self, region: Region) -> None: ...
    def get_frame(self, timeout: float | None = None) -> CapturedFrame | None: ...
    def get_metrics(self) -> CaptureMetrics: ...


class ThreadedCapture(abc.ABC):
    """Laço de captura em thread própria (handles nativos ficam na thread que os criou)."""

    name = "base"

    def __init__(self, region: Region | None = None, target_fps: float = 15.0, buffer_len: int = 2) -> None:
        self._region = region
        self.target_fps = max(1.0, float(target_fps))
        self._buf: collections.deque[CapturedFrame] = collections.deque(maxlen=max(1, buffer_len))
        self._cv = threading.Condition()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._region_changed = threading.Event()
        self._frame_id = 0
        self._last_delivered = -1
        self._capture_stats = RollingStats(120)
        self._frame_times: collections.deque[float] = collections.deque(maxlen=60)
        self._dropped = 0
        self._errors = 0
        self._last_error = ""

    # --------------------------------------------------------- implementação
    @abc.abstractmethod
    def _open(self) -> None:
        """Abre recursos nativos (executado NA thread de captura)."""

    @abc.abstractmethod
    def _grab(self, region: Region) -> np.ndarray | None:
        """Captura a região; devolve RGB HxWx3 uint8 ou None (sem frame novo)."""

    def _close(self) -> None:  # noqa: B027 - opcional
        """Libera recursos nativos (executado na thread de captura)."""

    def _on_region_changed(self, region: Region) -> None:  # noqa: B027 - opcional
        """Hook para reconfigurar recursos quando a região muda (na thread de captura)."""

    # ---------------------------------------------------------------- API
    @property
    def region(self) -> Region | None:
        return self._region

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def set_region(self, region: Region) -> None:
        self._region = region
        self._region_changed.set()
        with self._cv:
            self._buf.clear()

    def set_target_fps(self, fps: float) -> None:
        self.target_fps = max(1.0, float(fps))

    def start(self) -> None:
        if self.running:
            return
        if self._region is None:
            raise CaptureError("Nenhuma região selecionada")
        self._stop.clear()
        ready = threading.Event()
        failure: list[BaseException] = []

        def run() -> None:
            try:
                self._open()
            except BaseException as exc:  # noqa: BLE001 - reportado ao chamador
                failure.append(exc)
                ready.set()
                return
            ready.set()
            try:
                self._loop()
            finally:
                try:
                    self._close()
                except Exception:
                    log.debug("Falha ao fechar captura", exc_info=True)

        self._thread = threading.Thread(target=run, name=f"argus-capture-{self.name}", daemon=True)
        self._thread.start()
        ready.wait(10)
        if failure:
            self._thread.join(1)
            self._thread = None
            raise CaptureError(f"{self.name}: {failure[0]}") from failure[0]

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout)
        self._thread = None

    def get_frame(self, timeout: float | None = None) -> CapturedFrame | None:
        """Frame mais novo ainda não entregue; bloqueia até ``timeout``."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cv:
            while True:
                if self._buf and self._buf[-1].frame_id != self._last_delivered:
                    frame = self._buf[-1]
                    self._last_delivered = frame.frame_id
                    return frame
                if self._stop.is_set():
                    return None
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return None
                self._cv.wait(remaining)

    def grab_once(self) -> CapturedFrame:
        """Captura síncrona única (diagnóstico/benchmark; não requer ``start``)."""
        if self._region is None:
            raise CaptureError("Nenhuma região selecionada")
        self._open()
        try:
            t0 = time.perf_counter()
            rgb = self._grab(self._region)
            dt = (time.perf_counter() - t0) * 1000
            if rgb is None:
                raise CaptureError("Nenhum frame disponível")
            self._frame_id += 1
            return CapturedFrame(self._frame_id, time.monotonic_ns(), self._region, rgb, dt, self.name)
        finally:
            self._close()

    def get_metrics(self) -> CaptureMetrics:
        times = list(self._frame_times)
        fps = 0.0
        if len(times) >= 2 and times[-1] > times[0]:
            fps = (len(times) - 1) / (times[-1] - times[0])
        if times and time.monotonic() - times[-1] > 2.0:
            fps = 0.0
        return CaptureMetrics(
            backend=self.name,
            running=self.running,
            target_fps=self.target_fps,
            fps=fps,
            capture_ms_p50=self._capture_stats.percentile(50),
            capture_ms_p95=self._capture_stats.percentile(95),
            frames_captured=self._frame_id,
            frames_dropped=self._dropped,
            errors=self._errors,
            last_error=self._last_error,
            region=self._region,
        )

    # ---------------------------------------------------------------- laço
    def _loop(self) -> None:
        next_t = time.perf_counter()
        consecutive_errors = 0
        while not self._stop.is_set():
            period = 1.0 / self.target_fps
            region = self._region
            if self._region_changed.is_set() and region is not None:
                self._region_changed.clear()
                try:
                    self._on_region_changed(region)
                except Exception as exc:
                    self._record_error(exc)
            if region is None:
                self._stop.wait(0.05)
                continue
            t0 = time.perf_counter()
            try:
                rgb = self._grab(region)
                consecutive_errors = 0
            except Exception as exc:
                consecutive_errors += 1
                self._record_error(exc)
                if consecutive_errors >= 50:
                    log.error("Captura %s abortada após erros consecutivos", self.name)
                    self._stop.set()
                    with self._cv:
                        self._cv.notify_all()
                    break
                rgb = None
            t1 = time.perf_counter()
            if rgb is not None:
                self._frame_id += 1
                frame = CapturedFrame(
                    frame_id=self._frame_id,
                    monotonic_ns=time.monotonic_ns(),
                    region=region,
                    rgb=rgb,
                    capture_ms=(t1 - t0) * 1000,
                    backend=self.name,
                )
                self._capture_stats.add((t1 - t0) * 1000)
                self._frame_times.append(time.monotonic())
                with self._cv:
                    if self._buf and self._buf[-1].frame_id != self._last_delivered:
                        self._dropped += 1
                    self._buf.append(frame)
                    self._cv.notify_all()
            next_t += period
            sleep = next_t - time.perf_counter()
            if sleep > 0:
                self._stop.wait(sleep)
            else:
                next_t = time.perf_counter()  # atrasado: não acumula dívida

    def _record_error(self, exc: Exception) -> None:
        self._errors += 1
        self._last_error = f"{type(exc).__name__}: {exc}"
        if self._errors <= 5 or self._errors % 100 == 0:
            log.warning("Erro de captura (%s): %s", self.name, self._last_error)
