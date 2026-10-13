"""Métricas leves: estatísticas móveis (p50/p95/p99) e consumo de CPU/RAM do processo."""

from __future__ import annotations

import collections
import threading
from dataclasses import dataclass

import numpy as np


class RollingStats:
    def __init__(self, maxlen: int = 200) -> None:
        self._values: collections.deque[float] = collections.deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self.count = 0

    def add(self, value: float) -> None:
        with self._lock:
            self._values.append(float(value))
            self.count += 1

    def values(self) -> list[float]:
        with self._lock:
            return list(self._values)

    def percentile(self, q: float) -> float:
        vals = self.values()
        return float(np.percentile(vals, q)) if vals else 0.0

    def mean(self) -> float:
        vals = self.values()
        return float(np.mean(vals)) if vals else 0.0

    def last(self) -> float:
        with self._lock:
            return self._values[-1] if self._values else 0.0


@dataclass(frozen=True)
class ResourceUsage:
    cpu_percent: float  # % de UM núcleo (100 = um núcleo cheio)
    rss_mb: float
    threads: int


class ResourceMonitor:
    def __init__(self) -> None:
        import psutil

        self._proc = psutil.Process()
        self._proc.cpu_percent(None)  # inicializa a janela

    def sample(self) -> ResourceUsage:
        with self._proc.oneshot():
            cpu = self._proc.cpu_percent(None)
            rss = self._proc.memory_info().rss / (1024 * 1024)
            threads = self._proc.num_threads()
        return ResourceUsage(cpu, rss, threads)


def summarize(values: list[float]) -> dict[str, float]:
    if not values:
        return {"n": 0, "mean": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0}
    a = np.asarray(values, dtype=np.float64)
    return {
        "n": int(a.size),
        "mean": float(a.mean()),
        "p50": float(np.percentile(a, 50)),
        "p95": float(np.percentile(a, 95)),
        "p99": float(np.percentile(a, 99)),
        "max": float(np.max(a)),
    }
