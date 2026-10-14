"""Análise: importa partidas (PGN ou histórico), analisa em segundo plano com um Stockfish próprio
e mostra precisão, erros por fase/categoria/abertura, gráfico de avaliação e o plano de treino.

Só analisa partidas já jogadas que o usuário trouxe; nada é desenhado sobre telas de terceiros.
"""

from __future__ import annotations

import datetime as _dt
import logging
import threading
import time
from pathlib import Path

import chess
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from argus.analysis.batch import BatchReport, Moment, analyze_pgn_text, scan_players
from argus.analysis.export import export_report
from argus.analysis.game_report import AnalysisCache, GameReport, MoveAnalysis, Phase
from argus.analysis.training import TrainingPlan, training_plan
from argus.chess.coach import MATE_CP, MoveQuality
from argus.chess.human_model import HumanModel, MaiaModel
from argus.chess.maia import available_ratings
from argus.chess.stockfish_client import StockfishClient
from argus.domain.types import Orientation
from argus.storage.progress import ProgressStore
from argus.storage.sqlite import SessionRecord
from argus.ui.components.chess_board_widget import BoardArrow, ChessBoardWidget
from argus.ui.components.eval_chart import ChartMarker, EvalChart
from argus.ui.icons import icon
from argus.ui.session_manager import SessionManager

log = logging.getLogger(__name__)

QUALITY_COLORS: dict[MoveQuality, str | None] = {
    MoveQuality.BEST: "#3fb950",
    MoveQuality.GOOD: None,  # cor normal do texto
    MoveQuality.INACCURACY: "#e6b450",
    MoveQuality.MISTAKE: "#f0883e",
    MoveQuality.BLUNDER: "#f0564f",
    MoveQuality.UNKNOWN: "#8b97a5",
}
BEST_ARROW = "#3fb950"
MULTIPV = 2
MAX_HISTORY = 100


def _num(v: float | None, digits: int = 0, suffix: str = "") -> str:
    if v is None:
        return "—"
    return f"{v:.{digits}f}".replace(".", ",") + suffix


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def eval_text(v: int | None) -> str:
    """Avaliação em peões (sinal na perspectiva indicada pelo chamador), ou mate."""
    if v is None:
        return "—"
    if abs(v) >= MATE_CP - 1000:
        n = (MATE_CP - abs(v)) // 10
        return f"#{n}" if v > 0 else f"#-{n}"
    return ("+" if v > 0 else "") + _num(v / 100, 2)


class _AnalysisBridge(QObject):
    progress = Signal(int, int, str)
    finished = Signal(object)  # BatchReport (thread de análise -> UI)
    failed = Signal(str)
    planDone = Signal(object)  # TrainingPlan
    planFailed = Signal(str)


