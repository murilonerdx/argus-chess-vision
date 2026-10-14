"""Janela principal: sidebar, páginas, botão PARAR sempre visível e atalhos de emergência."""

from __future__ import annotations

import contextlib
import logging

import chess
import chess.pgn
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from argus.bootstrap import Services
from argus.capture.factory import start_with_fallback
from argus.chess.fen import FenMetadata
from argus.chess.openings import preload as preload_openings
from argus.domain.types import BoardObservation, Orientation, Region
from argus.orchestrator.controller import SessionMode
from argus.storage.settings import RegionProfile
from argus.ui.components.common import NotificationToast, StatusChip
from argus.ui.components.region_overlay import RegionSelectionOverlay
from argus.ui.dialogs.metadata_dialog import MetadataDialog
from argus.ui.hotkeys import GlobalHotkey
from argus.ui.icons import icon
from argus.ui.pages.analysis_page import AnalysisPage
from argus.ui.pages.monitor_page import MonitorPage
from argus.ui.pages.other_pages import BenchmarkPage, EnginePage, HistoryPage, HomePage, SettingsPage
from argus.ui.pages.planner_page import PlannerPage
from argus.ui.pages.play_page import PlayPage
from argus.ui.pages.sandbox_page import SandboxPage
from argus.ui.pages.vision_page import VisionPage
from argus.ui.session_manager import SessionManager
from argus.ui.styles.theme import palette, stylesheet

log = logging.getLogger(__name__)

PAGES = [
    ("home", "Home", "home"),
    ("monitor", "Monitor", "monitor"),
    ("planner", "Planejador", "plan"),
    ("sandbox", "Laboratório", "sandbox"),
    ("play", "Jogar & Treinar", "trophy"),
    ("analysis", "Análise", "analysis"),
    ("vision", "Visão", "eye"),
    ("engine", "Motor", "engine"),
    ("history", "Histórico", "history"),
    ("bench", "Benchmarks", "gauge"),
    ("settings", "Configurações", "settings"),
]


