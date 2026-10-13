"""Classificador CNN por casa via ONNX Runtime (CPU), modelo ``chess-tiles-v2`` do fenshot.

Entrada ``tiles`` [N, 1024] float32 0..1 (tiles 32x32 em cinza), saída ``probs`` [N, 13]
softmax na ordem ``1KQRBNPkqrbnp``. As 64 casas são inferidas em um único batch.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from argus.domain.types import BoardCorners
from argus.vision.grid import extract_tiles
from argus.vision.interfaces import ModelUnavailableError


@dataclass(frozen=True)
class ModelSpec:
    name: str
    path: Path
    sha256: str
    license: str
    source: str
    input_name: str = "tiles"
    output_name: str = "probs"


def models_dir() -> Path:
    """Diretório ``models/`` no checkout ou ``argus/_models`` no wheel/pacote congelado."""
    import sys

    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / "models",  # checkout: src/argus/vision -> raiz
        here.parents[1] / "_models",  # wheel
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.insert(0, Path(meipass) / "models")
    for c in candidates:
        if (c / "manifest.json").is_file():
            return c
    return candidates[0]


def load_manifest(root: Path | None = None) -> dict[str, ModelSpec]:
    root = root or models_dir()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise ModelUnavailableError(f"manifest.json não encontrado em {root}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    specs: dict[str, ModelSpec] = {}
    for entry in data["models"]:
        specs[entry["name"]] = ModelSpec(
            name=entry["name"],
            path=root / entry["file"],
            sha256=entry["sha256"],
            license=entry["license"],
            source=entry["source"],
            input_name=entry.get("input", "tiles"),
            output_name=entry.get("output", "probs"),
        )
    return specs


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_model(spec: ModelSpec) -> None:
    if not spec.path.is_file():
        raise ModelUnavailableError(f"Modelo ausente: {spec.path}")
    actual = sha256_file(spec.path)
    if actual != spec.sha256:
        raise ModelUnavailableError(
            f"Hash SHA256 divergente para {spec.path.name}: esperado {spec.sha256}, obtido {actual}"
        )


class OnnxTileClassifier:
    """Backend padrão. Thread-safe: ``InferenceSession.run`` pode ser chamado de workers."""

    def __init__(self, spec: ModelSpec | None = None, intra_op_threads: int = 2, verify: bool = True) -> None:
        try:
            import onnxruntime as ort
        except ImportError as exc:  # pragma: no cover - dependência obrigatória
            raise ModelUnavailableError("onnxruntime não instalado") from exc
        if spec is None:
            spec = load_manifest()["fenshot-chess-tiles-v2"]
        if verify:
            verify_model(spec)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, intra_op_threads)
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._session = ort.InferenceSession(str(spec.path), opts, providers=["CPUExecutionProvider"])
        self._lock = threading.Lock()
        self.spec = spec
        self.name = f"onnx:{spec.name}"

    def predict_tiles(self, tiles: np.ndarray) -> np.ndarray:
        tiles = np.ascontiguousarray(tiles, dtype=np.float32)
        with self._lock:
            out = self._session.run([self.spec.output_name], {self.spec.input_name: tiles})[0]
        return np.asarray(out, dtype=np.float32)

    def classify(self, gray: np.ndarray, corners: object) -> np.ndarray:
        assert isinstance(corners, BoardCorners)
        return self.predict_tiles(extract_tiles(gray, corners))
