"""Atalho GLOBAL de emergência (opt-in) para PARAR — Windows via ``RegisterHotKey``.

Registra exclusivamente a combinação configurada; não é um keylogger: nenhuma outra tecla
é observada. Em outros sistemas, apenas os atalhos internos da janela funcionam.
Estado de validação: não testado em desktop Windows nesta infraestrutura.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)

MOD = {"ALT": 0x0001, "CTRL": 0x0002, "SHIFT": 0x0004, "WIN": 0x0008}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


def parse_hotkey(text: str) -> tuple[int, int]:
    """ "Ctrl+Alt+F12" -> (modificadores, virtual-key)."""
    mods = 0
    vk = 0
    for part in [p.strip().upper() for p in text.split("+") if p.strip()]:
        if part in MOD:
            mods |= MOD[part]
        elif part.startswith("F") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            vk = 0x70 + int(part[1:]) - 1
        elif len(part) == 1 and part.isalnum():
            vk = ord(part)
        elif part in ("PAUSE", "BREAK"):
            vk = 0x13
        elif part in ("ESC", "ESCAPE"):
            vk = 0x1B
        else:
            raise ValueError(f"Tecla não suportada: {part}")
    if vk == 0:
        raise ValueError("Atalho sem tecla principal")
    return mods, vk


class GlobalHotkey:
    def __init__(self, combo: str, callback: Callable[[], None]) -> None:
        self.combo = combo
        self.callback = callback
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self.error = ""

    @property
    def supported(self) -> bool:
        return sys.platform == "win32"

    def start(self) -> bool:
        if not self.supported:
            self.error = "Atalho global disponível apenas no Windows"
            return False
        mods, vk = parse_hotkey(self.combo)
        ready = threading.Event()

        def run() -> None:
            assert sys.platform == "win32"
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._thread_id = kernel32.GetCurrentThreadId()
            if not user32.RegisterHotKey(None, 1, mods | MOD_NOREPEAT, vk):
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
                user32.UnregisterHotKey(None, 1)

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