class MainWindow(QMainWindow):
    emergencyStop = Signal()

    def __init__(self, services: Services) -> None:
        super().__init__()
        self.services = services
        preload_openings()  # livro de aberturas em segundo plano (~2–3 s)
        self.setWindowTitle("ARGUS Chess Vision")
        self.resize(1440, 900)
        self.sessions = SessionManager(services)
        self._overlay: RegionSelectionOverlay | None = None
        self._hotkey: GlobalHotkey | None = None

        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        bar = QWidget()
        bar.setObjectName("TopBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(14, 8, 14, 8)
        brand = QLabel("◆ ARGUS")
        brand.setStyleSheet("font-weight: 800; font-size: 13pt; color: #2bd4c4;")
        bl.addWidget(brand)
        self.chip = StatusChip()
        bl.addWidget(self.chip)
        self.top_msg = QLabel("")
        self.top_msg.setObjectName("Muted")
        bl.addWidget(self.top_msg, 1)
        self.stop_btn = QPushButton(icon("stop", "white"), "PARAR (F12)")
        self.stop_btn.setObjectName("Danger")
        self.stop_btn.setToolTip("Interrompe captura, análise e autoplay imediatamente")
        self.stop_btn.clicked.connect(self.emergency_stop)
        bl.addWidget(self.stop_btn)
        outer.addWidget(bar)

        body = QHBoxLayout()
        body.setSpacing(0)
        self.nav = QListWidget()
        self.nav.setObjectName("Sidebar")
        self.nav.setFixedWidth(190)
        for _key, label, ic in PAGES:
            self.nav.addItem(QListWidgetItem(icon(ic, "#8b97a5"), label))
        body.addWidget(self.nav)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)
        self.setCentralWidget(central)

        store = self.sessions.store
        self.home = HomePage(services, store)
        self.monitor = MonitorPage(self.sessions)
        self.planner = PlannerPage(self.sessions)
        self.sandbox = SandboxPage(self.sessions)
        self.play = PlayPage(self.sessions)
        self.analysis = AnalysisPage(self.sessions)
        self.vision = VisionPage(services)
        self.engine = EnginePage(services)
        self.history = HistoryPage(store)
        self.bench = BenchmarkPage()
        self.settings_page = SettingsPage(services)
        for page in (self.home, self.monitor, self.planner, self.sandbox, self.play, self.analysis, self.vision, self.engine,
                     self.history, self.bench, self.settings_page):  # fmt: skip
            inner = QWidget()
            lay = QVBoxLayout(inner)
            lay.setContentsMargins(18, 14, 18, 14)
            lay.addWidget(page)
            if page in (self.sandbox, self.planner):
                # O tabuleiro observado pela tela nunca pode ficar fora da área visível por rolagem;
                # apenas o painel lateral do laboratório rola.
                self.stack.addWidget(inner)
                continue
            wrap = QScrollArea()  # telas pequenas/alto DPI: rola em vez de forçar janela enorme
            wrap.setWidgetResizable(True)
            wrap.setFrameShape(QFrame.Shape.NoFrame)
            wrap.setWidget(inner)
            self.stack.addWidget(wrap)
        self.nav.currentRowChanged.connect(self._goto)
        self.nav.setCurrentRow(0)
        self.toast = NotificationToast(self)

        # ---------------------------------------------------------- ligações
        self.home.startAnalysis.connect(self._start_analysis_flow)
        self.home.openImage.connect(self._open_image)
        self.home.importPgn.connect(self._import_pgn)
        self.home.openLab.connect(lambda: self.goto("sandbox"))
        self.monitor.selectRegionRequested.connect(self.select_region)
        self.monitor.startRequested.connect(self.start_observation)
        self.monitor.resyncRequested.connect(self._ask_metadata)
        self.monitor.openPlannerRequested.connect(self._open_planner_from_monitor)
        self.vision.useAsInitial.connect(self._use_initial_from_vision)
        self.settings_page.changed.connect(self._apply_settings)
        b = self.sessions.bridge
        b.state.connect(lambda _o, n, r: self.chip.set_state(n, r))
        b.message.connect(self._message)
        b.needsMetadata.connect(self._ask_metadata)
        self.sessions.runningChanged.connect(lambda running, _p: self.stop_btn.setEnabled(True))
        self.emergencyStop.connect(self.emergency_stop, Qt.ConnectionType.QueuedConnection)

        for seq in ("F12", "Ctrl+Shift+X", "Ctrl+."):
            QShortcut(QKeySequence(seq), self, self.emergency_stop, Qt.ShortcutContext.ApplicationShortcut)
        for i in range(len(PAGES)):
            QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self, lambda i=i: self.nav.setCurrentRow(i))

        region = services.settings.last_region
        if region is not None:
            with contextlib.suppress(ValueError):
                self.monitor.set_region(
                    Region(region.monitor_id, region.left, region.top, region.width, region.height)
                )
        self._apply_settings()

    # -------------------------------------------------------------- navegação
    def _goto(self, row: int) -> None:
        self.stack.setCurrentIndex(row)
        if PAGES[row][0] == "history":
            self.history.refresh()
        if PAGES[row][0] == "home":
            self.home.refresh()
        if PAGES[row][0] == "play":
            self.play.refresh()

    def goto(self, key: str) -> None:
        self.nav.setCurrentRow([k for k, _, _ in PAGES].index(key))

    def _apply_settings(self) -> None:
        s = self.services.settings
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.setStyleSheet(stylesheet(palette(s.theme)))
        if self._hotkey is not None:
            self._hotkey.stop()
            self._hotkey = None
        if s.emergency_hotkey_enabled:
            hk = GlobalHotkey(s.emergency_hotkey, self.emergencyStop.emit)
            if hk.start():
                self._hotkey = hk
                self._message("info", f"Atalho global de emergência ativo: {s.emergency_hotkey}")
            else:
                self._message("warning", hk.error)

    # --------------------------------------------------------------- ações
    def emergency_stop(self) -> None:
        self.sessions.stop()
        self.top_msg.setText("Parado pelo usuário — controle devolvido.")
        self.toast.show_message("PARADO: captura, análise e autoplay interrompidos.", "warning")

    def _message(self, level: str, text: str) -> None:
        self.top_msg.setText(text)
        if level in ("error", "warning"):
            self.toast.show_message(text, level)

    def select_region(self) -> None:
        if self._overlay is not None:
            return
        self._overlay = RegionSelectionOverlay(self._region_selected, self.monitor.region)
        self._overlay.show()

    def _region_selected(self, region: Region | None) -> None:
        self._overlay = None
        # Não traz o ARGUS para a frente: ele poderia cobrir o tabuleiro que vai ser capturado.
        if self.isMinimized():
            self.showNormal()
        if region is None:
            self._message("info", "Seleção de região cancelada")
            return
        self.monitor.set_region(region)
        s = self.services.settings
        s.last_region = RegionProfile(region.monitor_id, region.left, region.top, region.width, region.height)
        self.services.save()
        if (
            self.sessions.running
            and self.sessions.controller is not None
            and self.sessions.controller.capture
        ):
            self.sessions.controller.select_region(region)
        self._message("info", f"Região selecionada: {region.width}×{region.height} px em {region.monitor_id}")
        self._warn_if_covering(region)
        self.goto("monitor")
        if not self.sessions.running:
            self.start_observation()  # "Confirmar e iniciar": já começa a observar

    def _warn_if_covering(self, region: Region) -> bool:
        """Avisa se a própria janela do ARGUS está sobre a região capturada."""
        handle = self.windowHandle()
        screen = handle.screen() if handle is not None else None
        if screen is None:
            return False
        g = screen.geometry()
        from argus.capture.monitors import list_monitors
        from argus.execution.coordinate_transform import build_mapping

        mapping = build_mapping(
            screen.name(), (g.x(), g.y(), g.width(), g.height()), screen.devicePixelRatio(), list_monitors()
        )
        fg = self.frameGeometry()
        mine = mapping.logical_rect_to_region(fg.x(), fg.y(), fg.width(), fg.height())
        overlap = not (
            mine.right <= region.left
            or region.right <= mine.left
            or mine.bottom <= region.top
            or region.bottom <= mine.top
        )
        if overlap and mine.monitor_id == region.monitor_id:
            self._message(
                "warning",
                "A janela do ARGUS está sobre a região selecionada — mova-a para o lado (ou para outro "
                "monitor) para que o tabuleiro fique visível.",
            )
            return True
        return False

    def _start_analysis_flow(self) -> None:
        self.goto("monitor")
        if self.monitor.region is None:
            self.select_region()
        else:
            self.start_observation()

    def start_observation(self) -> None:
        region = self.monitor.region
        if region is None:
            self.select_region()
            return
        s = self.services.settings
        try:
            capture = start_with_fallback(s.capture_backend, region, s.target_fps)
            capture.stop()
            self.sessions.start(
                capture,
                SessionMode.OBSERVE,
                f"tela {region.width}x{region.height} ({capture.name})",
                orientation=self.monitor.orientation_lock(),
                my_color=self.monitor.my_color(),
                my_color_is_bottom=self.monitor.my_color_is_bottom(),
            )
        except Exception as exc:
            log.exception("Falha ao iniciar observação")
            self._message("error", f"Não foi possível iniciar: {exc}")

    def _ask_metadata(self, obs: BoardObservation) -> None:
        dlg = MetadataDialog(obs.raw_piece_placement, self)
        if dlg.exec() and dlg.result_meta is not None and self.sessions.controller is not None:
            self.sessions.controller.set_initial_position(obs.raw_piece_placement, dlg.result_meta)

    def _use_initial_from_vision(self, placement: str, orientation: Orientation) -> None:
        dlg = MetadataDialog(placement, self)
        if not dlg.exec() or dlg.result_meta is None:
            return
        meta: FenMetadata = dlg.result_meta
        ctrl = self.sessions.controller
        if ctrl is not None and self.sessions.running:
            ctrl.update_calibration(orientation=orientation)
            ctrl.set_initial_position(placement, meta)
            self._message("info", "Estado inicial enviado à sessão ativa")
        else:
            fen = f"{placement} {'w' if meta.turn else 'b'} {meta.castling} {meta.en_passant} 0 1"
            self._message("info", f"FEN: {fen} (inicie uma sessão para rastrear)")

    def _open_image(self) -> None:
        self.goto("vision")
        self.vision.open_image_dialog()

    def _import_pgn(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Importar PGN", "", "PGN (*.pgn)")
        if not path:
            return
        with open(path, encoding="utf-8", errors="replace") as f:
            game = chess.pgn.read_game(f)
        if game is None:
            self._message("error", "Nenhuma partida válida no arquivo")
            return
        self.sandbox.game.history.append(game)
        self.sandbox._refresh()
        self.goto("sandbox")
        self.sandbox.history.setCurrentRow(len(self.sandbox.game.history) - 1)
        self._message(
            "info", f"PGN importado: {game.headers.get('White', '?')} × {game.headers.get('Black', '?')}"
        )

    def _open_planner_from_monitor(self) -> None:
        self.planner.load_from_monitor()
        self.goto("planner")

    def closeEvent(self, e: QCloseEvent) -> None:
        self.sessions.stop()
        self.sandbox.shutdown()
        self.planner.shutdown()
        self.play.shutdown()
        self.analysis.shutdown()
        if self._hotkey is not None:
            self._hotkey.stop()
        self.services.save()
        super().closeEvent(e)
