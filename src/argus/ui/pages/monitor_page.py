"""Monitor em tempo real: preview da captura, posição reconstruída, sincronização, motor e métricas."""

from __future__ import annotations

import chess
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from argus.chess.game_tracker import SyncStatus, TrackerEvent
from argus.domain.types import (
    BoardObservation,
    CapturedFrame,
    ChessPosition,
    EngineAnalysis,
    Orientation,
    Region,
)
from argus.execution.base import ExecutionResult
from argus.orchestrator.event_bus import MetricsSnapshot
from argus.ui.components.chess_board_widget import ChessBoardWidget
from argus.ui.components.common import (
    EngineScore,
    MoveList,
    PerformanceTimeline,
    RegionPreview,
    StartStopControl,
    StatusChip,
)
from argus.ui.icons import icon
from argus.ui.session_manager import SessionManager

SYNC_LABELS = {
    SyncStatus.UNSYNCED: "não sincronizado (informe metadados)",
    SyncStatus.SYNCED: "sincronizado",
    SyncStatus.UNCERTAIN: "incerto — aguardando estabilizar",
    SyncStatus.LOST: "PERDIDO — ressincronize",
}


class MonitorPage(QWidget):
    selectRegionRequested = Signal()
    startRequested = Signal()
    resyncRequested = Signal(object)  # BoardObservation

    def __init__(self, sessions: SessionManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.sessions = sessions
        self.region: Region | None = None
        self._last_obs: BoardObservation | None = None
        self._position: ChessPosition | None = None
        root = QVBoxLayout(self)

        # ------------------------------------------------------------ topo
        top = QHBoxLayout()
        title = QLabel("Monitor em tempo real")
        title.setObjectName("Title")
        top.addWidget(title)
        self.chip = StatusChip()
        top.addWidget(self.chip)
        top.addStretch(1)
        self.region_lbl = QLabel("Nenhuma região")
        self.region_lbl.setObjectName("Muted")
        top.addWidget(self.region_lbl)
        self.select_btn = QPushButton(icon("region"), "Selecionar região")
        self.select_btn.clicked.connect(self.selectRegionRequested)
        top.addWidget(self.select_btn)
        self.controls = StartStopControl(start_text="Iniciar análise")
        self.controls.startRequested.connect(self.startRequested)
        self.controls.pauseRequested.connect(sessions.pause)
        self.controls.resumeRequested.connect(sessions.resume)
        self.controls.stopRequested.connect(sessions.stop)
        top.addWidget(self.controls)
        root.addLayout(top)

        grid = QGridLayout()
        root.addLayout(grid, 1)

        # --------------------------------------------------- coluna 1: captura
        cap_box = QGroupBox("Captura (somente a região selecionada)")
        cl = QVBoxLayout(cap_box)
        self.preview = RegionPreview()
        cl.addWidget(self.preview, 1)
        self.metrics_lbl = QLabel("FPS —")
        self.metrics_lbl.setObjectName("Mono")
        self.metrics_lbl.setWordWrap(True)
        cl.addWidget(self.metrics_lbl)
        self.fps_line = PerformanceTimeline("FPS captura", "fps")
        self.rec_line = PerformanceTimeline("Reconhecimento p50", "ms")
        cl.addWidget(self.fps_line)
        cl.addWidget(self.rec_line)
        grid.addWidget(cap_box, 0, 0)

        # ------------------------------------------------- coluna 2: posição
        pos_box = QGroupBox("Posição reconstruída")
        pl = QVBoxLayout(pos_box)
        self.board = ChessBoardWidget()
        self.board.show_confidence = True
        pl.addWidget(self.board, 1)
        row = QHBoxLayout()
        self.conf_cb = QCheckBox("Confiança por casa")
        self.conf_cb.setChecked(True)
        self.conf_cb.toggled.connect(self._toggle_conf)
        row.addWidget(self.conf_cb)
        self.flip_btn = QPushButton("Inverter orientação")
        self.flip_btn.clicked.connect(self._flip)
        row.addWidget(self.flip_btn)
        self.start_pos_btn = QPushButton("Posição inicial")
        self.start_pos_btn.setToolTip("Declara que a tela mostra o início de uma partida")
        self.start_pos_btn.clicked.connect(self._declare_start)
        row.addWidget(self.start_pos_btn)
        self.resync_btn = QPushButton("Ressincronizar…")
        self.resync_btn.clicked.connect(self._resync)
        row.addWidget(self.resync_btn)
        pl.addLayout(row)
        self.info = QLabel("—")
        self.info.setWordWrap(True)
        pl.addWidget(self.info)
        fen_row = QHBoxLayout()
        self.fen = QLineEdit()
        self.fen.setObjectName("Mono")
        self.fen.setReadOnly(True)
        fen_row.addWidget(self.fen, 1)
        copy = QPushButton("Copiar FEN")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.fen.text()))
        fen_row.addWidget(copy)
        pl.addLayout(fen_row)
        grid.addWidget(pos_box, 0, 1)

        # ---------------------------------------------------- coluna 3: motor
        eng_box = QGroupBox("Stockfish")
        el = QVBoxLayout(eng_box)
        self.engine = EngineScore()
        el.addWidget(self.engine)
        el.addWidget(QLabel("Lances"))
        self.moves = MoveList()
        el.addWidget(self.moves, 1)
        pgn_btn = QPushButton(icon("file"), "Exportar PGN…")
        pgn_btn.clicked.connect(self._export_pgn)
        el.addWidget(pgn_btn)
        el.addWidget(QLabel("Eventos"))
        self.log = QListWidget()
        self.log.setMaximumHeight(160)
        el.addWidget(self.log)
        grid.addWidget(eng_box, 0, 2)
        grid.setColumnStretch(0, 3)
        grid.setColumnStretch(1, 4)
        grid.setColumnStretch(2, 3)

        b = sessions.bridge
        b.state.connect(self._on_state)
        b.frame.connect(self._on_frame)
        b.observation.connect(self._on_observation)
        b.tracker.connect(self._on_tracker)
        b.position.connect(self._on_position)
        b.analysis.connect(self._on_analysis)
        b.execution.connect(self._on_execution)
        b.metrics.connect(self._on_metrics)
        b.message.connect(self._on_message)
        sessions.runningChanged.connect(self.controls.set_running)

    # ----------------------------------------------------------------- região
    def set_region(self, region: Region | None) -> None:
        self.region = region
        if region is None:
            self.region_lbl.setText("Nenhuma região")
        else:
            self.region_lbl.setText(
                f"{region.width}×{region.height} @ ({region.left},{region.top}) {region.monitor_id}"
            )

    # ---------------------------------------------------------------- slots
    def _on_state(self, _old: str, new: str, reason: str) -> None:
        self.chip.set_state(new, reason)

    def _on_frame(self, frame: CapturedFrame) -> None:
        self.preview.set_frame(
            frame.rgb, f"frame #{frame.frame_id} · {frame.backend} · {frame.capture_ms:.1f} ms"
        )

    def _on_observation(self, obs: BoardObservation) -> None:
        self._last_obs = obs
        self.preview.corners = obs.corners
        ctrl = self.sessions.controller
        if ctrl is not None and ctrl.tracker.status in (SyncStatus.UNSYNCED, SyncStatus.LOST):
            b = chess.Board(None)
            b.set_board_fen(obs.raw_piece_placement)
            self.board.set_position(b, obs.orientation, [s.confidence for s in obs.squares])
            self.fen.setText(f"{obs.raw_piece_placement} (metadados desconhecidos)")
        else:
            self.board.confidences = [s.confidence for s in obs.squares]
            self.board.update()
        orient = "Brancas" if obs.orientation == Orientation.WHITE_BOTTOM else "Pretas"
        warn = f" · avisos: {', '.join(obs.warnings)}" if obs.warnings else ""
        self._obs_text = (
            f"Embaixo: <b>{orient}</b> (conf. {obs.orientation_confidence:.2f}) · confiança mín. "
            f"{obs.confidence:.2f} / média {obs.mean_confidence:.2f}{warn}"
        )
        self._refresh_info()

    def _on_tracker(self, ev: TrackerEvent) -> None:
        self._sync_text = SYNC_LABELS.get(ev.status, str(ev.status))
        if ev.message:
            self._sync_text += f" — {ev.message}"
        self._refresh_info()

    def _on_position(self, pos: ChessPosition) -> None:
        self._position = pos
        ctrl = self.sessions.controller
        shown = chess.Board(pos.fen)
        last = chess.Move.from_uci(pos.last_move_uci) if pos.last_move_uci else None
        orient = ctrl.orientation if ctrl is not None and ctrl.orientation else self.board.orientation
        self.board.set_position(shown, orient, self.board.confidences, last)
        self.board.set_arrow(None)
        self.fen.setText(pos.fen + ("" if pos.metadata_verified else "  [metadados NÃO verificados]"))
        board = ctrl.tracker.board if ctrl is not None else None
        if board is not None:
            root = board.root()
            sans: list[str] = []
            b = root.copy()
            for mv in board.move_stack:
                sans.append(b.san(mv))
                b.push(mv)
            self.moves.set_moves(sans, root.fullmove_number, root.turn == chess.BLACK)
        self.engine.clear("…")
        self._sync_text = SYNC_LABELS[SyncStatus.SYNCED]
        self._refresh_info()

    def _refresh_info(self) -> None:
        parts = [getattr(self, "_obs_text", "")]
        if self._position is not None:
            turn = "Brancas" if " w " in self._position.fen else "Pretas"
            parts.append(f"Lado a jogar: <b>{turn}</b>")
        parts.append(f"Sincronização: <b>{getattr(self, '_sync_text', '—')}</b>")
        self.info.setText("<br>".join(p for p in parts if p))

    def _on_analysis(self, a: EngineAnalysis) -> None:
        if self._position is None or a.position_id != self._position.position_id:
            return
        self.engine.set_analysis(a)
        self.board.set_arrow(chess.Move.from_uci(a.best_move_uci) if a.best_move_uci else None)

    def _on_execution(self, r: ExecutionResult) -> None:
        self._log("info" if r.status.value == "executed" else "warning",
                  f"Execução {r.status.value} {r.move_id.split(':')[-1]} {'; '.join(r.reasons)}")  # fmt: skip

    def _on_metrics(self, m: MetricsSnapshot) -> None:
        self.fps_line.add(m.capture_fps)
        self.rec_line.add(m.recognition_ms_p50)
        inc = ", ".join(f"{k}={v}" for k, v in m.incidents.items()) or "nenhum"
        self.metrics_lbl.setText(
            f"{m.backend}: {m.capture_fps:.1f}/{m.target_fps:.0f} FPS · captura p50 {m.capture_ms_p50:.1f} ms "
            f"p95 {m.capture_ms_p95:.1f} ms · descartados {m.frames_dropped}\n"
            f"reconhecimentos {m.recognitions} · total p50 {m.recognition_ms_p50:.1f} ms p95 "
            f"{m.recognition_ms_p95:.1f} ms · inferência p50 {m.inference_ms_p50:.1f} ms\n"
            f"reconciliação p50 {m.reconcile_ms_p50:.2f} ms · motor p50 {m.engine_ms_p50:.0f} ms · "
            f"estável→decisão p50 {m.decision_ms_p50:.0f} ms\n"
            f"CPU {m.cpu_percent:.0f}% · RAM {m.rss_mb:.0f} MB · incidentes: {inc}"
        )

    def _on_message(self, level: str, text: str) -> None:
        self._log(level, text)

    def _log(self, level: str, text: str) -> None:
        prefix = {"error": "✖", "warning": "⚠"}.get(level, "•")
        self.log.addItem(f"{prefix} {text}")
        if self.log.count() > 300:
            self.log.takeItem(0)
        self.log.scrollToBottom()

    # -------------------------------------------------------------- ações
    def _toggle_conf(self, on: bool) -> None:
        self.board.show_confidence = on
        self.board.update()

    def _flip(self) -> None:
        new = (
            Orientation.BLACK_BOTTOM
            if self.board.orientation == Orientation.WHITE_BOTTOM
            else Orientation.WHITE_BOTTOM
        )
        ctrl = self.sessions.controller
        if ctrl is not None:
            ctrl.update_calibration(orientation=new)
            self._log("info", "Orientação corrigida manualmente; estado será refeito")
        self.board.orientation = new
        self.board.update()

    def _declare_start(self) -> None:
        ctrl = self.sessions.controller
        if ctrl is not None:
            ctrl.reset_to_start_position()

    def _resync(self) -> None:
        if self._last_obs is not None:
            self.resyncRequested.emit(self._last_obs)

    def _export_pgn(self) -> None:
        pgn = self.sessions.current_pgn()
        if not pgn:
            self._log("warning", "Nenhuma partida rastreada para exportar")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Exportar PGN", "argus.pgn", "PGN (*.pgn)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(pgn + "\n")
            self._log("info", f"PGN salvo em {path}")
        self.setFocus(Qt.FocusReason.OtherFocusReason)