class StatCard(QFrame):
    """Cartão com um número grande e uma legenda."""

    def __init__(self, caption: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        self.value = QLabel("—")
        self.value.setStyleSheet("font-size: 20pt; font-weight: 800;")
        self.caption = QLabel(caption)
        self.caption.setObjectName("Muted")
        self.hint = QLabel("")
        self.hint.setObjectName("Muted")
        for w in (self.value, self.caption, self.hint):
            lay.addWidget(w)

    def set(self, value: str, hint: str = "") -> None:
        self.value.setText(value)
        self.hint.setText(hint)


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    hh = t.horizontalHeader()
    hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    return t


def _fill(table: QTableWidget, rows: list[list[str]], colors: list[str | None] | None = None) -> None:
    table.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for j, text in enumerate(row):
            item = QTableWidgetItem(text)
            if colors is not None and colors[i]:
                item.setForeground(QColor(colors[i] or ""))
            table.setItem(i, j, item)


class HistoryDialog(QDialog):
    """Escolha das partidas do histórico local (sessões com PGN)."""

    def __init__(self, records: list[SessionRecord], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Partidas do histórico")
        self.records = records
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Marque as sessões cujo PGN deve ser analisado:"))
        self.list = QListWidget()
        for r in records:
            when = _dt.datetime.fromtimestamp(r.started_at).strftime("%d/%m/%Y %H:%M")
            item = QListWidgetItem(f"{when} · {r.mode} · {r.plies} meios-lances · {r.source}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.list.addItem(item)
        lay.addWidget(self.list, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.resize(560, 420)

    def chosen(self) -> list[SessionRecord]:
        return [
            r
            for i, r in enumerate(self.records)
            if (item := self.list.item(i)) is not None and item.checkState() == Qt.CheckState.Checked
        ]


class AnalysisPage(QWidget):
    def __init__(self, sessions: SessionManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.sessions = sessions
        self.services = sessions.services
        self.cache = AnalysisCache()
        self.report: BatchReport | None = None
        self.plan: TrainingPlan | None = None
        self._game: GameReport | None = None
        self._progress_store: ProgressStore | None = None
        self._stop = threading.Event()
        self._plan_stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._plan_thread: threading.Thread | None = None
        self._client: StockfishClient | None = None
        self._client_lock = threading.Lock()
        self._t0 = 0.0
        self._bridge = _AnalysisBridge()
        self._bridge.progress.connect(self._on_progress)
        self._bridge.finished.connect(self._on_finished)
        self._bridge.failed.connect(self._on_failed)
        self._bridge.planDone.connect(self._on_plan)
        self._bridge.planFailed.connect(self._on_plan_failed)

        root = QVBoxLayout(self)
        title = QLabel("Análise de partidas")
        title.setObjectName("Title")
        root.addWidget(title)
        sub = QLabel(
            "Importe partidas já jogadas (PGN ou histórico): o Stockfish avalia cada lance, separa os erros "
            "por fase e categoria e monta um plano de treino com exercícios dos seus erros."
        )
        sub.setObjectName("Subtitle")
        sub.setWordWrap(True)
        root.addWidget(sub)
        top = QHBoxLayout()
        top.addWidget(self._build_source(), 3)
        top.addWidget(self._build_options(), 2)
        root.addLayout(top)

        cards = QHBoxLayout()
        self.card_acc = StatCard("Precisão média")
        self.card_games = StatCard("Partidas")
        self.card_blunders = StatCard("Erros graves")
        self.card_trend = StatCard("Tendência (pontos/partida)")
        for c in (self.card_acc, self.card_games, self.card_blunders, self.card_trend):
            cards.addWidget(c)
        root.addLayout(cards)

        self.tabs = QTabWidget()
        self.tabs.setMinimumHeight(620)
        self.tabs.addTab(self._build_overview(), "Visão geral")
        self.tabs.addTab(self._build_games(), "Partidas e lances")
        self.tabs.addTab(self._build_plan(), "Plano de treino")
        root.addWidget(self.tabs, 1)

        actions = QHBoxLayout()
        self.plan_btn = QPushButton(icon("trophy"), "Criar plano de treino")
        self.plan_btn.clicked.connect(self.create_plan)
        actions.addWidget(self.plan_btn)
        self.export_btn = QPushButton(icon("file"), "Exportar relatório…")
        self.export_btn.clicked.connect(self.export_dialog)
        actions.addWidget(self.export_btn)
        actions.addStretch(1)
        root.addLayout(actions)

        self._scan_timer = QTimer(self)
        self._scan_timer.setSingleShot(True)
        self._scan_timer.setInterval(350)
        self._scan_timer.timeout.connect(self.refresh_players)
        self.pgn_edit.textChanged.connect(self._scan_timer.start)
        self._set_running(False)
        self._show_report()

    # ================================================================ entrada
    def _build_source(self) -> QWidget:
        box = QGroupBox("1. Partidas")
        lay = QVBoxLayout(box)
        row = QHBoxLayout()
        self.open_btn = QPushButton(icon("file"), "Abrir PGN…")
        self.open_btn.clicked.connect(self.open_pgn_dialog)
        row.addWidget(self.open_btn)
        self.history_btn = QPushButton(icon("history"), "Partidas do histórico…")
        self.history_btn.clicked.connect(self.history_dialog)
        row.addWidget(self.history_btn)
        self.clear_btn = QPushButton("Limpar")
        self.clear_btn.clicked.connect(self.clear_pgn)
        row.addWidget(self.clear_btn)
        row.addStretch(1)
        lay.addLayout(row)
        self.pgn_edit: QPlainTextEdit = QPlainTextEdit()
        self.pgn_edit.setObjectName("Mono")
        self.pgn_edit.setPlaceholderText("Cole aqui o PGN (uma ou várias partidas) ou use os botões acima…")
        self.pgn_edit.setMinimumHeight(130)
        lay.addWidget(self.pgn_edit, 1)
        self.games_info = QLabel("Nenhuma partida carregada.")
        self.games_info.setObjectName("Muted")
        self.games_info.setWordWrap(True)
        lay.addWidget(self.games_info)
        return box

    def _build_options(self) -> QWidget:
        box = QGroupBox("2. Análise")
        lay = QVBoxLayout(box)
        form = QFormLayout()
        extra = self.services.settings.extra
        self.player_combo = QComboBox()
        self.player_combo.setMinimumContentsLength(18)
        form.addRow("Jogador", self.player_combo)
        self.time_spin = QDoubleSpinBox()
        self.time_spin.setRange(0.02, 10.0)
        self.time_spin.setDecimals(2)
        self.time_spin.setSingleStep(0.05)
        self.time_spin.setSuffix(" s")
        self.time_spin.setValue(float(extra.get("analysis_time_s", 0.1)))
        self.time_spin.setToolTip("Tempo do Stockfish por posição (cada meio-lance é uma posição)")
        form.addRow("Tempo por lance", self.time_spin)
        self.max_spin = QSpinBox()
        self.max_spin.setRange(1, 1000)
        self.max_spin.setValue(int(extra.get("analysis_max_games", 50)))
        self.max_spin.setToolTip("Analisa no máximo esta quantidade de partidas (na ordem do arquivo)")
        form.addRow("Máx. partidas", self.max_spin)
        lay.addLayout(form)
        self.maia_check = QCheckBox("Estimar a dificuldade dos exercícios com Maia")
        has_maia = bool(available_ratings())
        self.maia_check.setEnabled(has_maia)
        self.maia_check.setChecked(has_maia and bool(extra.get("analysis_use_maia", True)))
        if not has_maia:
            self.maia_check.setToolTip("Maia não instalado: a dificuldade é estimada pela perda")
        lay.addWidget(self.maia_check)
        row = QHBoxLayout()
        self.run_btn = QPushButton(icon("play", "#06201d"), "Analisar")
        self.run_btn.setObjectName("Primary")
        self.run_btn.clicked.connect(self.start_analysis)
        row.addWidget(self.run_btn)
        self.stop_btn = QPushButton(icon("stop", "white"), "Parar")
        self.stop_btn.setObjectName("Danger")
        self.stop_btn.clicked.connect(self.stop_analysis)
        row.addWidget(self.stop_btn)
        lay.addLayout(row)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        lay.addWidget(self.bar)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        lay.addStretch(1)
        return box

    # ============================================================ resultados
    def _build_overview(self) -> QWidget:
        w = QWidget()
        grid = QGridLayout(w)
        self.trend_lbl = QLabel("")
        self.trend_lbl.setObjectName("Muted")
        self.trend_lbl.setWordWrap(True)
        grid.addWidget(self.trend_lbl, 0, 0, 1, 2)
        grid.addWidget(QLabel("<b>Por fase</b>"), 1, 0)
        self.phase_table = _table(["Fase", "Lances", "Perda média (cp)", "Precisão", "Erros"])
        grid.addWidget(self.phase_table, 2, 0)
        grid.addWidget(QLabel("<b>Por categoria de erro</b>"), 1, 1)
        self.cat_table = _table(["Categoria", "Erros", "%", "Perda média (cp)"])
        grid.addWidget(self.cat_table, 2, 1)
        grid.addWidget(QLabel("<b>Por abertura</b>"), 3, 0)
        self.open_table = _table(["Abertura", "Partidas", "Pontos", "Precisão"])
        grid.addWidget(self.open_table, 4, 0)
        grid.addWidget(QLabel("<b>Piores momentos</b> (clique para ver a posição)"), 3, 1)
        self.worst_list = QListWidget()
        self.worst_list.itemActivated.connect(self._open_moment)
        self.worst_list.itemClicked.connect(self._open_moment)
        grid.addWidget(self.worst_list, 4, 1)
        for r in (2, 4):
            grid.setRowStretch(r, 1)
        return w

    def _build_games(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        left = QVBoxLayout()
        left.addWidget(QLabel("<b>Partidas</b>"))
        self.games_list = QListWidget()
        self.games_list.setMinimumWidth(220)
        self.games_list.currentRowChanged.connect(self.select_game)
        left.addWidget(self.games_list, 1)
        lay.addLayout(left, 2)
        mid = QVBoxLayout()
        self.chart = EvalChart()
        self.chart.setMinimumHeight(150)
        mid.addWidget(self.chart)
        self.game_info = QLabel("")
        self.game_info.setObjectName("Muted")
        self.game_info.setWordWrap(True)
        mid.addWidget(self.game_info)
        self.moves_table = _table(["Lance", "Avaliação", "Perda", "Qualidade", "Categoria"])
        self.moves_table.itemSelectionChanged.connect(self._move_selected)
        mid.addWidget(self.moves_table, 1)
        lay.addLayout(mid, 3)
        right = QVBoxLayout()
        self.board = ChessBoardWidget()
        self.board.coordinates = True
        self.board.setMinimumSize(300, 300)
        right.addWidget(self.board, 1)
        self.move_info = QLabel("Clique num lance para ver a posição e o melhor lance.")
        self.move_info.setWordWrap(True)
        self.move_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right.addWidget(self.move_info)
        lay.addLayout(right, 3)
        return w

    def _build_plan(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        how = QLabel(
            "O plano aponta a fase e a categoria de erro mais frequentes (com números) e transforma cada erro "
            "seu de 1,5 peão ou mais num exercício (Jogar & Treinar › Treino dos seus erros). Vale o melhor "
            "lance ou qualquer linha a até 0,5 peão dele."
        )
        how.setObjectName("Muted")
        how.setWordWrap(True)
        lay.addWidget(how)
        self.plan_text = QPlainTextEdit()
        self.plan_text.setReadOnly(True)
        self.plan_text.setPlaceholderText("Analise partidas e clique em “Criar plano de treino”.")
        lay.addWidget(self.plan_text, 1)
        return w

    # ================================================================ fontes
    def set_pgn_text(self, text: str, append: bool = False) -> None:
        if append and self.pgn_edit.toPlainText().strip():
            text = self.pgn_edit.toPlainText().rstrip() + "\n\n" + text
        self.pgn_edit.setPlainText(text)
        self.refresh_players()

    def clear_pgn(self) -> None:
        self.pgn_edit.setPlainText("")

    def load_pgn_file(self, path: str | Path) -> None:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self.status.setText(f"Não foi possível ler o arquivo: {exc}")
            return
        self.set_pgn_text(text)
        self.status.setText(f"Arquivo carregado: {Path(path).name}")

    def open_pgn_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Abrir PGN", "", "PGN (*.pgn);;Todos os arquivos (*)")
        if path:
            self.load_pgn_file(path)

    def history_records(self) -> list[SessionRecord]:
        store = self.sessions.store
        if store is None:
            return []
        return [r for r in store.recent(MAX_HISTORY) if r.pgn.strip() and r.plies > 0]

    def add_history_records(self, records: list[SessionRecord]) -> None:
        if not records:
            self.status.setText("Nenhuma partida do histórico selecionada.")
            return
        self.set_pgn_text("\n\n".join(r.pgn.strip() for r in records) + "\n")
        self.status.setText(
            f"{_plural(len(records), 'partida', 'partidas')} do histórico no texto. O histórico não guarda nomes: "
            "escolha a cor."
        )

    def history_dialog(self) -> None:
        records = self.history_records()
        if not records:
            self.status.setText("O histórico local não tem partidas com lances.")
            return
        dlg = HistoryDialog(records, self)
        if dlg.exec():
            self.add_history_records(dlg.chosen())

    def refresh_players(self) -> None:
        """Lê só os cabeçalhos do PGN e atualiza a lista de jogadores (nomes + cores)."""
        text = self.pgn_edit.toPlainText()
        n_games, names = scan_players(text) if text.strip() else (0, None)
        previous = self.player_combo.currentData()
        remembered = self.services.settings.extra.get("analysis_player")
        self.player_combo.blockSignals(True)
        self.player_combo.clear()
        ranked = names.most_common(40) if names else []
        # dados dos itens: "name:<nome>", "color:white", "color:black" ou "both"
        for name, count in ranked:
            self.player_combo.addItem(f"{name} ({count})", f"name:{name}")
        self.player_combo.addItem("Cor: Brancas", "color:white")
        self.player_combo.addItem("Cor: Pretas", "color:black")
        self.player_combo.addItem("Os dois lados", "both")
        wanted = previous if isinstance(previous, str) and self.player_combo.findData(previous) >= 0 else None
        if wanted is None:
            if remembered and any(n == remembered for n, _ in ranked):
                wanted = f"name:{remembered}"
            elif ranked and n_games >= 2 and ranked[0][1] == n_games:
                wanted = f"name:{ranked[0][0]}"  # aparece em todas as partidas: é quem está estudando
            else:
                wanted = "both"
        idx = self.player_combo.findData(wanted)
        self.player_combo.setCurrentIndex(max(0, idx))
        self.player_combo.blockSignals(False)
        if not n_games:
            self.games_info.setText("Nenhuma partida carregada.")
        else:
            who = ", ".join(f"{n} ({c})" for n, c in ranked[:4]) or "sem nomes nos cabeçalhos"
            self.games_info.setText(f"{_plural(n_games, 'partida', 'partidas')} no texto · jogadores: {who}")

    def select_player(self, key: str) -> bool:
        """``key``: "name:<nome>", "color:white", "color:black" ou "both"."""
        idx = self.player_combo.findData(key)
        if idx >= 0:
            self.player_combo.setCurrentIndex(idx)
        return idx >= 0

    def player_choice(self) -> tuple[str | None, chess.Color | None]:
        """(nome, cor) escolhidos; os dois None = os dois lados."""
        key = self.player_combo.currentData()
        if not isinstance(key, str) or key == "both":
            return None, None
        if key.startswith("name:"):
            return key.removeprefix("name:"), None
        return None, chess.WHITE if key == "color:white" else chess.BLACK

    # ================================================================ análise
    def _set_running(self, running: bool) -> None:
        self.run_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)
        inputs: list[QWidget] = [self.open_btn, self.history_btn, self.clear_btn, self.pgn_edit]
        inputs += [self.player_combo, self.time_spin, self.max_spin]
        for w in inputs:
            w.setEnabled(not running)
        has = self.report is not None and bool(self.report.games)
        self.plan_btn.setEnabled(not running and has)
        self.export_btn.setEnabled(not running and has)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start_analysis(self) -> None:
        text = self.pgn_edit.toPlainText()
        if not text.strip():
            self.status.setText("Cole um PGN, abra um arquivo ou escolha partidas do histórico.")
            return
        if self.running:
            return
        client = self.services.make_engine()
        if client is None:
            self.status.setText("Stockfish não encontrado — veja a página Motor.")
            return
        player_name, player_color = self.player_choice()
        time_s, max_games = self.time_spin.value(), self.max_spin.value()
        extra = self.services.settings.extra
        extra["analysis_time_s"] = time_s
        extra["analysis_max_games"] = max_games
        if player_name:
            extra["analysis_player"] = player_name
        self.services.save()
        self._stop.clear()
        with self._client_lock:
            self._client = client
        self._t0 = time.perf_counter()
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.status.setText("Lendo as partidas e iniciando o motor…")
        self._set_running(True)

        def work() -> None:
            try:
                report = analyze_pgn_text(
                    text,
                    client,
                    player_name=player_name,
                    player_color=player_color,
                    time_s=time_s,
                    multipv=MULTIPV,
                    cancel=self._stop,
                    progress=self._bridge.progress.emit,
                    cache=self.cache,
                    max_games=max_games,
                )
                self._bridge.finished.emit(report)
            except Exception as exc:
                log.exception("Análise de partidas falhou")
                self._bridge.failed.emit(f"{type(exc).__name__}: {exc}")
            finally:
                with self._client_lock:
                    self._client = None
                client.close()

        self._thread = threading.Thread(target=work, name="argus-game-analysis", daemon=True)
        self._thread.start()

    def stop_analysis(self) -> None:
        self._stop.set()
        with self._client_lock:
            client = self._client
        if client is not None:
            client.cancel()  # interrompe a posição em análise na hora
        self.status.setText("Parando…")

    def _on_progress(self, done: int, total: int, label: str) -> None:
        self.bar.setRange(0, max(1, total))
        self.bar.setValue(done)
        self.status.setText(f"{label} — posição {done} de {total}")

    def _on_failed(self, message: str) -> None:
        self._thread = None
        self._set_running(False)
        self.status.setText(f"Erro na análise: {message}")

    def _on_finished(self, report: BatchReport) -> None:
        self._thread = None
        self.report = report
        self.plan = None
        self.plan_text.setPlainText("")
        elapsed = time.perf_counter() - self._t0
        moves = sum(len(g.moves) for g in report.games)
        state = "Interrompido" if report.cancelled else "Concluído"
        msg = f"{state}: {_plural(len(report.games), 'partida', 'partidas')}, {_plural(moves, 'lance', 'lances')}"
        msg += f" em {_num(elapsed, 1)} s"
        msg += f" · cache {self.cache.hits} acertos"
        if report.skipped:
            msg += f" · {report.skipped} sem o jogador (puladas)"
        if report.parse_errors:
            msg += f" · {_plural(len(report.parse_errors), 'aviso', 'avisos')} do PGN"
        if not report.games:
            msg = f"{state}: nenhuma partida analisada" + (
                f" ({report.skipped} sem o jogador escolhido)." if report.skipped else "."
            )
        self.status.setText(msg)
        self._set_running(False)
        self._show_report()

    # ============================================================== exibição
    def _show_report(self) -> None:
        r = self.report
        if r is None or not r.games:
            for c in (self.card_acc, self.card_games, self.card_blunders, self.card_trend):
                c.set("—")
            for t in (self.phase_table, self.cat_table, self.open_table, self.moves_table):
                t.setRowCount(0)
            self.worst_list.clear()
            self.games_list.clear()
            self.trend_lbl.setText("Nenhum relatório ainda.")
            self.chart.set_data([], caption="sem partida selecionada")
            return
        q = r.quality_counts()
        self.card_acc.set(_num(r.mean_accuracy, 1, "%"), f"de {r.player_label()}")
        self.card_games.set(str(len(r.games)), f"{sum(q.values())} lances do jogador")
        self.card_blunders.set(
            str(q[MoveQuality.BLUNDER]),
            f"{q[MoveQuality.MISTAKE]} erros · {q[MoveQuality.INACCURACY]} imprecisões",
        )
        trend = r.trend
        self.card_trend.set(
            "—" if trend is None else _num(trend, 1), r.trend_text().removeprefix("tendência: ")
        )
        self.trend_lbl.setText(
            f"Jogador: {r.player_label()} · {r.trend_text()} · tempo por posição {_num(r.time_s, 2)} s"
        )
        stats = r.phase_stats()
        _fill(
            self.phase_table,
            [
                [p.value, str(s.moves), _num(s.mean_loss), _num(s.accuracy, 1, "%"), str(s.errors)]
                for p, s in ((p, stats[p]) for p in Phase)
            ],
        )
        counts = r.category_counts()
        losses = r.category_mean_loss()
        total = sum(counts.values())
        _fill(
            self.cat_table,
            [
                [c.value, str(n), _num(100 * n / total, 0, "%"), _num(losses.get(c))]
                for c, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].value))
            ],
        )
        opening_rows = []
        for o in r.opening_stats():
            pts = f"{_num(o.points, 1)}/{o.scored_games}" if o.scored_games else "—"
            opening_rows.append([o.name, str(o.games), pts, _num(o.accuracy, 1, "%")])
        _fill(self.open_table, opening_rows)
        self.worst_list.clear()
        for m in r.worst_moments(10):
            item = QListWidgetItem(self._moment_text(m))
            item.setData(Qt.ItemDataRole.UserRole, (m.game_index, m.move.ply))
            color = QUALITY_COLORS.get(m.move.quality)
            if color:
                item.setForeground(QColor(color))
            self.worst_list.addItem(item)
        self.games_list.blockSignals(True)
        self.games_list.clear()
        for n, g in enumerate(r.games, start=1):
            errs = len(g.errors())
            partial = " · parcial" if not g.complete else ""
            self.games_list.addItem(
                f"{n}. {g.label()}\n   precisão {_num(g.accuracy, 1, '%')} · {_plural(errs, 'erro', 'erros')}{partial}"
            )
        self.games_list.blockSignals(False)
        self.games_list.setCurrentRow(0)
        self.select_game(0)

    @staticmethod
    def _moment_text(m: Moment) -> str:
        mv = m.move
        cat = mv.category.value if mv.category else mv.quality.value
        loss = _num((mv.loss_cp or 0) / 100, 1)
        return f"{mv.move_text()} em {m.game_label} — {cat}, perda {loss} (melhor {mv.best_san or '—'})"

    def _open_moment(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        game_index, ply = data
        self.tabs.setCurrentIndex(1)
        self.games_list.setCurrentRow(int(game_index))
        self.select_move_ply(int(ply))

    def select_game(self, row: int) -> None:
        r = self.report
        if r is None or not 0 <= row < len(r.games):
            self._game = None
            return
        g = r.games[row]
        self._game = g
        side = g.player_color if g.player_color is not None else chess.WHITE
        markers = [
            ChartMarker(
                m.ply,
                QUALITY_COLORS[m.quality] or "#f0564f",
                "??" if m.quality == MoveQuality.BLUNDER else "?",
            )
            for m in g.player_moves()
            if m.quality in (MoveQuality.MISTAKE, MoveQuality.BLUNDER)
        ]
        who = g.player_name or ("Brancas" if side == chess.WHITE else "Pretas")
        self.chart.set_data(g.chart_points(), markers=markers, caption=f"avaliação na perspectiva de {who}")
        opening = f"{g.opening.name} ({g.opening.eco})" if g.opening else "abertura não identificada"
        lines = [f"<b>{g.label()}</b> · {opening}"]
        lines += g.summary.lines
        self.game_info.setText("<br>".join(lines))
        self.moves_table.setHorizontalHeaderLabels(
            ["Lance", f"Avaliação ({who})", "Perda", "Qualidade", "Categoria"]
        )
        rows: list[list[str]] = []
        colors: list[str | None] = []
        for m in g.moves:
            rows.append(
                [
                    m.move_text(),
                    eval_text(
                        None if m.eval_after is None else (m.eval_after if m.color == side else -m.eval_after)
                    ),
                    _num((m.loss_cp or 0) / 100, 2) if m.loss_cp is not None else "—",
                    m.quality.value,
                    m.category.value if m.category else "",
                ]
            )
            colors.append(QUALITY_COLORS[m.quality])
        self.moves_table.blockSignals(True)
        _fill(self.moves_table, rows, colors)
        mine = g.player_color
        bold = QFont()
        bold.setBold(True)
        for i, m in enumerate(g.moves):
            if mine is not None and m.color == mine:
                for j in range(self.moves_table.columnCount()):
                    item = self.moves_table.item(i, j)
                    if item is not None:
                        item.setFont(bold)
        self.moves_table.blockSignals(False)
        orientation = Orientation.BLACK_BOTTOM if side == chess.BLACK else Orientation.WHITE_BOTTOM
        self.board.set_arrows([])
        self.board.set_position(chess.Board(g.start_fen), orientation)
        self.move_info.setText("Clique num lance para ver a posição e o melhor lance.")

    def select_move_ply(self, ply: int) -> None:
        g = self._game
        if g is None:
            return
        for i, m in enumerate(g.moves):
            if m.ply == ply:
                self.moves_table.selectRow(i)
                self.show_move(i)
                return

    def _move_selected(self) -> None:
        rows = self.moves_table.selectionModel().selectedRows()
        if rows:
            self.show_move(rows[0].row())

    def show_move(self, row: int) -> None:
        """Mostra a posição ANTES do lance, com seta do melhor lance (e do lance jogado, se outro)."""
        g = self._game
        if g is None or not 0 <= row < len(g.moves):
            return
        m: MoveAnalysis = g.moves[row]
        board = chess.Board(m.fen_before)
        prev = chess.Move.from_uci(g.moves[row - 1].move_uci) if row > 0 else None
        self.board.set_position(board, last_move=prev)
        arrows: list[BoardArrow] = []
        played = chess.Move.from_uci(m.move_uci)
        if m.best_uci and m.best_uci != m.move_uci:
            color = QUALITY_COLORS[m.quality] or "#8b97a5"
            arrows.append(BoardArrow(played.from_square, played.to_square, color, "jogado", emphasis=False))
        if m.best_uci:
            best = chess.Move.from_uci(m.best_uci)
            arrows.append(BoardArrow(best.from_square, best.to_square, BEST_ARROW, "melhor"))
        self.board.set_arrows(arrows)
        parts = [f"<b>{m.move_text()}</b> — {m.quality.value}"]
        if m.category is not None:
            parts[0] += f" ({m.category.value})"
        parts.append(
            f"Avaliação antes {eval_text(m.eval_before)} · depois {eval_text(m.eval_after)} "
            f"(perspectiva de quem jogou) · fase: {m.phase.value}"
        )
        if m.best_san:
            pv = " ".join(m.best_pv_san[:8])
            parts.append(f"Melhor: <b>{m.best_san}</b> · linha: {pv}")
        if m.tags:
            parts.append("Tipo: " + ", ".join(t.value for t in m.tags))
        self.move_info.setText("<br>".join(parts))

    # ================================================================== plano
    def _store(self) -> ProgressStore | None:
        if self._progress_store is None:
            try:
                self._progress_store = ProgressStore()
            except Exception:
                log.exception("Progresso indisponível")
        return self._progress_store

    def create_plan(self) -> None:
        report = self.report
        if report is None or not report.games:
            self.status.setText("Analise partidas antes de criar o plano.")
            return
        if self._plan_thread is not None and self._plan_thread.is_alive():
            return
        use_maia = self.maia_check.isChecked() and self.maia_check.isEnabled()
        self.services.settings.extra["analysis_use_maia"] = self.maia_check.isChecked()
        store = self._store()
        self._plan_stop.clear()
        self.plan_btn.setEnabled(False)
        self.status.setText(
            "Criando o plano de treino…" + (" (dificuldade pela rede Maia)" if use_maia else "")
        )

        def work() -> None:
            models: dict[int, HumanModel] = {}
            try:
                if use_maia:
                    models = {r: MaiaModel(r) for r in available_ratings()}
                plan = training_plan(report, store, human=models or None, cancel=self._plan_stop)
                self._bridge.planDone.emit(plan)
            except Exception as exc:
                log.exception("Plano de treino falhou")
                self._bridge.planFailed.emit(f"{type(exc).__name__}: {exc}")
            finally:
                for m in models.values():
                    if isinstance(m, MaiaModel):
                        m.close()

        self._plan_thread = threading.Thread(target=work, name="argus-training-plan", daemon=True)
        self._plan_thread.start()

    def _on_plan(self, plan: TrainingPlan) -> None:
        self.plan = plan
        self.plan_text.setPlainText(plan.text())
        self.tabs.setCurrentIndex(2)
        self._set_running(self.running)
        self.status.setText(
            f"Plano criado: {_plural(len(plan.exercises), 'exercício', 'exercícios')}, "
            f"{_plural(plan.created, 'novo', 'novos')} em Jogar & Treinar."
        )

    def _on_plan_failed(self, message: str) -> None:
        self._set_running(self.running)
        self.status.setText(f"Não foi possível criar o plano: {message}")

    # =============================================================== exportar
    def export_to(self, path: str | Path) -> Path | None:
        if self.report is None:
            return None
        try:
            out = export_report(self.report, path, self.plan)
        except (OSError, ValueError) as exc:
            self.status.setText(f"Falha ao exportar: {exc}")
            return None
        self.status.setText(f"Relatório salvo em {out}")
        return out

    def export_dialog(self) -> None:
        if self.report is None:
            return
        name = "relatorio-analise-" + _dt.datetime.now().strftime("%Y%m%d-%H%M")
        path, chosen = QFileDialog.getSaveFileName(
            self, "Exportar relatório", name + ".html", "HTML (*.html);;Markdown (*.md)"
        )
        if not path:
            return
        if not Path(path).suffix:
            path += ".md" if "Markdown" in chosen else ".html"
        self.export_to(path)

    # ================================================================== geral
    def shutdown(self) -> None:
        self._stop.set()
        self._plan_stop.set()
        with self._client_lock:
            client = self._client
        if client is not None:
            client.cancel()
