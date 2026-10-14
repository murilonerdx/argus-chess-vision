"""Laboratório local: tabuleiro próprio + adversário Stockfish + agente autônomo por VISÃO.

Único lugar do aplicativo onde a execução automática é habilitada. O agente observa os
pixels do tabuleiro (captura de tela da região do widget ou renderização interna),
decide com o Stockfish e clica (eventos sintéticos) apenas neste widget.
"""

from __future__ import annotations

import logging
import threading

import chess
import chess.pgn
import numpy as np
from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QRegion
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from argus.capture.factory import start_with_fallback
from argus.capture.monitors import list_monitors
from argus.capture.replay_provider import CallableCapture
from argus.chess.candidates import build_candidates, style_options
from argus.chess.strength import LEVELS, STYLE_LABELS, MovePolicy, PlayStyle, level
from argus.domain.types import EngineAnalysis, Orientation, Region
from argus.execution.coordinate_transform import build_mapping
from argus.execution.local_sandbox import LocalSandboxExecutor
from argus.orchestrator.controller import SessionMode
from argus.sandbox.game import SandboxBoardModel, SandboxGame
from argus.sandbox.opponent import StockfishOpponent
from argus.sandbox.render import THEMES, render_board_rgb
from argus.storage.learning import LearningStore, agent_acpl
from argus.ui.components.candidates_panel import CandidatesPanel
from argus.ui.components.chess_board_widget import ChessBoardWidget
from argus.ui.components.common import StartStopControl, StatusChip
from argus.ui.sandbox_target import QtSandboxTarget
from argus.ui.session_manager import SessionManager

log = logging.getLogger(__name__)
CAPTURE_MARGIN = 16
SKILL_KEY = "skill"  # adversário com o Skill Level nativo do Stockfish
MANUAL_KEY = "manual"  # agente executa o lance que você escolher entre os candidatos


def _level_label(key: str) -> str:
    if key in LEVELS:
        return LEVELS[key].label
    return {SKILL_KEY: "Stockfish (Skill Level)", "humano": "Humano", MANUAL_KEY: "Você escolhe"}.get(
        key, key
    )


