"""Painel "Leitura da partida": tópicos por seção recolhível (Rumo · Estrutura e planos · Foco ·
Padrões · Lances usados), com ícone e cor discretos pelo tom (bom/ruim para você, alerta, info).

A leitura (``argus.chess.game_reading.read_game``) é rápida e roda na thread da UI (o replay da
partida fica em cache: uma parcial do motor não refaz o replay); ``request`` limita o recálculo a
~4×/s quando chegam atualizações parciais do motor (as urgentes — posição nova, análise final —
passam na hora). Se a leitura começou no meio da partida (Monitor ligado depois, reancoragem), o
cabeçalho diz desde que lance as contagens valem.
"""

from __future__ import annotations

import html
import logging
import time
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from argus.chess.game_reading import SECTIONS, GameReading, ReadingItem, Section, Tone

log = logging.getLogger(__name__)

TONE_STYLE = {
    Tone.GOOD: ("▲", "#3fb950"),
    Tone.BAD: ("▼", "#f0564f"),
    Tone.WARN: ("◆", "#e6b450"),
    Tone.INFO: ("•", "#8b97a5"),
}
SECTION_HINT = {
    Section.RUMO: "Tendência da avaliação nos últimos lances e para onde leva a linha principal do motor",
    Section.ESTRUTURA: "Abertura, estrutura de peões reconhecida, planos típicos e se cada lado os segue",
    Section.FOCO: "Ala dos lances recentes, ataque ao rei, roques opostos, colunas e casas fortes",
    Section.PADROES: "Motivos reconhecidos (fianchetto, minoria, sacrifício de qualidade…) e tipos de lance",
    Section.LANCES: "Quantos lances de cada peça, capturas, xeques e roque de cada lado",
}
MIN_INTERVAL_S = 0.25  # no máximo ~4 leituras por segundo com atualizações parciais


def item_html(it: ReadingItem, show_detail: bool = True) -> str:
    icon, color = TONE_STYLE[it.tone]
    body = f"<span style='color:{color}'>{icon}</span>&nbsp;{html.escape(it.text)}"
    if show_detail and it.detail:
        extra = "<br>".join(html.escape(d) for d in it.detail)
        body += f"<br><span style='color:#8b97a5; font-size:9pt'>{extra}</span>"
    return body


class _SectionBox(QWidget):
    def __init__(self, section: Section, collapsed: bool) -> None:
        super().__init__()
        self.section = section
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(2)
        self.header = QToolButton()
        self.header.setCheckable(True)
        self.header.setChecked(not collapsed)
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setArrowType(Qt.ArrowType.RightArrow if collapsed else Qt.ArrowType.DownArrow)
        self.header.setAutoRaise(True)
        self.header.setToolTip(SECTION_HINT[section])
        self.header.setStyleSheet("QToolButton { font-weight: 700; border: none; }")
        self.header.toggled.connect(self._toggled)
        lay.addWidget(self.header)
        self.body = QWidget()
        self.body_lay = QVBoxLayout(self.body)
        self.body_lay.setContentsMargins(14, 0, 0, 4)
        self.body_lay.setSpacing(3)
        lay.addWidget(self.body)
        self.body.setVisible(not collapsed)
        self.empty = QLabel("Nada detectado com segurança")
        self.empty.setObjectName("Muted")
        self.body_lay.addWidget(self.empty)
        self.labels: list[QLabel] = []  # reaproveitados a cada leitura (sem recriar widgets a 4 Hz)
        self.items: list[ReadingItem] = []
        self.set_items([])

    @property
    def collapsed(self) -> bool:
        return not self.header.isChecked()

    def _toggled(self, on: bool) -> None:
        self.header.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        self.body.setVisible(on)

    def set_items(self, items: list[ReadingItem]) -> None:
        self.items = items
        self.header.setText(f"{self.section.value} ({len(items)})")
        self.empty.setVisible(not items)
        while len(self.labels) < len(items):
            lbl = QLabel()
            lbl.setTextFormat(Qt.TextFormat.RichText)
            lbl.setWordWrap(True)
            lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.labels.append(lbl)
            self.body_lay.addWidget(lbl)
        for i, lbl in enumerate(self.labels):
            if i < len(items):
                lbl.setText(item_html(items[i]))
                lbl.setVisible(True)
            else:
                lbl.setText("")
                lbl.setVisible(False)

    def texts(self) -> list[str]:
        return [it.text for it in self.items]


