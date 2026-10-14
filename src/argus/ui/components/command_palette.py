"""Paleta de comandos (Ctrl+K): popup sem moldura com busca por subsequência pontuada.

A busca ignora maiúsculas e acentos ("configuracoes" acha "Configurações"). A pontuação
favorece início do texto, início de palavra e letras contíguas, e penaliza buracos —
programação dinâmica O(|consulta|·|texto|), com as posições casadas para destacar.
"""

from __future__ import annotations

import html
import math
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

PREFIX_BONUS = 6.0  # casou o 1º caractere do texto
WORD_BONUS = 4.0  # casou o início de uma palavra
CONTIG_BONUS = 4.5  # casou logo depois do anterior (vale mais que pular para outra palavra)
GAP_PENALTY = 0.2  # por caractere pulado entre dois casamentos
LEAD_PENALTY = 0.05  # por caractere antes do primeiro casamento
KEYWORD_PENALTY = 2.0  # casar só pelas palavras-chave vale menos que pelo rótulo


def fold(text: str) -> str:
    """Minúsculas sem acentos (mesmo comprimento do texto original para letras latinas)."""
    out = []
    for ch in text:
        base = unicodedata.normalize("NFD", ch)
        stripped = "".join(c for c in base if not unicodedata.combining(c))
        out.append((stripped or ch)[0].lower())
    return "".join(out)


@dataclass(frozen=True)
class Match:
    score: float
    positions: tuple[int, ...]  # índices casados no texto


def fuzzy_match(query: str, text: str) -> Match | None:
    """Melhor casamento de ``query`` como subsequência de ``text`` (``None`` se não é subsequência)."""
    q = fold(query).replace(" ", "")
    t = fold(text)
    if not q:
        return Match(0.0, ())
    n, m = len(t), len(q)
    if m > n:
        return None
    neg = -math.inf
    bonus = [
        1.0 + (PREFIX_BONUS if j == 0 else WORD_BONUS if not t[j - 1].isalnum() and t[j].isalnum() else 0.0)
        for j in range(n)
    ]
    # best[i][j]: melhor pontuação com q[i] casado em t[j]; back[i][j]: posição de q[i-1]
    best = [[neg] * n for _ in range(m)]
    back = [[-1] * n for _ in range(m)]
    for j in range(n):
        if t[j] == q[0]:
            best[0][j] = bonus[j] - LEAD_PENALTY * j
    for i in range(1, m):
        prev = best[i - 1]
        run, run_k = neg, -1  # melhor prev[k] - GAP*(j-k-1) para k <= j-2
        for j in range(n):
            if j >= 2:
                cand = prev[j - 2] - GAP_PENALTY
                run -= GAP_PENALTY
                if cand > run:
                    run, run_k = cand, j - 2
            if t[j] != q[i]:
                continue
            contig = prev[j - 1] + CONTIG_BONUS if j >= 1 else neg
            if contig >= run and contig > neg:
                best[i][j], back[i][j] = bonus[j] + contig, j - 1
            elif run > neg:
                best[i][j], back[i][j] = bonus[j] + run, run_k
    last = best[m - 1]
    j = max(range(n), key=lambda k: last[k])
    if last[j] == neg:
        return None
    score = last[j]
    pos = [j]
    for i in range(m - 1, 0, -1):
        j = back[i][j]
        pos.append(j)
    return Match(score, tuple(reversed(pos)))


@dataclass(frozen=True)
class Command:
    id: str
    label: str
    run: Callable[[], None]
    shortcut: str = ""
    kind: str = "ação"  # "ação" | "página"
    keywords: str = ""


def rank(query: str, commands: Sequence[Command]) -> list[tuple[Command, Match]]:
    """Comandos que casam com ``query``, melhores primeiro (consulta vazia: ordem original)."""
    scored: list[tuple[float, int, int, Command, Match]] = []
    for idx, c in enumerate(commands):
        m = fuzzy_match(query, c.label)
        if m is None and c.keywords:
            km = fuzzy_match(query, c.keywords)
            if km is not None:
                m = Match(km.score - KEYWORD_PENALTY, ())
        if m is None:
            continue
        scored.append((-m.score, len(c.label), idx, c, m))
    if not fold(query).strip():
        scored.sort(key=lambda t: t[2])
    else:
        scored.sort(key=lambda t: (t[0], t[1], t[2]))
    return [(c, m) for _s, _n, _i, c, m in scored]


