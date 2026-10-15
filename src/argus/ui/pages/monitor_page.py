"""Monitor em tempo real: preview da captura, posição reconstruída, sincronização, motor e métricas."""

from __future__ import annotations

import chess
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from argus.chess.candidates import build_candidates, style_options
from argus.chess.coach import MoveQuality, MoveReview, coach_advice, line_cp_white, pov
from argus.chess.game_reading import GameReading, read_game
from argus.chess.game_tracker import SyncStatus, TrackerEvent
from argus.chess.narration import narrate
from argus.chess.openings import book_if_ready
from argus.chess.plan import Plan, PlanProgress, PlanStatus, PlanTracker, Verdict, verdict
from argus.chess.summary import summarize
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
from argus.ui.components.candidates_panel import CandidatesPanel, candidate_color
from argus.ui.components.chess_board_widget import BoardArrow, ChessBoardWidget
from argus.ui.components.common import (
    EngineScore,
    MoveList,
    PerformanceTimeline,
    RegionPreview,
    StartStopControl,
    StatusChip,
)
from argus.ui.components.eval_chart import ChartMarker, EvalChart
from argus.ui.components.reading_panel import ReadingPanel
from argus.ui.icons import icon
from argus.ui.session_manager import SessionManager
from argus.ui.sounds import play as play_sound
from argus.ui.sounds import sound_for

