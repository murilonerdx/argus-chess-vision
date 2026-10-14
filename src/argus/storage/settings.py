"""Preferências locais em JSON (diretório de dados do usuário; nada sai da máquina)."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from platformdirs import user_data_dir

log = logging.getLogger(__name__)


def app_data_dir() -> Path:
    override = os.environ.get("ARGUS_DATA_DIR")
    path = Path(override) if override else Path(user_data_dir("ARGUS Chess Vision", "argus"))
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class RegionProfile:
    monitor_id: str
    left: int
    top: int
    width: int
    height: int
    corners: tuple[float, float, float, float] | None = None  # caixa do tabuleiro dentro da região
    orientation: str | None = None  # None = automática


@dataclass
class Settings:
    capture_backend: str = "auto"  # auto | dxcam | mss
    target_fps: float = 15.0
    stable_frames: int = 3
    analysis_profile: str = "instantaneo"
    stockfish_path: str = ""
    engine_threads: int = 2
    engine_hash_mb: int = 64
    multipv: int = 5  # linhas candidatas (1–8)
    onnx_threads: int = 2
    emergency_hotkey_enabled: bool = False
    emergency_hotkey: str = "Ctrl+Alt+F12"
    record_frames: bool = False  # gravação opt-in
    sounds_enabled: bool = True  # sons de lance (Windows)
    theme: str = "dark"
    sandbox_theme: str = "brown"
    sandbox_agent_color: str = "white"
    sandbox_opponent_time_s: float = 0.05
    sandbox_opponent_skill: int = 5  # usado só com o nível "Stockfish (Skill Level)"
    sandbox_agent_level: str = "super"  # argus.chess.strength.LEVELS
    sandbox_opponent_level: str = "convencional"  # LEVELS ou "skill" (Skill Level nativo)
    sandbox_learning: bool = True
    sandbox_agent_style: str = "equilibrado"  # argus.chess.strength.PlayStyle
    sandbox_agent_strength: int = 50  # força 0–100 quando o nível é "personalizada"
    sandbox_opponent_strength: int = 45
    sandbox_agent_personality: str = "equilibrado"
    sandbox_opponent_personality: str = "equilibrado"
    sandbox_natural: bool = True
    sandbox_adaptive: bool = False
    last_region: RegionProfile | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def settings_path() -> Path:
    return app_data_dir() / "settings.json"


def load_settings(path: Path | None = None) -> Settings:
    path = path or settings_path()
    if not path.is_file():
        return Settings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        log.warning("settings.json corrompido; usando padrões", exc_info=True)
        return Settings()
    known = {f.name for f in dataclasses.fields(Settings)}
    data = {k: v for k, v in raw.items() if k in known}
    region = data.get("last_region")
    if isinstance(region, dict):
        rp_fields = {f.name for f in dataclasses.fields(RegionProfile)}
        region = {k: v for k, v in region.items() if k in rp_fields}
        if region.get("corners") is not None:
            region["corners"] = tuple(region["corners"])
        try:
            data["last_region"] = RegionProfile(**region)
        except TypeError:
            data["last_region"] = None
    try:
        return Settings(**data)
    except TypeError:
        log.warning("settings.json com tipos inesperados; usando padrões", exc_info=True)
        return Settings()


def save_settings(settings: Settings, path: Path | None = None) -> None:
    path = path or settings_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dataclasses.asdict(settings), indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
