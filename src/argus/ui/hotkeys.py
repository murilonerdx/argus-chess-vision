"""Atalhos GLOBAIS (opt-in) — Windows via ``RegisterHotKey``: PARAR e ações do próprio ARGUS.

Registra exclusivamente as combinações configuradas; não é um keylogger: nenhuma outra tecla
é observada. Cada atalho só dispara uma ação do ARGUS (nada é enviado a outras janelas).
Em outros sistemas, apenas os atalhos internos da janela funcionam.
Estado de validação: não testado em desktop Windows nesta infraestrutura.
"""

from __future__ import annotations

import itertools
import logging
import sys
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)

MOD = {"ALT": 0x0001, "CTRL": 0x0002, "SHIFT": 0x0004, "WIN": 0x0008, "META": 0x0008}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

# Teclas nomeadas (texto do QKeySequence em PortableText, maiúsculo) -> virtual-key do Windows.
NAMED_KEYS = {
    "PAUSE": 0x13,
    "BREAK": 0x13,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "RETURN": 0x0D,
    "ENTER": 0x0D,
    "SPACE": 0x20,
    "TAB": 0x09,
    "BACKSPACE": 0x08,
    "INS": 0x2D,
    "INSERT": 0x2D,
    "DEL": 0x2E,
    "DELETE": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PGUP": 0x21,
    "PAGEUP": 0x21,
    "PGDOWN": 0x22,
    "PAGEDOWN": 0x22,
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
    ".": 0xBE,
    ",": 0xBC,
    "-": 0xBD,
    "=": 0xBB,
    "+": 0xBB,
    ";": 0xBA,
    "/": 0xBF,
    "`": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
}


def parse_hotkey(text: str) -> tuple[int, int]:
    """ "Ctrl+Alt+F12" -> (modificadores, virtual-key). Aceita o texto de ``QKeySequence``."""
    mods = 0
    vk = 0
    raw = text.strip()
    parts = [p.strip().upper() for p in raw.split("+") if p.strip()]
    if raw.endswith("++"):  # "Ctrl++": a tecla principal é o próprio "+"
        parts.append("+")
    for part in parts:
        if part in MOD:
            mods |= MOD[part]
        elif part.startswith("F") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            vk = 0x70 + int(part[1:]) - 1
        elif len(part) == 1 and part.isalnum():
            vk = ord(part)
        elif part in NAMED_KEYS:
            vk = NAMED_KEYS[part]
        else:
            raise ValueError(f"Tecla não suportada: {part}")
    if vk == 0:
        raise ValueError("Atalho sem tecla principal")
    return mods, vk


_IDS = itertools.count(1)


class GlobalHotkey:
    def __init__(self, combo: str, callback: Callable[[], None]) -> None:
        self.combo = combo
        self.callback = callback
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._id = next(_IDS)  # identificador único por registro (vários atalhos ao mesmo tempo)
        self.error = ""

    @property
    def supported(self) -> bool:
        return sys.platform == "win32"

    def start(self) -> bool:
        if not self.supported:
            self.error = "Atalho global disponível apenas no Windows"
            return False
        try:
            mods, vk = parse_hotkey(self.combo)
        except ValueError as exc:
            self.error = f"Atalho global inválido ({self.combo}): {exc}"
            return False
        ready = threading.Event()
        hk_id = self._id

        def run() -> None:
            assert sys.platform == "win32"
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._thread_id = kernel32.GetCurrentThreadId()
            if not user32.RegisterHotKey(None, hk_id, mods | MOD_NOREPEAT, vk):
                self.error = f"RegisterHotKey falhou (combinação em uso?): {self.combo}"
                ready.set()
                return
            ready.set()
            msg = wintypes.MSG()
            try:
                while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == WM_HOTKEY:
                        try:
                            self.callback()
                        except Exception:
                            log.exception("Callback do atalho falhou")
            finally:
                user32.UnregisterHotKey(None, hk_id)

        self._thread = threading.Thread(target=run, name="argus-hotkey", daemon=True)
        self._thread.start()
        ready.wait(2)
        return not self.error

    def stop(self) -> None:
        if self._thread is not None and self._thread_id and sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(1)
        self._thread = None