AUTO_COLOR = 3  # índice de "Automático (a cor de baixo)" no combo "Eu jogo de"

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
    openPlannerRequested = Signal()
    findBoardRequested = Signal()
    watchToggled = Signal(bool)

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
        self.find_btn = QPushButton(icon("search"), "Achar tabuleiro")
        self.find_btn.setToolTip(
            "Procura um tabuleiro na tela inteira (todos os monitores) e começa a observar o melhor — "
            "o mesmo que selecionar a região à mão"
        )
        self.find_btn.clicked.connect(self.findBoardRequested)
        top.addWidget(self.find_btn)
        self.controls = StartStopControl(start_text="Iniciar análise")
        self.controls.startRequested.connect(self.startRequested)
        self.controls.pauseRequested.connect(sessions.pause)
        self.controls.resumeRequested.connect(sessions.resume)
        self.controls.stopRequested.connect(sessions.stop)
        top.addWidget(self.controls)
        root.addLayout(top)
        watch_row = QHBoxLayout()
        self.watch_cb = QCheckBox("Modo vigia")
        self.watch_cb.setToolTip(
            "Com o Monitor ocioso, procura um tabuleiro na tela a cada poucos segundos; quando o mesmo "
            "tabuleiro aparece duas vezes seguidas no mesmo lugar, seleciona e começa a observar. "
            "Nenhuma imagem é gravada."
        )
        self.watch_cb.toggled.connect(self.watchToggled)
        watch_row.addWidget(self.watch_cb)
        self.watch_lbl = QLabel("")
        self.watch_lbl.setObjectName("Muted")
        watch_row.addWidget(self.watch_lbl, 1)
        extra = sessions.services.settings.extra
        self.learn_cb = QCheckBox("Aprender com a partida")
        self.learn_cb.setChecked(bool(extra.get("observe_learn", True)))
        self.learn_cb.setToolTip(
            "Ao terminar, guarda os lances dos DOIS lados (você e o adversário) e estuda em segundo plano "
            "para criar espelhos no Laboratório. Nada aprendido aparece aqui durante a partida."
        )
        self.learn_cb.toggled.connect(lambda on: extra.__setitem__("observe_learn", on))
        watch_row.addWidget(self.learn_cb)
        self.opponent_edit = QLineEdit(str(extra.get("observe_opponent", "")))
        self.opponent_edit.setPlaceholderText("Nome do adversário (opcional)")
        self.opponent_edit.setMaximumWidth(220)
        self.opponent_edit.setToolTip(
            "Os lances do outro lado são aprendidos com este nome (vazio = 'Adversários')"
        )
        self.opponent_edit.textChanged.connect(lambda t: extra.__setitem__("observe_opponent", t.strip()))
        watch_row.addWidget(self.opponent_edit)
        root.addLayout(watch_row)

        # -------------------------------------------- treinador (sua cor / sua vez)
        coach_row = QHBoxLayout()
        coach_row.addWidget(QLabel("Eu jogo de:"))
        self.my_color_cb = QComboBox()
        self.my_color_cb.addItems(
            ["Brancas", "Pretas", "Analisar os dois lados", "Automático (a cor de baixo)"]
        )
        self.my_color_cb.setCurrentIndex(AUTO_COLOR)
        self.my_color_cb.setToolTip(
            "Sua cor: o treinador indica o SEU lance e avalia cada jogada. 'Automático' usa a cor que está "
            "embaixo na tela e acompanha quando o tabuleiro inverte numa partida nova."
        )
        self.my_color_cb.currentIndexChanged.connect(self._color_changed)
        coach_row.addWidget(self.my_color_cb)
        self.my_bottom_cb = QCheckBox("Minha cor está embaixo na tela")
        self.my_bottom_cb.setChecked(True)
        self.my_bottom_cb.setToolTip(
            "Trava a orientação: suas peças na parte de baixo do tabuleiro capturado"
        )
        self.my_bottom_cb.toggled.connect(lambda _on: self._color_changed())
        coach_row.addWidget(self.my_bottom_cb)
        self.side_lbl = QLabel("")
        self.side_lbl.setToolTip("Lado do usuário detectado pela orientação do tabuleiro na tela")
        coach_row.addWidget(self.side_lbl)
        coach_row.addSpacing(16)
        coach_row.addWidget(QLabel("Opções de lance:"))
        self.n_options = QSpinBox()
        self.n_options.setRange(1, 8)
        self.n_options.setValue(max(1, min(8, sessions.services.settings.multipv)))
        self.n_options.setToolTip("Quantas linhas o Stockfish calcula (MultiPV) para listar como candidatas")
        self.n_options.valueChanged.connect(self._n_options_changed)
        coach_row.addWidget(self.n_options)
        self.arrows_cb = QComboBox()
        self.arrows_cb.addItems(["Setas: todas as opções", "Setas: só a escolhida"])
        self.arrows_cb.setToolTip("Cada opção tem uma cor; o rótulo da seta é a pontuação esperada")
        self.arrows_cb.currentIndexChanged.connect(lambda _i: self._refresh_coach())
        coach_row.addWidget(self.arrows_cb)
        coach_row.addStretch(1)
        root.addLayout(coach_row)
        self.coach = QFrame()
        self.coach.setObjectName("Card")
        coach_lay = QHBoxLayout(self.coach)
        cl0 = QVBoxLayout()
        coach_lay.addLayout(cl0, 5)
        self.coach_head = QLabel(
            "Escolha sua cor, selecione a região do tabuleiro e clique em Iniciar análise"
        )
        self.coach_head.setStyleSheet("font-size: 18pt; font-weight: 800;")
        self.coach_head.setWordWrap(True)
        cl0.addWidget(self.coach_head)
        self.coach_detail = QLabel("")
        self.coach_detail.setWordWrap(True)
        self.coach_detail.setStyleSheet("font-size: 12pt;")
        cl0.addWidget(self.coach_detail)
        self.coach_review = QLabel("")
        self.coach_review.setWordWrap(True)
        cl0.addWidget(self.coach_review)
        self.narr_lbl = QLabel("")
        self.narr_lbl.setWordWrap(True)
        self.narr_lbl.setStyleSheet("font-size: 12pt; font-style: italic;")
        cl0.addWidget(self.narr_lbl)
        self.opening_lbl = QLabel("")
        self.opening_lbl.setWordWrap(True)
        self.opening_lbl.setToolTip("Livro de aberturas do Lichess (CC0): nomes e linhas conhecidas")
        cl0.addWidget(self.opening_lbl)
        plan_row = QHBoxLayout()
        self.track_btn = QPushButton("Acompanhar a opção escolhida")
        self.track_btn.setToolTip(
            "Transforma a linha da opção escolhida (ou a melhor) num plano: o Monitor mostra se ele está "
            "sendo seguido, se o adversário saiu dele e se ainda vale"
        )
        self.track_btn.clicked.connect(self._track_chosen)
        plan_row.addWidget(self.track_btn)
        self.planner_btn = QPushButton("Abrir no Planejador")
        self.planner_btn.setToolTip("Leva a posição atual para o Planejador para montar as suas jogadas")
        self.planner_btn.clicked.connect(self.openPlannerRequested)
        plan_row.addWidget(self.planner_btn)
        self.untrack_btn = QPushButton("Parar de acompanhar")
        self.untrack_btn.clicked.connect(lambda: self.sessions.set_plan(None))
        plan_row.addWidget(self.untrack_btn)
        plan_row.addStretch(1)
        cl0.addLayout(plan_row)
        self.plan_lbl = QLabel("")
        self.plan_lbl.setWordWrap(True)
        cl0.addWidget(self.plan_lbl)
        note = QLabel(
            "Para jogar contra o computador, treinar ou analisar. Em partidas contra pessoas, "
            "as plataformas proíbem assistência de motor."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        cl0.addWidget(note)
        cl0.addStretch(1)
        self.candidates = CandidatesPanel("Suas opções de lance")
        self.candidates.setMaximumHeight(330)
        self.candidates.selected.connect(self._candidate_selected)
        coach_lay.addWidget(self.candidates, 6)
        root.addWidget(self.coach)
        self._last_analysis: EngineAnalysis | None = None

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
        self.board.animate = True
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
        el.addWidget(QLabel("O plano ainda vale? (avaliação por lance, sua perspectiva)"))
        self.chart = EvalChart()
        el.addWidget(self.chart)
        # Leitura da partida: rumo, estrutura e planos, foco, padrões e lances usados
        self.reading = ReadingPanel(scroll=True)
        self.reading.setMinimumHeight(220)
        el.addWidget(self.reading, 2)
        el.addWidget(QLabel("Jogadas conhecidas (livro de aberturas)"))
        self.known = QListWidget()
        self.known.setMaximumHeight(150)
        self.known.setToolTip("Lances desta posição que seguem linhas nomeadas — clique para ver a seta")
        self.known.currentRowChanged.connect(self._known_selected)
        el.addWidget(self.known)
        el.addWidget(QLabel("Lances"))
        self.moves = MoveList()
        el.addWidget(self.moves, 1)
        el.addWidget(QLabel("Avaliação de cada jogada"))
        self.reviews = QListWidget()
        el.addWidget(self.reviews, 1)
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
        b.moveReview.connect(self._on_review)
        b.orientation.connect(self._on_orientation)
        sessions.runningChanged.connect(self.controls.set_running)
        sessions.planChanged.connect(lambda _p: self._refresh_plan())

    # -------------------------------------------------------------- treinador
    def my_color(self) -> chess.Color | None:
        idx = self.my_color_cb.currentIndex()
        if idx == AUTO_COLOR:
            ctrl = self.sessions.controller
            return ctrl.my_color if ctrl is not None and self.sessions.running else None
        return [chess.WHITE, chess.BLACK, None][idx]

    def my_color_is_bottom(self) -> bool:
        """A cor do usuário é a de baixo (automático, ou cor escolhida com "minha cor está embaixo")."""
        idx = self.my_color_cb.currentIndex()
        return idx == AUTO_COLOR or (idx in (0, 1) and self.my_bottom_cb.isChecked())

    def orientation_lock(self) -> Orientation | None:
        if self.my_color_cb.currentIndex() not in (0, 1) or not self.my_bottom_cb.isChecked():
            return None  # automático: detecta pela tela (e acompanha inversões)
        color = self.my_color()
        return Orientation.WHITE_BOTTOM if color == chess.WHITE else Orientation.BLACK_BOTTOM

    def _on_orientation(self, orientation: Orientation, my_color: chess.Color | None) -> None:
        """O controlador detectou/alterou a orientação (ex.: partida nova com a outra cor)."""
        self.board.orientation = orientation
        idx = self.my_color_cb.currentIndex()
        if my_color is not None and idx in (0, 1) and self.my_bottom_cb.isChecked():
            self.my_color_cb.blockSignals(True)
            self.my_color_cb.setCurrentIndex(0 if my_color == chess.WHITE else 1)
            self.my_color_cb.blockSignals(False)
        who = "—" if my_color is None else ("Brancas" if my_color == chess.WHITE else "Pretas")
        bottom = "Brancas" if orientation == Orientation.WHITE_BOTTOM else "Pretas"
        self.side_lbl.setText(f"Você: <b>{who}</b> · embaixo: {bottom}")
        self._refresh_coach()
        self.reading.request(self._compute_reading, urgent=True)

    def _color_changed(self, *_: object) -> None:
        idx = self.my_color_cb.currentIndex()
        self.my_bottom_cb.setEnabled(idx in (0, 1))
        ctrl = self.sessions.controller
        if ctrl is not None and self.sessions.running:
            ctrl.my_color_is_bottom = self.my_color_is_bottom()
            if idx == AUTO_COLOR:
                if ctrl.orientation is not None:
                    ctrl.my_color = (
                        chess.WHITE if ctrl.orientation == Orientation.WHITE_BOTTOM else chess.BLACK
                    )
            else:
                ctrl.my_color = self.my_color()
            lock = self.orientation_lock()
            if lock is not None and lock != ctrl.orientation:
                ctrl.update_calibration(orientation=lock)
        self._refresh_coach()
        self.reading.request(self._compute_reading, urgent=True)

    def _n_options_changed(self, n: int) -> None:
        services = self.sessions.services
        services.settings.multipv = n
        ctrl = self.sessions.controller
        if ctrl is not None and self.sessions.running:
            ctrl.set_profile(services.profile())  # vale a partir da próxima posição

    def _candidate_selected(self, _uci: str) -> None:
        self._refresh_coach()

    def _refresh_coach(self) -> None:
        if self._position is None:
            return
        board = chess.Board(self._position.fen)
        analysis = self._last_analysis
        if analysis is not None and analysis.position_id != self._position.position_id:
            analysis = None
        adv = coach_advice(board, analysis, self.my_color())
        extra = f"Avaliação ({'você' if self.my_color() is not None else 'lado a jogar'}): {adv.eval_text}"
        arrow = adv.arrow_uci
        mine = self.my_color() is None or board.turn == self.my_color()
        if analysis is not None and not board.is_game_over():
            cands = build_candidates(board, analysis, openings=book_if_ready())
            title = "Suas opções de lance" if mine else "Respostas possíveis do adversário"
            self.candidates.set_candidates(cands, style_options(cands), title)
        else:
            self.candidates.clear("Aguardando a análise do Stockfish…" if not board.is_game_over() else "")
        chosen = self.candidates.chosen_candidate()
        head = adv.headline
        detail = adv.detail
        if chosen is not None and chosen.rank != 1:
            arrow = chosen.move_uci
            if mine and self.my_color() is not None:
                head = f"SUA VEZ — opção escolhida: {chosen.san}"
            detail = (
                f"{chosen.san}: {chosen.quality.value} ({chosen.eval_text()}, {chosen.expected * 100:.0f}% "
                f"esperado; {chosen.wdl_text()})\nPlano: {chosen.plan_text()}\n"
                f"Melhor do motor: {self.candidates.candidates[0].san}"
            )
        self.coach_head.setText(head)
        self.coach_detail.setText(f"{detail}\n{extra}" if detail else extra)
        color = "#2bd4c4" if adv.my_turn else "#2a333e"
        self.coach.setStyleSheet(f"QFrame#Card {{ border: 2px solid {color}; border-radius: 10px; }}")
        self._paint_arrows(arrow)

    def _paint_arrows(self, main_uci: str | None) -> None:
        """Uma seta por candidato (cor da lista + pontuação esperada); a escolhida em destaque."""
        cands = self.candidates.candidates
        if not cands or self.arrows_cb.currentIndex() == 1:
            if main_uci is None:
                self.board.set_arrows([])
                return
            mv = chess.Move.from_uci(main_uci)
            c = next((x for x in cands if x.move_uci == main_uci), None)
            color = candidate_color(c.rank) if c is not None else "#2bd4c4"
            label = f"{c.expected * 100:.0f}%" if c is not None else ""
            self.board.set_arrows([BoardArrow(mv.from_square, mv.to_square, color, label)])
            return
        arrows = []
        for c in cands:
            mv = c.move
            arrows.append(
                BoardArrow(
                    mv.from_square,
                    mv.to_square,
                    candidate_color(c.rank),
                    f"{c.expected * 100:.0f}%",
                    emphasis=c.move_uci == main_uci,
                )
            )
        self.board.set_arrows(arrows)

    def _on_review(self, r: MoveReview) -> None:
        colors = {
            MoveQuality.BEST: "#3fb950",
            MoveQuality.GOOD: "#8bd17c",
            MoveQuality.INACCURACY: "#e6b450",
            MoveQuality.MISTAKE: "#f0883e",
            MoveQuality.BLUNDER: "#f0564f",
            MoveQuality.UNKNOWN: "#8b97a5",
        }
        num = (r.ply + 1) // 2
        dots = "." if r.color == chess.WHITE else "…"
        item = QListWidgetItem(f"{num}{dots} {r.text()}")
        item.setForeground(QColor(colors[r.quality]))
        self.reviews.addItem(item)
        self.reviews.scrollToBottom()
        mine = self.my_color()
        if mine is not None and r.color == mine:
            self.coach_review.setText(
                f"Seu último lance: <b>{r.san}</b> — {r.quality.value}"
                + (f" (melhor era {r.best_san})" if r.best_san and r.best_uci != r.move_uci else "")
            )
        elif mine is not None:
            self.coach_review.setText(f"Adversário jogou <b>{r.san}</b> — {r.quality.value}")

    # ------------------------------------------------- achar tabuleiro / vigia
    def set_find_busy(self, busy: bool) -> None:
        self.find_btn.setEnabled(not busy)
        self.find_btn.setText("Procurando…" if busy else "Achar tabuleiro")

    def set_watch_checked(self, on: bool) -> None:
        self.watch_cb.blockSignals(True)
        self.watch_cb.setChecked(on)
        self.watch_cb.blockSignals(False)
        if not on:
            self.watch_lbl.setText("")

    def set_watch_status(self, text: str) -> None:
        self.watch_lbl.setText(text)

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
        if board is not None and len(board.move_stack) == 0:
            self.reviews.clear()
        self._refresh_coach()
        self._refresh_openings(board if board is not None else shown)
        self._refresh_plan()
        self._narrate_and_summarize(board)
        self.reading.request(self._compute_reading, urgent=True)

    # ------------------------------------------------------- leitura da partida
    def _compute_reading(self) -> GameReading | None:
        """Lê a partida acompanhada: histórico de análises finais + análise atual como projeção."""
        pos = self._position
        if pos is None:
            return None
        ctrl = self.sessions.controller
        board: chess.Board | None = None
        history: dict[int, EngineAnalysis] = {}
        if ctrl is not None:
            try:
                tracked = ctrl.tracker.board
                board = tracked.copy() if tracked is not None else None
                history = dict(ctrl.analysis_history)
            except RuntimeError:  # estruturas mudaram durante a cópia (thread do orquestrador)
                board, history = None, {}
        shown = chess.Board(pos.fen)
        if board is None or board.board_fen() != shown.board_fen() or board.turn != shown.turn:
            board, history = shown, {}  # sem histórico confiável: lê só a posição exibida
        analysis = self._last_analysis
        if analysis is not None and analysis.position_id != pos.position_id:
            analysis = None
        return read_game(board, analysis, history, self.my_color(), book_if_ready())

    # ------------------------------------------------------ narração e resumo
    def _narrate_and_summarize(self, board: chess.Board | None) -> None:
        if board is None or not board.move_stack:
            self.narr_lbl.setText("")
            return
        before = board.copy()
        last = before.pop()
        book = book_if_ready()
        named = book.name_of(board) if book is not None else None
        text = narrate(before, last, opening=named.label() if named else None)
        self.narr_lbl.setText(text)
        settings = self.sessions.services.settings
        play_sound(sound_for(before.san(last)), settings.sounds_enabled)
        if board.is_game_over(claim_draw=True):
            ctrl = self.sessions.controller
            try:
                reviews = dict(ctrl.reviews) if ctrl is not None else {}
            except RuntimeError:
                reviews = {}
            summary = summarize(reviews, board.result(claim_draw=True))
            for line in summary.lines:
                self._log("info", line)
            self.coach_review.setText("<b>Resumo</b><br>" + "<br>".join(summary.lines))
            self.sessions.autosave_pgn()  # fim de partida: PGN salvo sem precisar parar a sessão

    # ----------------------------------------------------------------- plano
    def _perspective(self) -> chess.Color:
        plan = self.sessions.active_plan
        if plan is not None and plan.my_color is not None:
            return plan.my_color
        return self.my_color() if self.my_color() is not None else chess.WHITE  # type: ignore[return-value]

    def _eval_points(self) -> list[tuple[int, int]]:
        ctrl = self.sessions.controller
        if ctrl is None:
            return []
        try:
            history = dict(ctrl.analysis_history)
        except RuntimeError:  # dicionário mudou durante a cópia (thread do orquestrador)
            return []
        color = self._perspective()
        board = ctrl.tracker.board
        last = self._last_analysis
        if (
            board is not None
            and last is not None
            and self._position is not None
            and last.position_id == self._position.position_id
            and last.complete
        ):
            history.setdefault(len(board.move_stack), last)  # a análise atual pode chegar antes
        pts = []
        for ply, a in history.items():
            cp = line_cp_white(a)
            if cp is not None:
                pts.append((ply, pov(cp, color)))
        return sorted(pts)

    def _track_chosen(self) -> None:
        if self._position is None or not self.candidates.candidates:
            self._log("warning", "Sem opções calculadas para montar um plano")
            return
        c = self.candidates.chosen_candidate() or self.candidates.candidates[0]
        board = chess.Board(self._position.fen)
        mine = self.my_color() if self.my_color() is not None else board.turn
        promised = c.value_cp if board.turn == mine else -c.value_cp
        self.sessions.set_plan(
            Plan(board.fen(), c.pv_uci, mine, label=" ".join(c.pv_san[:8]), promised_cp=promised)
        )

    def _refresh_plan(self) -> None:
        plan = self.sessions.active_plan
        pts = self._eval_points()
        self.untrack_btn.setEnabled(plan is not None)
        if plan is None:
            self.plan_lbl.setText(
                "<i>Nenhum plano: escolha uma opção e clique em “Acompanhar”, ou monte as suas jogadas no "
                "Planejador.</i>"
            )
            self.chart.set_data(pts, caption="avaliação da partida")
            return
        ctrl = self.sessions.controller
        board = ctrl.tracker.board if ctrl is not None else None
        progress = PlanTracker(plan).update(board) if board is not None else PlanProgress(PlanStatus.WAITING)
        markers: list[ChartMarker] = []
        promised = None
        if progress.start_ply is not None:
            markers.append(ChartMarker(progress.start_ply, "#f0883e", "plano"))
            if plan.promised_cp is not None:
                promised = (progress.start_ply, plan.promised_cp)
        if progress.deviation_ply is not None:
            color = "#f0564f" if progress.status == PlanStatus.OPPONENT_DEVIATED else "#e6b450"
            markers.append(ChartMarker(progress.deviation_ply, color, "desvio"))
        current = pts[-1][1] if pts and progress.start_ply is not None else None
        v, diff = verdict(current, plan.promised_cp)
        verdict_txt = v.value + (f" ({diff / 100:+.2f} vs. o previsto)" if diff is not None else "")
        color = {
            Verdict.HOLDS: "#3fb950",
            Verdict.BETTER: "#3fb950",
            Verdict.WEAKER: "#e6b450",
            Verdict.REFUTED: "#f0564f",
        }.get(v, "#8b97a5")
        src = "Planejador" if plan.source == "planejador" else "opção escolhida"
        self.plan_lbl.setText(
            f"Plano ({src}): <b>{plan.label}</b><br>{progress.text()}<br>"
            f"<span style='color:{color}; font-weight:700'>{verdict_txt}</span>"
        )
        self.chart.set_data(pts, promised, markers, caption="linha laranja = valor prometido pelo plano")

    # ------------------------------------------------------------- aberturas
    def _refresh_openings(self, board: chess.Board | None) -> None:
        book = book_if_ready()
        self.known.clear()
        self._known_moves = []
        if book is None or board is None:
            self.opening_lbl.setText("")
            return
        opening = book.identify(board)
        in_book = book.in_book(board)
        if opening is not None:
            state = "ainda na teoria" if in_book else "fora da teoria (lances novos)"
            self.opening_lbl.setText(f"Abertura: <b>{opening.label()}</b> — {state}")
            prev = getattr(self, "_last_opening", None)
            if prev is not None and opening != prev and board.move_stack:
                self._log("info", f"Jogada encontrada: {opening.label()}")
        else:
            self.opening_lbl.setText("Abertura: — (posição fora do livro)" if board.move_stack else "")
        self._last_opening = opening
        self._known_moves = book.known_moves(board)[:12]
        for k in self._known_moves:
            name = k.named.label() if k.named else (k.examples[0] if k.examples else "")
            self.known.addItem(f"{k.san} — {k.lines} linha(s) · {name}")

    def _known_selected(self, row: int) -> None:
        moves = getattr(self, "_known_moves", [])
        if 0 <= row < len(moves):
            mv = chess.Move.from_uci(moves[row].move_uci)
            self.board.set_arrows([BoardArrow(mv.from_square, mv.to_square, "#e6edf3", "livro")])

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
        self._last_analysis = a
        self._refresh_coach()
        if a.complete:
            self._refresh_plan()
        # parciais chegam várias vezes por segundo: a leitura é limitada a ~4×/s
        self.reading.request(self._compute_reading, urgent=a.complete)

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

    def flip(self) -> None:
        self._flip()

    def export_pgn(self) -> None:
        self._export_pgn()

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