class SandboxPage(QWidget):
    def __init__(self, sessions: SessionManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.sessions = sessions
        self.settings = sessions.services.settings
        agent_color = chess.WHITE if self.settings.sandbox_agent_color == "white" else chess.BLACK
        self.game = SandboxGame(agent_color)
        self.model = SandboxBoardModel(self.game)
        self.opponent: StockfishOpponent | None = None
        self.agent_running = False
        self._run_levels: tuple[str, str] = ("super", "convencional")
        self._finished: list[tuple[chess.Board, chess.Color]] = []
        try:
            self.learning: LearningStore | None = LearningStore()
        except Exception:
            log.exception("Aprendizado do laboratório indisponível (SQLite)")
            self.learning = None
        root = QHBoxLayout(self)

        left = QVBoxLayout()
        head = QHBoxLayout()
        title = QLabel("Laboratório local")
        title.setObjectName("Title")
        head.addWidget(title)
        self.chip = StatusChip()
        head.addWidget(self.chip)
        head.addStretch(1)
        left.addLayout(head)
        note = QLabel(
            "Tabuleiro próprio do ARGUS. O autoplay só existe aqui: o agente enxerga os pixels deste "
            "tabuleiro e clica apenas nele (eventos sintéticos; seu mouse não é movido)."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        left.addWidget(note)
        self.board = ChessBoardWidget(theme=self.settings.sandbox_theme)
        self.board.set_model(self.model)
        self.board.moveMade.connect(self._refresh)
        left.addWidget(self.board, 1)
        root.addLayout(left, 3)

        side = QVBoxLayout()
        game_box = QGroupBox("Partida")
        gf = QFormLayout(game_box)
        self._game_form = gf
        self.color = QComboBox()
        self.color.addItems(["Brancas", "Pretas"])
        self.color.setCurrentIndex(0 if agent_color == chess.WHITE else 1)
        gf.addRow("Agente joga de", self.color)
        self.opp_kind = QComboBox()
        self.opp_kind.addItems(["Stockfish", "Humano (você)"])
        gf.addRow("Adversário", self.opp_kind)
        self.opp_level = QComboBox()
        for key, lv in LEVELS.items():
            self.opp_level.addItem(lv.label, key)
        self.opp_level.addItem(_level_label(SKILL_KEY), SKILL_KEY)
        idx = self.opp_level.findData(self.settings.sandbox_opponent_level)
        self.opp_level.setCurrentIndex(max(0, idx))
        self.opp_level.currentIndexChanged.connect(self._levels_changed)
        gf.addRow("Nível do adversário", self.opp_level)
        self.skill = QSpinBox()
        self.skill.setRange(0, 20)
        self.skill.setValue(self.settings.sandbox_opponent_skill)
        gf.addRow("Skill Level (0–20)", self.skill)
        self.opp_time = QDoubleSpinBox()
        self.opp_time.setRange(0.01, 5.0)
        self.opp_time.setSingleStep(0.05)
        self.opp_time.setValue(self.settings.sandbox_opponent_time_s)
        gf.addRow("Tempo do adversário (s)", self.opp_time)
        self.theme = QComboBox()
        self.theme.addItems(list(THEMES))
        self.theme.setCurrentText(self.settings.sandbox_theme)
        self.theme.currentTextChanged.connect(self._set_theme)
        gf.addRow("Tema", self.theme)
        new_btn = QPushButton("Nova partida")
        new_btn.clicked.connect(self.new_game)
        gf.addRow(new_btn)
        side.addWidget(game_box)

        agent_box = QGroupBox("Agente (autoplay local)")
        af = QFormLayout(agent_box)
        self.source = QComboBox()
        self.source.addItems(
            ["Captura de tela desta região (DXcam/MSS)", "Renderização interna (sem captura de tela)"]
        )
        af.addRow("Observação", self.source)
        self.agent_level = QComboBox()
        for key, lv in LEVELS.items():
            self.agent_level.addItem(lv.label, key)
        self.agent_level.addItem("Você escolhe (lista de candidatos)", MANUAL_KEY)
        idx = self.agent_level.findData(self.settings.sandbox_agent_level)
        self.agent_level.setCurrentIndex(max(0, idx))
        self.agent_level.currentIndexChanged.connect(self._levels_changed)
        af.addRow("Nível do agente", self.agent_level)
        self.agent_style = QComboBox()
        for st, label in STYLE_LABELS.items():
            self.agent_style.addItem(label, st.value)
        idx = self.agent_style.findData(self.settings.sandbox_agent_style)
        self.agent_style.setCurrentIndex(max(0, idx))
        self.agent_style.setToolTip(
            "Entre os lances aceitos pelo nível, favorece xeques/capturas/ataque (Agressivo) ou lances "
            "tranquilos/desenvolvimento/roque (Posicional). Não vale para o Super inteligente."
        )
        self.agent_style.currentIndexChanged.connect(self._levels_changed)
        af.addRow("Estilo do agente", self.agent_style)
        self.level_desc = QLabel("")
        self.level_desc.setObjectName("Muted")
        self.level_desc.setWordWrap(True)
        self.level_desc.setFixedHeight(36)
        af.addRow(self.level_desc)
        self.learn = QCheckBox("Aprender com as partidas do laboratório")
        self.learn.setToolTip(
            "Guarda localmente o resultado de cada lance das aberturas jogadas aqui e favorece, entre os "
            "lances aceitáveis do nível, os que levaram a vitórias. Não vale para o Super inteligente."
        )
        self.learn.setChecked(self.settings.sandbox_learning)
        self.learn.setEnabled(self.learning is not None)
        self.learn.toggled.connect(self._levels_changed)
        af.addRow(self.learn)
        self.agent_controls = StartStopControl(start_text="Ativar agente")
        self.agent_controls.startRequested.connect(self.start_agent)
        self.agent_controls.pauseRequested.connect(sessions.pause)
        self.agent_controls.resumeRequested.connect(sessions.resume)
        self.agent_controls.stopRequested.connect(self.stop_agent)
        af.addRow(self.agent_controls)
        self.agent_msg = QLabel("")
        self.agent_msg.setFixedHeight(48)  # altura fixa: mensagens não podem mover o tabuleiro observado
        self.agent_msg.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.agent_msg.setWordWrap(True)
        self.agent_msg.setObjectName("Muted")
        af.addRow(self.agent_msg)
        side.addWidget(agent_box)

        cand_box = QGroupBox("Lances candidatos do agente")
        cbl = QVBoxLayout(cand_box)
        self.cands = CandidatesPanel("Opções na vez do agente", show_pick=True, allow_play=True)
        self.cands.playRequested.connect(self._play_chosen)
        self.cands.clear("Ative o agente: na vez dele aparecem os lances com probabilidades e tipos.")
        cbl.addWidget(self.cands)
        side.addWidget(cand_box)

        stats_box = QGroupBox("Contadores")
        sl = QVBoxLayout(stats_box)
        self.stats = QLabel("")
        self.stats.setObjectName("Mono")
        sl.addWidget(self.stats)
        side.addWidget(stats_box)

        perf_box = QGroupBox("Desempenho por nível · aprendizado")
        pl = QVBoxLayout(perf_box)
        self.perf = QLabel("")
        self.perf.setObjectName("Mono")
        self.perf.setWordWrap(True)
        pl.addWidget(self.perf)
        clear_btn = QPushButton("Limpar aprendizado e placar")
        clear_btn.clicked.connect(self._clear_learning)
        clear_btn.setEnabled(self.learning is not None)
        pl.addWidget(clear_btn)
        side.addWidget(perf_box)

        hist_box = QGroupBox("Partidas concluídas · replay")
        hl = QVBoxLayout(hist_box)
        self.history = QListWidget()
        self.history.currentRowChanged.connect(self._select_history)
        hl.addWidget(self.history)
        self.replay = ChessBoardWidget(theme=self.settings.sandbox_theme)
        self.replay.setMinimumSize(180, 180)
        hl.addWidget(self.replay)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.valueChanged.connect(self._replay_step)
        hl.addWidget(self.slider)
        exp = QPushButton("Exportar PGN da partida")
        exp.clicked.connect(self._export_selected)
        hl.addWidget(exp)
        side.addWidget(hist_box, 1)
        side_host = QWidget()
        side_host.setLayout(side)
        side_scroll = QScrollArea()
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(QFrame.Shape.NoFrame)
        side_scroll.setWidget(side_host)
        side_scroll.setMinimumWidth(340)
        root.addWidget(side_scroll, 2)

        self.game.add_listener(self._game_changed_threadsafe)
        self.game.add_finish_listener(self._game_finished_threadsafe)
        self._dirty = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(50)
        sessions.bridge.state.connect(lambda _o, n, r: self.chip.set_state(n, r))
        sessions.bridge.message.connect(self._on_message)
        sessions.bridge.analysis.connect(self._on_analysis)
        sessions.runningChanged.connect(self._on_running)
        self._levels_changed()
        self._refresh_perf()
        self._refresh()

    # ------------------------------------------------------------- partida
    def _game_changed_threadsafe(self) -> None:
        self._dirty = True  # lido pelo timer na thread da UI

    def _game_finished_threadsafe(self, board: chess.Board, agent_color: chess.Color) -> None:
        if self.agent_running:  # só partidas em que o agente jogou entram no placar/aprendizado
            self._finished.append((board, agent_color))

    def _record_finished(self) -> None:
        while self._finished:
            board, agent_color = self._finished.pop(0)
            if self.learning is None:
                continue
            ctrl = self.sessions.controller
            try:
                acpl = agent_acpl(dict(ctrl.reviews), agent_color) if ctrl is not None else None
            except RuntimeError:  # dicionário mudou durante a cópia (thread do orquestrador)
                acpl = None
            agent_key, opp_key = self._run_levels
            try:
                self.learning.record_game(
                    board, agent_color, agent_key, opp_key, acpl, learn=self.learn.isChecked()
                )
            except Exception:
                log.exception("Falha ao registrar partida do laboratório")
        self._refresh_perf()

    def _levels_changed(self, *_: object) -> None:
        akey = str(self.agent_level.currentData())
        okey = str(self.opp_level.currentData())
        self.skill.setEnabled(okey == SKILL_KEY and not self.agent_running)
        self.agent_style.setEnabled(akey not in ("super", MANUAL_KEY) and not self.agent_running)
        self.settings.sandbox_agent_style = str(self.agent_style.currentData())
        self._game_form.setRowVisible(self.skill, okey == SKILL_KEY)
        text = (
            "Na vez do agente, você escolhe entre os candidatos e ele executa o lance."
            if akey == MANUAL_KEY
            else level(akey).description
        )
        if akey not in ("super", MANUAL_KEY) and self.learn.isChecked():
            text += " Usa o histórico aprendido."
        self.level_desc.setText(text)
        self.settings.sandbox_agent_level = akey
        self.settings.sandbox_opponent_level = okey
        self.settings.sandbox_learning = self.learn.isChecked()

    def _refresh_perf(self) -> None:
        if self.learning is None:
            self.perf.setText("Aprendizado indisponível (SQLite).")
            return
        try:
            records = self.learning.level_records()
            games, moves = self.learning.counts()
        except Exception as exc:
            self.perf.setText(f"Falha ao ler o histórico: {exc}")
            return
        lines = [f"{games} partidas registradas · {moves} lances aprendidos"]
        for r in records[:8]:
            acpl = f" · perda média {r.avg_acpl / 100:.2f}" if r.avg_acpl is not None else ""
            lines.append(
                f"{_level_label(r.agent_level)} × {_level_label(r.opponent_level)}: {r.games} partidas\n"
                f"  V {r.wins} · E {r.draws} · D {r.losses} ({r.score_pct:.0f}%){acpl}"
            )
        if not records:
            lines.append("Ative o agente para começar a medir (Nova partida automática a cada fim).")
        self.perf.setText("\n".join(lines))

    def _clear_learning(self) -> None:
        if self.learning is None:
            return
        ans = QMessageBox.question(
            self, "Limpar aprendizado", "Apagar o placar por nível e todos os lances aprendidos?"
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.learning.clear()
            self._refresh_perf()

    def _on_analysis(self, a: EngineAnalysis) -> None:
        if not self.agent_running:
            return
        board = chess.Board(a.fen)
        if board.turn != self.game.agent_color or board.is_game_over():
            self.cands.clear("Vez do adversário…")
            return
        akey = self._run_levels[0]
        strength = LEVELS.get(akey) if akey != "super" else None
        book = self.learning if self.learn.isChecked() and strength is not None else None
        style = PlayStyle(str(self.agent_style.currentData()))
        cands = build_candidates(board, a, strength, book, style)
        title = (
            "Escolha o lance do agente"
            if akey == MANUAL_KEY
            else f"Opções na vez do agente ({_level_label(akey)})"
        )
        self.cands.set_candidates(cands, style_options(cands), title)
        self._cands_pid = a.position_id

    def _play_chosen(self, uci: str) -> None:
        ctrl = self.sessions.controller
        if ctrl is None or not self.agent_running:
            return
        self.cands.set_play_enabled(False)
        ctrl.choose_move(uci)

    def _poll(self) -> None:
        ctrl = self.sessions.controller
        if self.agent_running and ctrl is not None and self._run_levels[0] == MANUAL_KEY:
            waiting = ctrl.awaiting_choice_position_id
            enabled = waiting is not None and waiting == getattr(self, "_cands_pid", None)
            if enabled != self.cands.play_enabled:
                self.cands.set_play_enabled(enabled)
        if self._finished:
            self._record_finished()
        if self._dirty:
            self._dirty = False
            self._refresh()

    def _refresh(self) -> None:
        self.board.update()
        st = self.game.stats
        ctrl = self.sessions.controller
        verified = ctrl.verified_moves if ctrl is not None and self.agent_running else 0
        self.stats.setText(
            f"partidas iniciadas {st.games_started} · concluídas {st.games_finished}\n"
            f"agente: V {st.agent_wins} · D {st.agent_losses} · E {st.draws}\n"
            f"lances do agente {st.agent_moves} · confirmados na tela {verified}\n"
            f"ações rejeitadas pela sandbox {st.rejected_actions}"
        )
        if self.history.count() != len(self.game.history):
            self.history.clear()
            for i, g in enumerate(self.game.history):
                self.history.addItem(
                    f"#{i + 1}  {g.headers['White']} × {g.headers['Black']}  {g.headers['Result']}"
                )
        if self.game.is_over and self.agent_running:
            QTimer.singleShot(1500, self._auto_next_game)

    def _auto_next_game(self) -> None:
        if self.agent_running and self.game.is_over:
            self.game.new_game()

    def new_game(self) -> None:
        agent = chess.WHITE if self.color.currentIndex() == 0 else chess.BLACK
        self.game.new_game(agent)
        self.model.selected = None
        self.model.promotion = None
        self.model.orientation = (
            Orientation.WHITE_BOTTOM if agent == chess.WHITE else Orientation.BLACK_BOTTOM
        )
        self.board.set_model(self.model)
        self.settings.sandbox_agent_color = "white" if agent == chess.WHITE else "black"
        self._refresh()

    def _set_theme(self, name: str) -> None:
        self.board.theme = name
        self.replay.theme = name
        self.settings.sandbox_theme = name
        self.board.update()

    # --------------------------------------------------------------- agente
    def _board_region(self) -> Region:
        """Região física da tela que contém este tabuleiro (+ margem para a calibração)."""
        r = self.board.board_rect()
        top_left = self.board.mapToGlobal(r.topLeft().toPoint())
        win = self.board.window().windowHandle()
        screen = win.screen() if win is not None else None
        if screen is None:
            raise RuntimeError("Janela sem tela associada")
        g = screen.geometry()
        mapping = build_mapping(screen.name(), (g.x(), g.y(), g.width(), g.height()), screen.devicePixelRatio(),
                                list_monitors())  # fmt: skip
        m = CAPTURE_MARGIN
        rect = QRectF(top_left.x() - m, top_left.y() - m, r.width() + 2 * m, r.height() + 2 * m)
        return mapping.logical_rect_to_region(rect.x(), rect.y(), rect.width(), rect.height())

    def start_agent(self) -> None:
        if self.agent_running:
            return
        if self.game.is_over:
            self.new_game()
        agent = chess.WHITE if self.color.currentIndex() == 0 else chess.BLACK
        if agent != self.game.agent_color or self.game.board.move_stack:
            self.new_game()
        self.model.agent_controlled = agent
        executor = LocalSandboxExecutor(QtSandboxTarget(self.board))
        # Marca como ativo ANTES de iniciar (os sinais de estado chegam durante o start) e trava a
        # geometria do tabuleiro antes de medir a região da tela.
        self.agent_running = True
        self._screen_source = self.source.currentIndex() == 0
        self.board.setFixedSize(self.board.size())
        try:
            if self.source.currentIndex() == 0:
                self._require_board_visible()
                region = self._board_region()
                capture = start_with_fallback(self.settings.capture_backend, region, self.settings.target_fps)
                capture.stop()  # o controlador inicia a captura
                src = f"tela {region.width}x{region.height}@{region.left},{region.top} ({capture.name})"
            else:
                size = int(self.board.board_rect().width())
                orient = self.model.orientation
                margin = CAPTURE_MARGIN

                def render() -> np.ndarray:
                    b, last, _ = self.game.snapshot()
                    hl = (last.from_square, last.to_square) if last else ()
                    return render_board_rgb(b, size, orient, self.board.theme, margin=margin, highlights=hl)

                capture = CallableCapture(
                    render, (size + 2 * margin, size + 2 * margin), self.settings.target_fps
                )
                src = "renderização interna do laboratório"
            akey = str(self.agent_level.currentData())
            okey = "humano" if self.opp_kind.currentIndex() != 0 else str(self.opp_level.currentData())
            self._run_levels = (akey, okey)
            book = self.learning if self.learn.isChecked() else None
            manual = akey == MANUAL_KEY
            policy = (
                None
                if manual
                else MovePolicy(level(akey), book, style=PlayStyle(str(self.agent_style.currentData())))
            )
            self.sessions.start(
                capture,
                SessionMode.SANDBOX_AUTOPLAY,
                src,
                executor,
                agent,
                move_policy=policy,
                manual_choice=manual,
            )
        except Exception as exc:
            log.exception("Falha ao iniciar agente")
            self.agent_running = False
            self.model.agent_controlled = None
            self._unlock_board()
            self.agent_msg.setText(f"Não foi possível iniciar: {exc}")
            return
        self.agent_controls.set_running(True, False)
        for w in (self.agent_level, self.opp_level, self.skill, self.learn, self.agent_style):
            w.setEnabled(False)  # o nível vale para a sessão inteira; mude com o agente parado
        self.board.window().installEventFilter(self)
        self._start_opponent()
        self.agent_msg.setText(f"Observando via {src}. Mantenha o tabuleiro visível e a janela parada.")

    def _start_opponent(self) -> None:
        if self.opp_kind.currentIndex() != 0:
            self.model.controls = {chess.WHITE, chess.BLACK}
            return
        try:
            from argus.chess.stockfish_client import EngineOptions, StockfishClient

            okey = str(self.opp_level.currentData())
            strength = LEVELS.get(okey)
            client = StockfishClient(
                self.settings.stockfish_path or None,
                EngineOptions(threads=1, hash_mb=16, skill_level=None if strength else self.skill.value()),
            )
            self.opponent = StockfishOpponent(
                self.game, client, time_s=self.opp_time.value(), strength=strength
            )
            self.opponent.start()
        except Exception as exc:
            self.agent_msg.setText(f"Adversário Stockfish indisponível ({exc}); jogue você pelo outro lado.")
            self.opponent = None

    def _require_board_visible(self) -> None:
        """Captura de tela só faz sentido se o tabuleiro inteiro estiver visível na janela."""
        r = self.board.board_rect().toAlignedRect()
        visible = self.board.visibleRegion()
        if not self.board.isVisible() or not QRegion(r).subtracted(visible).isEmpty():
            raise RuntimeError(
                "o tabuleiro não está totalmente visível — aumente a janela ou use a renderização interna"
            )
        win = self.board.window()
        top_left = self.board.mapTo(win, r.topLeft())
        bottom_right = self.board.mapTo(win, r.bottomRight())
        if not (win.rect().contains(top_left) and win.rect().contains(bottom_right)):
            raise RuntimeError(
                "o tabuleiro está fora da janela — aumente a janela ou use a renderização interna"
            )

    def _unlock_board(self) -> None:
        self.board.setMinimumSize(240, 240)
        self.board.setMaximumSize(16777215, 16777215)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        """Se a janela se mover/redimensionar durante a observação por tela, reposiciona a região.

        O tabuleiro pertence ao próprio app, então sua posição física é conhecida com exatidão.
        """
        if (
            self.agent_running
            and getattr(self, "_screen_source", False)
            and event.type() in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.WindowStateChange)
        ):
            QTimer.singleShot(150, self._follow_board)
        return False

    def _follow_board(self) -> None:
        ctrl = self.sessions.controller
        if not self.agent_running or ctrl is None or ctrl.capture is None:
            return
        try:
            region = self._board_region()
        except RuntimeError:
            return
        if region != ctrl.capture.region:
            ctrl.select_region(region)
            self.agent_msg.setText("Janela movida: região de captura reposicionada e grade recalibrada.")

    def stop_agent(self) -> None:
        self.sessions.stop()

    def _on_running(self, running: bool, paused: bool) -> None:
        self.agent_controls.set_running(running and self.agent_running, paused)
        if paused and self.opponent is not None:
            self.opponent.set_enabled(False)
        elif running and self.opponent is not None:
            self.opponent.set_enabled(True)
        if not running and self.agent_running:
            self.agent_running = False
            self._record_finished()
            self.cands.clear("Agente parado.")
            self.agent_level.setEnabled(True)
            self.opp_level.setEnabled(True)
            self.learn.setEnabled(self.learning is not None)
            self._levels_changed()
            self._unlock_board()
            self.board.window().removeEventFilter(self)
            self.model.agent_controlled = None
            if self.opponent is not None:
                opp, self.opponent = self.opponent, None
                opp.set_enabled(False)
                threading.Thread(target=opp.stop, daemon=True).start()
            self.agent_msg.setText("Agente parado. Você tem controle total do tabuleiro.")

    def _on_message(self, level: str, text: str) -> None:
        if self.agent_running:
            self.agent_msg.setText(text)

    # --------------------------------------------------------------- replay
    def _select_history(self, row: int) -> None:
        if 0 <= row < len(self.game.history):
            game = self.game.history[row]
            n = len(list(game.mainline_moves()))
            self.slider.setRange(0, n)
            self.slider.setValue(n)
            self._replay_step(n)

    def _replay_step(self, ply: int) -> None:
        row = self.history.currentRow()
        if not 0 <= row < len(self.game.history):
            return
        game = self.game.history[row]
        board = game.board()
        last = None
        for i, mv in enumerate(game.mainline_moves()):
            if i >= ply:
                break
            board.push(mv)
            last = mv
        self.replay.set_position(board, Orientation.WHITE_BOTTOM, None, last)

    def _export_selected(self) -> None:
        row = self.history.currentRow()
        if not 0 <= row < len(self.game.history):
            return
        path, _ = QFileDialog.getSaveFileName(self, "Exportar PGN", f"argus-lab-{row + 1}.pgn", "PGN (*.pgn)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(str(self.game.history[row]) + "\n")

    def shutdown(self) -> None:
        if self.opponent is not None:
            self.opponent.stop()
            self.opponent = None