class ReadingPanel(QFrame):
    """Mostra uma ``GameReading``; ``request`` agenda o recálculo respeitando ``MIN_INTERVAL_S``."""

    def __init__(
        self,
        title: str = "Leitura da partida",
        scroll: bool = False,
        collapsed: tuple[Section, ...] = (Section.LANCES,),
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.reading: GameReading | None = None
        self.runs = 0  # quantas leituras foram calculadas (diagnóstico/testes)
        self.last_ms = 0.0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        head = QHBoxLayout()
        self.title = QLabel(f"<b>{html.escape(title)}</b>" if title else "")
        self.title.setVisible(bool(title))
        head.addWidget(self.title)
        head.addStretch(1)
        self.status = QLabel("")
        self.status.setObjectName("Muted")
        head.addWidget(self.status)
        lay.addLayout(head)
        self.note = QLabel("Aguardando a posição…")
        self.note.setObjectName("Muted")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        host = QWidget()
        host_lay = QVBoxLayout(host)
        host_lay.setContentsMargins(0, 0, 4, 0)
        host_lay.setSpacing(0)
        self.sections: dict[Section, _SectionBox] = {}
        for sec in SECTIONS:
            box = _SectionBox(sec, sec in collapsed)
            self.sections[sec] = box
            host_lay.addWidget(box)
        host_lay.addStretch(1)
        if scroll:
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.Shape.NoFrame)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            area.setWidget(host)
            lay.addWidget(area, 1)
        else:
            lay.addWidget(host)
        self._pending: Callable[[], GameReading | None] | None = None
        self._last_run = -1e9
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._run)

    # ------------------------------------------------------------------ dados
    def clear(self, text: str = "") -> None:
        self.reading = None
        self.note.setText(text)
        self.note.setVisible(bool(text))
        self.status.setText("")
        for box in self.sections.values():
            box.set_items([])

    def set_reading(self, reading: GameReading | None) -> None:
        if reading is None:
            self.clear("Sem posição para ler")
            return
        self.reading = reading
        self.note.setVisible(False)
        grouped = reading.by_section()
        for sec, box in self.sections.items():
            box.set_items(grouped[sec])
        since = "" if reading.tracked_from is None else f" · desde o lance {reading.tracked_from}"
        self.status.setText(f"{reading.phase}{since} · {self.last_ms:.0f} ms")
        tip = (
            "Leitura por regras explícitas (sem motor); a tendência e a projeção usam as análises já "
            "calculadas pelo Stockfish"
        )
        if reading.tracked_from is not None:
            tip += (
                f". O acompanhamento começou no lance {reading.tracked_from}: contagens, planos e "
                "roques consideram só os lances desde ali"
            )
        self.status.setToolTip(tip)

    def texts(self, section: Section | None = None) -> list[str]:
        if section is not None:
            return self.sections[section].texts()
        return [t for box in self.sections.values() for t in box.texts()]

    # ---------------------------------------------------------- recálculo
    def request(self, compute: Callable[[], GameReading | None], urgent: bool = False) -> None:
        """Agenda uma leitura: urgente = agora; senão no máximo uma a cada ``MIN_INTERVAL_S``."""
        self._pending = compute
        elapsed = time.monotonic() - self._last_run
        if urgent or elapsed >= MIN_INTERVAL_S:
            self._run()
        elif not self._timer.isActive():
            self._timer.start(max(1, int((MIN_INTERVAL_S - elapsed) * 1000)))

    def _run(self) -> None:
        self._timer.stop()
        compute, self._pending = self._pending, None
        if compute is None:
            return
        self._last_run = time.monotonic()
        t0 = time.perf_counter()
        try:
            reading = compute()
        except Exception:  # a leitura nunca pode derrubar a página
            log.exception("Falha na leitura da partida")
            return
        self.runs += 1
        self.last_ms = (time.perf_counter() - t0) * 1000
        self.set_reading(reading)
