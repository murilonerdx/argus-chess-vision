"""Composição dos serviços e verificação de saúde dos componentes (modelo, motor, captura)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from argus.capture.factory import available_backends
from argus.chess.analysis import PROFILES, AnalysisProfile
from argus.chess.stockfish_client import (
    EngineOptions,
    EngineUnavailableError,
    StockfishClient,
    find_stockfish,
)
from argus.storage.settings import Settings, load_settings, save_settings
from argus.vision.interfaces import ModelUnavailableError
from argus.vision.onnx_classifier import OnnxTileClassifier, load_manifest, sha256_file
from argus.vision.recognizer import BoardRecognizer

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class HealthItem:
    component: str
    ok: bool
    detail: str


@dataclass
class Services:
    settings: Settings = field(default_factory=load_settings)
    classifier: OnnxTileClassifier | None = None
    recognizer: BoardRecognizer | None = None
    model_error: str = ""

    def __post_init__(self) -> None:
        self.reload_model()

    def reload_model(self) -> None:
        try:
            self.classifier = OnnxTileClassifier(intra_op_threads=self.settings.onnx_threads)
            self.recognizer = BoardRecognizer(self.classifier)
            self.model_error = ""
        except ModelUnavailableError as exc:
            self.classifier = None
            self.recognizer = None
            self.model_error = str(exc)
            log.error("Modelo indisponível: %s", exc)

    def save(self) -> None:
        save_settings(self.settings)

    def stockfish_path(self) -> Path | None:
        return find_stockfish(self.settings.stockfish_path or None)

    def engine_options(self) -> EngineOptions:
        return EngineOptions(threads=self.settings.engine_threads, hash_mb=self.settings.engine_hash_mb)

    def make_engine(self) -> StockfishClient | None:
        try:
            return StockfishClient(self.settings.stockfish_path or None, self.engine_options())
        except EngineUnavailableError as exc:
            log.warning("%s", exc)
            return None

    def profile(self) -> AnalysisProfile:
        base = PROFILES.get(self.settings.analysis_profile, PROFILES["instantaneo"])
        return AnalysisProfile(base.name, base.time_s, max(1, min(8, self.settings.multipv)), base.depth)

    def health(self) -> list[HealthItem]:
        items: list[HealthItem] = []
        try:
            spec = load_manifest()["fenshot-chess-tiles-v2"]
            if self.classifier is not None:
                items.append(
                    HealthItem("Classificador ONNX", True, f"{spec.name} · SHA256 ok · {spec.license}")
                )
            else:
                items.append(HealthItem("Classificador ONNX", False, self.model_error))
        except Exception as exc:
            items.append(HealthItem("Classificador ONNX", False, str(exc)))
        sf = self.stockfish_path()
        items.append(
            HealthItem("Stockfish", sf is not None, str(sf) if sf else "não encontrado — ver Motor / README")
        )
        for name, detail in available_backends().items():
            items.append(HealthItem(f"Captura {name}", detail == "disponível", detail))
        return items


def model_checksum_report() -> list[tuple[str, str, bool]]:
    out = []
    for spec in load_manifest().values():
        actual = sha256_file(spec.path) if spec.path.is_file() else "ausente"
        out.append((spec.name, actual, actual == spec.sha256))
    return out
