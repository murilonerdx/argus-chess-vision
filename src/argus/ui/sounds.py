"""Sons curtos gerados em memória (sem arquivos de terceiros).

Toca com ``winsound`` (biblioteca padrão do Windows). Em outros sistemas fica em silêncio: o
pacote PySide6-Essentials não inclui QtMultimedia e o app não adiciona dependências para isso.
"""

from __future__ import annotations

import io
import logging
import math
import struct
import sys
import wave
from functools import cache
from pathlib import Path

log = logging.getLogger(__name__)

SOUNDS = {
    "move": [(660, 0.045)],
    "capture": [(440, 0.04), (330, 0.06)],
    "check": [(880, 0.05), (990, 0.07)],
    "end": [(523, 0.09), (659, 0.09), (784, 0.16)],
    "good": [(784, 0.06), (1046, 0.09)],
    "bad": [(300, 0.12)],
}


@cache
def wav_bytes(name: str, rate: int = 22050, volume: float = 0.35) -> bytes:
    """WAV mono 16 bits com envelope curto (sem estalos)."""
    frames = bytearray()
    for freq, dur in SOUNDS[name]:
        n = int(rate * dur)
        for i in range(n):
            env = min(1.0, i / (0.004 * rate), (n - i) / (0.012 * rate))
            v = volume * env * math.sin(2 * math.pi * freq * i / rate)
            frames += struct.pack("<h", int(v * 32767))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


def wav_file(name: str) -> Path:
    from argus.storage.settings import app_data_dir

    folder = app_data_dir() / "sounds"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.wav"
    data = wav_bytes(name)
    if not path.is_file() or path.stat().st_size != len(data):
        path.write_bytes(data)
    return path


def play(name: str, enabled: bool = True) -> bool:
    """Toca sem bloquear. Devolve False se não houver saída de som suportada."""
    if not enabled or name not in SOUNDS:
        return False
    if sys.platform != "win32":
        return False
    try:
        import winsound

        # SND_MEMORY não pode ser assíncrono; grava o WAV gerado num cache e toca do arquivo
        winsound.PlaySound(
            str(wav_file(name)), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
        )
        return True
    except Exception:
        log.debug("Falha ao tocar som", exc_info=True)
        return False


def sound_for(board_before_san: str) -> str:
    """Escolhe o som pelo SAN do lance."""
    if board_before_san.endswith("#"):
        return "end"
    if "+" in board_before_san:
        return "check"
    if "x" in board_before_san:
        return "capture"
    return "move"
