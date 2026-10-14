"""Registro de AÇÕES do ARGUS e atalhos configuráveis (dentro do app e, opt-in, globais no Windows).

Cada ação tem id estável, rótulo, atalho padrão e se pode virar atalho GLOBAL. As
sobrescritas do usuário ficam em ``settings.extra["bindings"]`` como
``{action_id: {"seq": "Ctrl+...", "global": bool}}`` (``seq`` vazio = sem atalho).

Os atalhos fixos (PARAR: F12, Ctrl+Shift+X, Ctrl+. e Ctrl+1..9 das páginas) não são
configuráveis e contam como conflito. Todo atalho, interno ou global, só dispara uma ação do
próprio ARGUS: nada é digitado, clicado ou enviado a outras janelas.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QWidget

from argus.ui.hotkeys import GlobalHotkey, parse_hotkey

log = logging.getLogger(__name__)

SETTINGS_KEY = "bindings"


@dataclass(frozen=True)
class Action:
    id: str
    label: str
    default: str  # texto PortableText do QKeySequence; "" = sem atalho
    can_be_global: bool = False
    keywords: str = ""  # termos extras para a busca da paleta de comandos


ACTIONS: tuple[Action, ...] = (
    Action("select_region", "Selecionar região", "Ctrl+R", True, "capturar área tela recorte"),
    Action(
        "find_board", "Achar tabuleiro automaticamente", "Ctrl+Shift+F", True, "detectar procurar localizar"
    ),
    Action(
        "toggle_analysis", "Iniciar/parar análise", "Ctrl+Return", True, "começar observar monitor sessão"
    ),
    Action("pause_resume", "Pausar/retomar", "Ctrl+P", True, "pausa continuar"),
    Action("flip_orientation", "Inverter orientação", "Ctrl+I", False, "virar girar lado brancas pretas"),
    Action("open_in_planner", "Abrir posição no Planejador", "Ctrl+L", False, "planejar plano"),
    Action("new_lab_game", "Nova partida no Laboratório", "Ctrl+N", False, "jogo sandbox reiniciar"),
    Action("command_palette", "Paleta de comandos", "Ctrl+K", False, "buscar comandos"),
    Action("export_pgn", "Exportar PGN", "Ctrl+E", False, "salvar partida arquivo"),
    Action("toggle_watch", "Alternar modo vigia", "Ctrl+Shift+V", True, "vigiar automático tela"),
)
ACTIONS_BY_ID = {a.id: a for a in ACTIONS}


def fixed_shortcuts(n_pages: int) -> dict[str, str]:
    """Atalhos fixos (não configuráveis): sequência normalizada -> o que fazem."""
    out = {seq: "PARAR (emergência)" for seq in ("F12", "Ctrl+Shift+X", "Ctrl+.")}
    for i in range(1, min(n_pages, 9) + 1):
        out[f"Ctrl+{i}"] = f"ir para a página {i}"
    return out


@dataclass(frozen=True)
class Binding:
    seq: str  # normalizado ("" = sem atalho)
    is_global: bool = False


def normalize(seq: str) -> str | None:
    """Texto -> sequência normalizada (PortableText); "" fica ""; ``None`` se inválida.

    Inválidas: texto que o Qt não entende, mais de um acorde ("Ctrl+K, Ctrl+S") e tecla
    comum sem Ctrl/Alt/Meta (um atalho de aplicativo "A" impediria digitar a letra A);
    teclas F1–F35, Pause e Print valem sozinhas.
    """
    text = (seq or "").strip()
    if not text:
        return ""
    ks = QKeySequence.fromString(text, QKeySequence.SequenceFormat.PortableText)
    if ks.count() != 1 or ks.isEmpty():
        return None
    combo = ks[0]  # type: ignore[index]  # QKeyCombination (os stubs não declaram __getitem__)
    key = combo.key()
    if key == Qt.Key.Key_unknown or key in (
        Qt.Key.Key_Control,
        Qt.Key.Key_Shift,
        Qt.Key.Key_Alt,
        Qt.Key.Key_Meta,
    ):
        return None
    # Shift sozinho não basta: "Shift+A" impediria digitar "A" maiúsculo em qualquer campo.
    strong = combo.keyboardModifiers() & ~(
        Qt.KeyboardModifier.KeypadModifier | Qt.KeyboardModifier.ShiftModifier
    )
    is_fkey = Qt.Key.Key_F1.value <= key.value <= Qt.Key.Key_F35.value
    special = key in (Qt.Key.Key_Pause, Qt.Key.Key_Print)
    if strong == Qt.KeyboardModifier.NoModifier and not (is_fkey or special):
        return None
    out = ks.toString(QKeySequence.SequenceFormat.PortableText)
    return out or None


def overrides_from(extra: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    raw = extra.get(SETTINGS_KEY)
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if k in ACTIONS_BY_ID and isinstance(v, dict)}


def effective_bindings(extra: Mapping[str, Any]) -> dict[str, Binding]:
    """Padrões + sobrescritas do usuário. Sequências inválidas ficam como texto bruto (ver ``problems``)."""
    ov = overrides_from(extra)
    out: dict[str, Binding] = {}
    for a in ACTIONS:
        o = ov.get(a.id, {})
        seq = o.get("seq", a.default)
        seq = seq if isinstance(seq, str) else a.default
        norm = normalize(seq)
        is_global = bool(o.get("global", False)) and a.can_be_global
        out[a.id] = Binding(norm if norm is not None else seq.strip(), is_global)
    return out


@dataclass(frozen=True)
class Problem:
    action_id: str
    kind: str  # "invalid" | "conflict" | "reserved" | "global"
    message: str


def problems(bindings: Mapping[str, Binding], fixed: Mapping[str, str]) -> list[Problem]:
    """Sequências inválidas, colisões entre ações e com atalhos fixos (a 1ª ação na ordem mantém)."""
    out: list[Problem] = []
    owner: dict[str, str] = {}
    for a in ACTIONS:
        b = bindings.get(a.id)
        if b is None or not b.seq:
            continue
        if normalize(b.seq) is None:
            out.append(
                Problem(
                    a.id, "invalid", f"“{a.label}”: atalho inválido “{b.seq}” (use Ctrl/Alt/Shift + tecla)"
                )
            )
            continue
        if b.seq in fixed:
            out.append(Problem(a.id, "reserved", f"“{a.label}”: {b.seq} é fixo ({fixed[b.seq]})"))
            continue
        if b.seq in owner:
            first = ACTIONS_BY_ID[owner[b.seq]].label
            out.append(Problem(a.id, "conflict", f"“{a.label}”: {b.seq} já é de “{first}”"))
            continue
        owner[b.seq] = a.id
    return out


def to_settings(bindings: Mapping[str, Binding]) -> dict[str, dict[str, Any]]:
    """Só o que difere do padrão vai para ``settings.extra["bindings"]``."""
    out: dict[str, dict[str, Any]] = {}
    for a in ACTIONS:
        b = bindings.get(a.id)
        if b is None:
            continue
        if b.seq != a.default or b.is_global:
            out[a.id] = {"seq": b.seq, "global": bool(b.is_global and a.can_be_global)}
    return out


class ShortcutManager(QObject):
    """Cria/recria ``QShortcut`` (contexto de aplicativo) e atalhos globais a partir das preferências.

    ``handlers`` mapeia id da ação -> função (sempre executada na thread da UI). Problemas
    (inválidos, conflitos, global indisponível) são registrados no log e emitidos em ``warning``.
    """

    warning = Signal(str)
    triggered = Signal(str)  # id da ação disparada (por atalho interno, global ou ``trigger``)
    _globalFired = Signal(str)  # thread do atalho global -> thread da UI

    def __init__(
        self,
        parent: QWidget,
        handlers: Mapping[str, Callable[[], None]],
        fixed: Mapping[str, str],
        hotkey_factory: Callable[[str, Callable[[], None]], GlobalHotkey] = GlobalHotkey,
    ) -> None:
        super().__init__(parent)
        self._parent = parent
        self.handlers = dict(handlers)
        self.fixed = dict(fixed)
        self._hotkey_factory = hotkey_factory
        self._shortcuts: dict[str, QShortcut] = {}
        self._globals: dict[str, GlobalHotkey] = {}
        self.bindings: dict[str, Binding] = {}
        self.active_globals: list[str] = []
        self.last_problems: list[Problem] = []
        self._globalFired.connect(self.trigger, Qt.ConnectionType.QueuedConnection)

    # ------------------------------------------------------------------ API
    def apply(self, extra: Mapping[str, Any]) -> list[Problem]:
        """(Re)cria todos os atalhos a partir de ``extra`` — vale na hora, sem reiniciar."""
        self.clear()
        self.bindings = effective_bindings(extra)
        found = problems(self.bindings, self.fixed)
        skip = {p.action_id for p in found}
        for a in ACTIONS:
            b = self.bindings[a.id]
            if not b.seq or a.id in skip or a.id not in self.handlers:
                continue
            sc = QShortcut(QKeySequence(b.seq), self._parent)
            sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
            sc.activated.connect(functools.partial(self.trigger, a.id))
            self._shortcuts[a.id] = sc
            if b.is_global:
                hk = self._hotkey_factory(b.seq, functools.partial(self._globalFired.emit, a.id))
                if hk.start():
                    self._globals[a.id] = hk
                    self.active_globals.append(a.id)
                else:
                    found.append(Problem(a.id, "global", f"“{a.label}” global: {hk.error}"))
        for p in found:
            log.warning("Atalho: %s", p.message)
            self.warning.emit(p.message)
        self.last_problems = found
        return found

    def sequence(self, action_id: str) -> str:
        """Atalho ATIVO da ação ("" se nenhum ou desativado por problema)."""
        sc = self._shortcuts.get(action_id)
        return sc.key().toString(QKeySequence.SequenceFormat.PortableText) if sc is not None else ""

    def trigger(self, action_id: str) -> None:
        fn = self.handlers.get(action_id)
        if fn is None:
            return
        self.triggered.emit(action_id)
        try:
            fn()
        except Exception:
            log.exception("Ação %s falhou", action_id)
            self.warning.emit(
                f"A ação “{ACTIONS_BY_ID.get(action_id, Action(action_id, action_id, '')).label}” falhou"
            )

    def clear(self) -> None:
        for sc in self._shortcuts.values():
            sc.setEnabled(False)
            sc.setParent(None)
            sc.deleteLater()
        self._shortcuts.clear()
        self.stop_globals()

    def stop_globals(self) -> None:
        for hk in self._globals.values():
            hk.stop()
        self._globals.clear()
        self.active_globals = []


def global_supported(seq: str) -> bool:
    """A sequência é registrável como atalho global do Windows (teclas conhecidas)?"""
    try:
        parse_hotkey(seq)
    except ValueError:
        return False
    return True
