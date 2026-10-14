"""Painel de lances candidatos: opções por tipo de jogada + lista com probabilidades.

Usado no Monitor (você escolhe e joga no seu tabuleiro) e no Laboratório (mostra a chance de o
nível do agente sortear cada lance; no modo "Você escolhe", o lance clicado é executado pelo
agente no tabuleiro do próprio laboratório).
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from argus.chess.candidates import OPTION_HINT, MoveCandidate, Option
from argus.chess.coach import MoveQuality

QUALITY_COLOR = {
    MoveQuality.BEST: "#3fb950",
    MoveQuality.GOOD: "#7cc7a0",
    MoveQuality.INACCURACY: "#e6b450",
    MoveQuality.MISTAKE: "#f0883e",
    MoveQuality.BLUNDER: "#f0564f",
    MoveQuality.UNKNOWN: "#8b97a5",
}
# Uma cor por candidato (mesma cor na lista e na seta do tabuleiro); 1º = ciano do ARGUS.
CANDIDATE_COLORS = (
    "#2bd4c4",  # ciano
    "#f0883e",  # laranja
    "#bc8cff",  # roxo
    "#3fb950",  # verde
    "#e6b450",  # amarelo
    "#58a6ff",  # azul
    "#ff7eb6",  # rosa
    "#a5b3c1",  # cinza
)


def candidate_color(rank: int) -> str:
    return CANDIDATE_COLORS[(rank - 1) % len(CANDIDATE_COLORS)]


WDL_TOOLTIP = (
    "Vitória / empate / derrota pelo modelo do Stockfish (UCI_ShowWDL). O modelo supõe que os dois "
    "lados joguem no nível do motor — por isso mostra muito empate em posições equilibradas. "
    "'Pontuação esperada' usa a curva de avaliação do Lichess."
)


class WdlBar(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.wdl: tuple[float, float, float] | None = None
        self.setToolTip(WDL_TOOLTIP)

    def set_wdl(self, wdl: tuple[float, float, float] | None) -> None:
        self.wdl = wdl
        self.update()

    def paintEvent(self, _e: object) -> None:
        p = QPainter(self)
        r = QRectF(self.rect())
        if self.wdl is None:
            p.fillRect(r, QColor("#2a333e"))
            return
        x = r.x()
        for frac, color in zip(self.wdl, ("#e8edf2", "#6e7a87", "#20262e"), strict=True):
            w = r.width() * frac
            p.fillRect(QRectF(x, r.y(), w, r.height()), QColor(color))
            x += w


class _Row(QWidget):
    def __init__(self, c: MoveCandidate, show_pick: bool, allow_play: bool, panel: CandidatesPanel) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        top = QHBoxLayout()
        color = QUALITY_COLOR[c.quality]
        head = QLabel(
            f"<span style='color:{candidate_color(c.rank)}; font-size:14pt'>●</span> "
            f"<b>{c.rank}. {c.san}</b> &nbsp; {c.eval_text()} · {c.expected * 100:.0f}% esperado "
            f"&nbsp;<span style='color:{color}'>{c.quality.value}</span>"
        )
        head.setTextFormat(Qt.TextFormat.RichText)
        head.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        top.addWidget(head, 1)
        if show_pick and c.pick_probability is not None:
            pick = QLabel(f"nível: {c.pick_probability * 100:.0f}%")
            pick.setObjectName("Muted")
            pick.setToolTip("Chance de o nível do agente sortear este lance")
            top.addWidget(pick)
        if allow_play:
            self.play = QPushButton("Jogar")
            self.play.setEnabled(panel.play_enabled)
            self.play.clicked.connect(lambda: panel.playRequested.emit(c.move_uci))
            top.addWidget(self.play)
        lay.addLayout(top)
        bar = WdlBar()
        bar.set_wdl(c.wdl)
        lay.addWidget(bar)
        full = f"{c.wdl_text()} · {c.tags_text()}\nplano: {c.plan_text(12)}"
        for text in (f"{c.wdl_text()} · {c.tags_text()}", f"plano: {c.plan_text()}"):
            sub = QLabel(text)  # sem quebra: altura fixa por linha; texto completo no tooltip
            sub.setObjectName("Muted")
            sub.setToolTip(full)
            sub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            lay.addWidget(sub)


class CandidatesPanel(QFrame):
    selected = Signal(str)  # uci do lance clicado (seta no tabuleiro)
    playRequested = Signal(str)  # uci (somente no laboratório, modo "Você escolhe")

    def __init__(
        self,
        title: str = "Lances candidatos",
        show_pick: bool = False,
        allow_play: bool = False,
        parent: QWidget | None = None,
        play_hint: str = " 'Jogar' faz o agente executá-lo.",
    ) -> None:
        super().__init__(parent)
        self.play_hint = play_hint
        self.show_pick = show_pick
        self.allow_play = allow_play
        self.play_enabled = False
        self.candidates: tuple[MoveCandidate, ...] = ()
        self.chosen: str | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel(f"<b>{title}</b>")
        lay.addWidget(self.title)
        self.options_grid = QGridLayout()  # 2×2: cabe no painel lateral sem rolagem horizontal
        self.options_grid.setSpacing(4)
        lay.addLayout(self.options_grid)
        self.option_buttons: dict[Option, QPushButton] = {}
        for i, opt in enumerate(Option):
            btn = QPushButton(opt.value)
            btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            btn.setToolTip(OPTION_HINT[opt])
            btn.setEnabled(False)
            btn.clicked.connect(lambda _=False, o=opt: self._option_clicked(o))
            self.options_grid.addWidget(btn, i // 2, i % 2)
            self.option_buttons[opt] = btn
        self.list = QListWidget()
        self.list.setMinimumHeight(180)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentRowChanged.connect(self._row_changed)
        lay.addWidget(self.list, 1)
        self.hint = QLabel("")
        self.hint.setObjectName("Muted")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)
        self._options: dict[Option, MoveCandidate] = {}

    # --------------------------------------------------------------- dados
    def clear(self, text: str = "") -> None:
        self.candidates = ()
        self._options = {}
        self.chosen = None
        self.list.clear()
        for opt, btn in self.option_buttons.items():
            btn.setText(opt.value)
            btn.setEnabled(False)
        self.hint.setText(text)

    def set_candidates(
        self,
        cands: tuple[MoveCandidate, ...],
        options: dict[Option, MoveCandidate],
        title: str | None = None,
    ) -> None:
        if title is not None:
            self.title.setText(f"<b>{title}</b>")
        keep = self.chosen if any(c.move_uci == self.chosen for c in cands) else None
        self.candidates = cands
        self._options = options
        self.list.blockSignals(True)
        self.list.clear()
        for c in cands:
            item = QListWidgetItem()
            row = _Row(c, self.show_pick, self.allow_play, self)
            item.setSizeHint(row.sizeHint())
            item.setData(Qt.ItemDataRole.UserRole, c.move_uci)
            self.list.addItem(item)
            self.list.setItemWidget(item, row)
        self.chosen = keep
        if keep is not None:
            self.list.setCurrentRow(next(i for i, c in enumerate(cands) if c.move_uci == keep))
        self.list.blockSignals(False)
        for opt, btn in self.option_buttons.items():
            oc = options.get(opt)
            btn.setEnabled(oc is not None)
            btn.setText(f"{opt.value}: {oc.san}" if oc is not None else opt.value)
            btn.setToolTip(
                f"{OPTION_HINT[opt]}\n{oc.san}: {oc.eval_text()} · {oc.wdl_text()}"
                if oc
                else OPTION_HINT[opt]
            )
        self.hint.setText(
            "Clique num lance para ver o plano."
            + (self.play_hint if self.allow_play and self.play_enabled else "")
        )

    def set_play_enabled(self, enabled: bool) -> None:
        self.play_enabled = enabled
        for i in range(self.list.count()):
            row = self.list.itemWidget(self.list.item(i))
            btn = getattr(row, "play", None)
            if btn is not None:
                btn.setEnabled(enabled)

    def chosen_candidate(self) -> MoveCandidate | None:
        return next((c for c in self.candidates if c.move_uci == self.chosen), None)

    # ------------------------------------------------------------- eventos
    def _row_changed(self, row: int) -> None:
        if 0 <= row < len(self.candidates):
            self.chosen = self.candidates[row].move_uci
            self.selected.emit(self.chosen)

    def _option_clicked(self, opt: Option) -> None:
        c = self._options.get(opt)
        if c is None:
            return
        idx = next(i for i, x in enumerate(self.candidates) if x.move_uci == c.move_uci)
        self.list.setCurrentRow(idx)
        self.chosen = c.move_uci
        self.selected.emit(c.move_uci)