def _highlight(label: str, positions: tuple[int, ...]) -> str:
    marks = set(positions)
    return "".join(
        f"<b style='color:#2bd4c4'>{html.escape(ch)}</b>" if i in marks else html.escape(ch)
        for i, ch in enumerate(label)
    )


class CommandPalette(QFrame):
    """Popup: campo de busca + lista. Setas navegam, Enter executa, Esc fecha."""

    executed = Signal(str)  # id do comando executado

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("CommandPalette")
        self.setStyleSheet(
            "QFrame#CommandPalette { border: 1px solid #2bd4c4; border-radius: 10px; }"
            "QLineEdit { font-size: 13pt; padding: 8px; }"
        )
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(
            "Digite um comando ou uma página…  (↑↓ escolhe · Enter executa · Esc fecha)"
        )
        self.edit.textChanged.connect(self._refresh)
        self.edit.installEventFilter(self)
        lay.addWidget(self.edit)
        self.list = QListWidget()
        self.list.setMinimumHeight(320)
        self.list.itemActivated.connect(lambda _it: self.activate_current())
        self.list.itemClicked.connect(lambda _it: self.activate_current())
        lay.addWidget(self.list)
        self.empty = QLabel("Nenhum comando encontrado")
        self.empty.setObjectName("Muted")
        self.empty.hide()
        lay.addWidget(self.empty)
        self._commands: list[Command] = []
        self._shown: list[Command] = []

    # ------------------------------------------------------------------ API
    def open(self, commands: Sequence[Command], anchor: QWidget | None = None) -> None:
        self._commands = list(commands)
        self.edit.blockSignals(True)
        self.edit.clear()
        self.edit.blockSignals(False)
        self._refresh()
        ref = anchor or self.parentWidget()
        self.adjustSize()
        if ref is not None:
            top_left = ref.mapToGlobal(QPoint(0, 0))
            x = top_left.x() + max(0, (ref.width() - self.width()) // 2)
            self.move(x, top_left.y() + 60)
        self.show()
        self.raise_()
        self.activateWindow()
        self.edit.setFocus(Qt.FocusReason.PopupFocusReason)

    def set_query(self, text: str) -> None:
        self.edit.setText(text)

    def visible_ids(self) -> list[str]:
        return [c.id for c in self._shown]

    def current(self) -> Command | None:
        row = self.list.currentRow()
        return self._shown[row] if 0 <= row < len(self._shown) else None

    def activate_current(self) -> None:
        cmd = self.current()
        if cmd is None:
            return
        self.close()  # fecha ANTES: a ação pode abrir diálogos ou mudar de página
        cmd.run()
        self.executed.emit(cmd.id)

    # -------------------------------------------------------------- interno
    def _refresh(self) -> None:
        self.list.clear()
        results = rank(self.edit.text(), self._commands)
        self._shown = [c for c, _m in results]
        for cmd, match in results:
            item = QListWidgetItem()
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(8, 4, 8, 4)
            left = QLabel(_highlight(cmd.label, match.positions))
            left.setTextFormat(Qt.TextFormat.RichText)
            rl.addWidget(left, 1)
            right = QLabel(" · ".join(p for p in (cmd.kind, cmd.shortcut) if p))
            right.setObjectName("Muted")
            rl.addWidget(right)
            item.setSizeHint(row.sizeHint())
            item.setData(Qt.ItemDataRole.UserRole, cmd.id)
            item.setToolTip(cmd.label)
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
        self.empty.setVisible(not results)
        if results:
            self.list.setCurrentRow(0)

    def _move(self, delta: int) -> None:
        n = self.list.count()
        if n:
            self.list.setCurrentRow((self.list.currentRow() + delta) % n)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self.edit and event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            key = event.key()
            if key == Qt.Key.Key_Down:
                self._move(1)
                return True
            if key == Qt.Key.Key_Up:
                self._move(-1)
                return True
            if key in (Qt.Key.Key_PageDown, Qt.Key.Key_PageUp):
                self._move(5 if key == Qt.Key.Key_PageDown else -5)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.activate_current()
                return True
            if key == Qt.Key.Key_Escape:
                self.close()
                return True
        return super().eventFilter(obj, event)
