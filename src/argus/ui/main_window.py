"""Janela principal: sidebar, páginas, botão PARAR sempre visível, atalhos e paleta de comandos."""

from __future__ import annotations

import contextlib
import functools
import logging
from collections.abc import Callable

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
from argus.capture.board_finder import ScreenBoard
from argus.capture.factory import start_with_fallback
from argus.capture.monitors import MonitorInfo
from argus.chess.fen import FenMetadata
from argus.chess.openings import preload as preload_openings
from argus.domain.types import BoardObservation, Orientation, Region
from argus.orchestrator.controller import SessionMode
from argus.storage.settings import RegionProfile
from argus.ui.bindings import ACTIONS, ShortcutManager, fixed_shortcuts
from argus.ui.board_scan import BoardScanner, ScanFn, ScanResult, WatchMode
from argus.ui.components.command_palette import Command, CommandPalette
from argus.ui.components.common import NotificationToast, StatusChip
from argus.ui.components.region_overlay import RegionSelectionOverlay
from argus.ui.dialogs.metadata_dialog import MetadataDialog
from argus.ui.hotkeys import GlobalHotkey
from argus.ui.icons import icon
from argus.ui.pages.analysis_page import AnalysisPage
from argus.ui.pages.learning_page import LearningPage
from argus.ui.pages.monitor_page import MonitorPage
from argus.ui.pages.other_pages import BenchmarkPage, EnginePage, HistoryPage, HomePage, SettingsPage
from argus.ui.pages.planner_page import PlannerPage
from argus.ui.pages.play_page import PlayPage
from argus.ui.pages.repertoire_page import RepertoirePage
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
    ("repertoire", "Repertório", "repertoire"),
    ("learning", "Aprendizado", "learn"),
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
        self.repertoire = RepertoirePage(self.sessions)
        self.learning = LearningPage(services.settings)
        self.learning.playAgainst.connect(self._play_mirror)
        self.planner.addToRepertoire.connect(self._add_to_repertoire)
        self.vision = VisionPage(services)
        self.engine = EnginePage(services)
        self.history = HistoryPage(store)
        self.bench = BenchmarkPage()
        self.settings_page = SettingsPage(services, fixed_keys=fixed_shortcuts(len(PAGES)))
        for page in (self.home, self.monitor, self.planner, self.sandbox, self.play, self.analysis, self.repertoire,
                     self.learning, self.vision, self.engine, self.history, self.bench,
                     self.settings_page):  # fmt: skip
            inner = QWidget()
            lay = QVBoxLayout(inner)
            lay.setContentsMargins(18, 14, 18, 14)
            lay.addWidget(page)
            if page in (self.sandbox, self.planner, self.repertoire):
                # O tabuleiro observado pela tela nunca pode ficar fora da área visível por rolagem;
                # apenas o painel lateral do laboratório rola (o Repertório faz o mesmo).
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
        self.monitor.findBoardRequested.connect(self.find_board)
        self.monitor.watchToggled.connect(self.set_watch_mode)
        # depois do sessions.stop ligado pela própria página: o vigia não religa onde você parou
        self.monitor.controls.stopRequested.connect(self._note_manual_stop)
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
        for i in range(min(len(PAGES), 9)):  # Ctrl+1..9 (os mesmos de ``fixed_shortcuts``)
            QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self, lambda i=i: self.nav.setCurrentRow(i))

        # ------------------------------------- achar tabuleiro, vigia, atalhos, paleta
        self.command_palette = CommandPalette(self)
        self.scanner = BoardScanner(parent=self)
        self.scanner.finished.connect(self._scan_done)
        self.last_scan: ScanResult | None = None
        self.watch = WatchMode(BoardScanner(parent=self), self._monitor_busy, self._own_regions, parent=self)
        self.watch.boardFound.connect(self._watch_found)
        self.watch.status.connect(self.monitor.set_watch_status)
        self._last_found: ScreenBoard | None = None
        self.shortcuts = ShortcutManager(self, self._action_handlers(), fixed_shortcuts(len(PAGES)))
        self.shortcuts.warning.connect(lambda text: self._message("warning", text))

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
        if PAGES[row][0] == "repertoire":
            self.repertoire.refresh()

    def _add_to_repertoire(self, start_fen: str, moves: list[str], color: chess.Color | None) -> None:
        """Planejador → Repertório (cor do treinador; "os dois lados" usa quem faz o 1º lance)."""
        if color is None:
            color = chess.Board(start_fen).turn
        res = self.repertoire.add_line(start_fen, moves, color)
        self.planner.plan_msg.setText(
            self.repertoire.msg.text() if not res.error else f"Repertório: {res.error}"
        )
        if not res.error:
            self.goto("repertoire")

    def _play_mirror(self, key: str) -> None:
        """Página Aprendizado → Laboratório: o espelho joga no lugar do agente, você do outro lado."""
        if self.sandbox.play_against_mirror(key):
            self.goto("sandbox")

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
        self.shortcuts.apply(s.extra)  # recria os atalhos na hora (rebind ao vivo)
        if self.shortcuts.active_globals:
            names = ", ".join(self.shortcuts.bindings[a].seq for a in self.shortcuts.active_globals)
            self._message("info", f"Atalhos globais ativos: {names}")
        try:
            self.watch.set_interval(float(s.extra.get("watch_interval_s", 3.0)))
        except (TypeError, ValueError):
            self.watch.set_interval(3.0)
        self.set_watch_mode(bool(s.extra.get("watch_mode", False)), save=False)

    # ------------------------------------------------- atalhos e paleta
    def _action_handlers(self) -> dict[str, Callable[[], None]]:
        return {
            "select_region": self.select_region,
            "find_board": self.find_board,
            "toggle_analysis": self.toggle_analysis,
            "pause_resume": self.pause_resume,
            "flip_orientation": self.monitor.flip,
            "open_in_planner": self._open_planner_from_monitor,
            "new_lab_game": self.new_lab_game,
            "command_palette": self.open_palette,
            "export_pgn": self.export_pgn,
            "toggle_watch": lambda: self.set_watch_mode(not self.watch.enabled),
        }

    def palette_commands(self) -> list[Command]:
        """Ações (com o atalho ativo) + páginas + PARAR, na ordem em que a paleta vazia as lista."""
        cmds = [
            Command(
                a.id,
                a.label,
                functools.partial(self.shortcuts.trigger, a.id),
                self.shortcuts.sequence(a.id),
                "ação",
                a.keywords,
            )
            for a in ACTIONS
            if a.id != "command_palette"
        ]
        for i, (key, label, _ic) in enumerate(PAGES):
            shortcut = f"Ctrl+{i + 1}" if i < 9 else ""
            cmds.append(
                Command(
                    f"page:{key}",
                    f"Ir para {label}",
                    functools.partial(self.goto, key),
                    shortcut,
                    "página",
                    key,
                )
            )
        cmds.append(
            Command(
                "emergency_stop",
                "PARAR tudo (emergência)",
                self.emergency_stop,
                "F12",
                "ação",
                "stop interromper",
            )
        )
        return cmds

    def open_palette(self) -> None:
        if self.command_palette.isVisible():
            self.command_palette.close()
            return
        self.command_palette.open(self.palette_commands(), self)

    def toggle_analysis(self) -> None:
        if self.sessions.running:
            self._note_manual_stop()
            self.sessions.stop()
        else:
            self._start_analysis_flow()

    def pause_resume(self) -> None:
        if not self.sessions.running:
            self._message("info", "Nenhuma sessão ativa para pausar")
        elif self.sessions.paused:
            self.sessions.resume()
        else:
            self.sessions.pause()

    def new_lab_game(self) -> None:
        self.goto("sandbox")
        self.sandbox.new_game()

    def export_pgn(self) -> None:
        if PAGES[self.nav.currentRow()][0] == "sandbox":
            self.sandbox._export_selected()
        else:
            self.goto("monitor")
            self.monitor.export_pgn()

    # ---------------------------------------------- achar tabuleiro e vigia
    def set_scan_fn(self, fn: ScanFn) -> None:
        """Troca a varredura da tela (testes injetam capturas falsas)."""
        self.scanner.scan_fn = fn
        self.watch.scanner.scan_fn = fn

    def _monitor_busy(self) -> bool:
        """O vigia só varre com o Monitor ocioso (sem sessão e sem seleção manual aberta)."""
        return self.sessions.running or self._overlay is not None

    def _own_regions(self) -> list[Region]:
        """Janelas visíveis do ARGUS em coordenadas físicas (tabuleiros sob elas não contam)."""
        out: list[Region] = []
        try:
            from argus.capture.monitors import list_monitors

            monitors = list_monitors()
            for w in QApplication.topLevelWidgets():
                if w.isVisible() and not w.isMinimized() and w is not self.command_palette:
                    r = self._window_region(w, monitors)
                    if r is not None:
                        out.append(r)
        except Exception:
            log.debug("Sem geometria das janelas do ARGUS", exc_info=True)
        return out

    def _window_region(self, w: QWidget, monitors: list[MonitorInfo] | None = None) -> Region | None:
        handle = w.windowHandle()
        screen = handle.screen() if handle is not None else None
        if screen is None:
            return None
        from argus.capture.monitors import list_monitors
        from argus.execution.coordinate_transform import build_mapping

        g = screen.geometry()
        mons = monitors if monitors is not None else list_monitors()
        mapping = build_mapping(
            screen.name(), (g.x(), g.y(), g.width(), g.height()), screen.devicePixelRatio(), mons
        )
        fg = w.frameGeometry()
        return mapping.logical_rect_to_region(fg.x(), fg.y(), fg.width(), fg.height())

    def find_board(self) -> None:
        """Varre a tela em segundo plano; achando, segue o mesmo caminho da confirmação manual."""
        if self._overlay is not None:  # a seleção manual escurece a tela: a varredura não veria nada
            self._message("info", "Conclua ou cancele a seleção de região antes de procurar o tabuleiro")
            return
        if not self.scanner.scan(self._own_regions(), tag="manual"):
            self._message("info", "Já estou procurando um tabuleiro…")
            return
        self.monitor.set_find_busy(True)
        self._message("info", "Procurando tabuleiro na tela (todos os monitores)…")

    def _scan_done(self, res: object) -> None:
        if not isinstance(res, ScanResult):
            return
        self.monitor.set_find_busy(False)
        self.last_scan = res
        if res.error:
            self._message("error", f"Não foi possível capturar a tela: {res.error}")
            return
        if not res.boards:
            hint = (
                " (os que vi estão sob a janela do ARGUS — mova-a para o lado)"
                if res.dropped_own
                else " Deixe o tabuleiro inteiro visível, sem janelas por cima, ou use Selecionar região."
            )
            self._message("warning", f"Nenhum tabuleiro achado na tela.{hint}")
            return
        best = res.boards[0]
        self._use_found(best)
        n = len(res.boards)
        others = f" ({n} na tela; escolhi o de maior pontuação)" if n > 1 else ""
        self._message(
            "info",
            f"Tabuleiro achado em {res.elapsed_s:.1f} s: {best.board.width}×{best.board.height} px em "
            f"{best.region.monitor_id}{others}",
        )

    def _use_found(self, found: ScreenBoard) -> None:
        self._last_found = found
        self._region_selected(found.region)  # mesmo caminho de "Confirmar e iniciar"

    def set_watch_mode(self, on: bool, save: bool = True) -> None:
        changed = on != self.watch.enabled
        self.watch.set_enabled(on)
        self.monitor.set_watch_checked(on)
        if save:
            self.services.settings.extra["watch_mode"] = on
            self.services.save()
        if changed:
            self._message(
                "info",
                "Modo vigia ligado: com o Monitor ocioso, procuro um tabuleiro na tela e começo a observar"
                if on
                else "Modo vigia desligado",
            )

    def _watch_found(self, found: object) -> None:
        if isinstance(found, ScreenBoard) and not self.sessions.running:
            self._use_found(found)

    def _note_manual_stop(self) -> None:
        """Parada pelo usuário: o vigia ignora esse tabuleiro até ele sair do lugar."""
        if not self.watch.enabled:
            return
        if self._last_found is not None and self.monitor.region == self._last_found.region:
            self.watch.ignore(self._last_found.board)
        elif self.monitor.region is not None:
            self.watch.ignore(self.monitor.region)

    # --------------------------------------------------------------- ações
    def emergency_stop(self) -> None:
        self.sessions.stop()
        if self.watch.enabled:  # PARAR interrompe toda automação, inclusive o vigia
            self.set_watch_mode(False)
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
        mine = self._window_region(self)
        if mine is None:
            return False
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
        self.watch.set_enabled(False)
        self.sessions.stop()
        self.sandbox.shutdown()
        self.planner.shutdown()
        self.play.shutdown()
        self.analysis.shutdown()
        self.repertoire.shutdown()
        self.learning.shutdown()  # depois de sessions.stop(): pode ter disparado um estudo
        if self._hotkey is not None:
            self._hotkey.stop()
        self.shortcuts.stop_globals()
        self.services.save()
        super().closeEvent(e)
