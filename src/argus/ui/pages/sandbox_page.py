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
from PySide6.QtGui import QRegion, QShowEvent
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
from argus.chess.coach import MoveReview
from argus.chess.fen import FenMetadata
from argus.chess.move_mix import MixPolicy, MoveMix
from argus.chess.narration import narrate
from argus.chess.openings import book_if_ready
from argus.chess.personality import PERSONALITIES, personality
from argus.chess.strength import (
    LEVELS,
    PRESET_VALUES,
    MovePolicy,
    level,
    maia_equivalent,
    strength_from_value,
)
from argus.chess.summary import summarize
from argus.domain.types import EngineAnalysis, Orientation, Region
from argus.execution.coordinate_transform import build_mapping
from argus.execution.local_sandbox import LocalSandboxExecutor
from argus.orchestrator.controller import SessionMode
from argus.sandbox.bots import (
    CUSTOM_KEY,
    bot_name,
    bot_openings,
    close_policy,
    level_options,
    level_value,
    make_policy,
    mirror_options,
)
from argus.sandbox.clock import STARTS, TIME_CONTROLS, fmt_clock, start_board
from argus.sandbox.game import SandboxBoardModel, SandboxGame
from argus.sandbox.opponent import StockfishOpponent
from argus.sandbox.render import THEMES, render_board_rgb
from argus.storage.learning import LearningStore, agent_acpl
from argus.storage.progress import ProgressStore, adapt_strength, initial_bot_rating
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
    if key.startswith("forca-"):
        return f"Força {key.split('-')[1]}"
    if key.startswith("maia-"):
        return f"Maia {key.split('-')[1]}"
    return {SKILL_KEY: "Stockfish (Skill Level)", "humano": "Humano", MANUAL_KEY: "Você escolhe"}.get(
        key, key
    )


def _slider(value: int) -> QSlider:
    sl = QSlider(Qt.Orientation.Horizontal)
    sl.setRange(0, 100)
    sl.setValue(value)
    sl.setPageStep(5)
    return sl


def _fill_personalities(combo: QComboBox, current: str) -> None:
    """Personalidades fixas + espelhos aprendidos por observação (``espelho:<jogador>``)."""
    combo.blockSignals(True)
    combo.clear()
    for key, pers in PERSONALITIES.items():
        combo.addItem(pers.label, key)
        combo.setItemData(combo.count() - 1, pers.description, Qt.ItemDataRole.ToolTipRole)
    for label, key, tip in mirror_options():
        combo.addItem(label, key)
        combo.setItemData(combo.count() - 1, tip, Qt.ItemDataRole.ToolTipRole)
    combo.setCurrentIndex(max(0, combo.findData(current)))
    combo.blockSignals(False)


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
        self._finished: list[tuple[chess.Board, chess.Color, str]] = []
        self._agent_policy: object = None
        self._last_narrated = -1
        self._narr_rng = __import__("random").Random()
        try:
            self.learning: LearningStore | None = LearningStore()
        except Exception:
            log.exception("Aprendizado do laboratório indisponível (SQLite)")
            self.learning = None
        try:
            self.progress: ProgressStore | None = ProgressStore()
        except Exception:
            log.exception("Progresso local indisponível (SQLite)")
            self.progress = None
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
        for label, key in level_options(include_skill=True):
            self.opp_level.addItem(label, key)
        idx = self.opp_level.findData(self.settings.sandbox_opponent_level)
        self.opp_level.setCurrentIndex(max(0, idx))
        self.opp_level.currentIndexChanged.connect(self._levels_changed)
        gf.addRow("Nível do adversário", self.opp_level)
        self.opp_strength = _slider(self.settings.sandbox_opponent_strength)
        self.opp_strength.valueChanged.connect(self._levels_changed)
        self.opp_strength_lbl = QLabel("")
        gf.addRow(self.opp_strength_lbl, self.opp_strength)
        self.opp_pers = QComboBox()
        _fill_personalities(self.opp_pers, self.settings.sandbox_opponent_personality)
        self.opp_pers.currentIndexChanged.connect(self._levels_changed)
        gf.addRow("Estilo do adv.", self.opp_pers)
        self.skill = QSpinBox()
        self.skill.setRange(0, 20)
        self.skill.setValue(self.settings.sandbox_opponent_skill)
        gf.addRow("Skill Level (0–20)", self.skill)
        self.opp_time = QDoubleSpinBox()
        self.opp_time.setRange(0.01, 5.0)
        self.opp_time.setSingleStep(0.05)
        self.opp_time.setValue(self.settings.sandbox_opponent_time_s)
        gf.addRow("Tempo do adv. (s)", self.opp_time)
        self.start_kind = QComboBox()
        self.start_kind.addItems(list(STARTS))
        self.start_kind.setToolTip(
            "Vantagem: o AGENTE joga sem a peça. Chess960: posição sorteada, sem roque."
        )
        gf.addRow("Início", self.start_kind)
        self.time_ctrl = QComboBox()
        self.time_ctrl.addItems(list(TIME_CONTROLS))
        self.time_ctrl.setToolTip(
            "Com relógio, os bots pensam mais (busca real do motor) quando têm mais tempo e erram mais "
            "com pouco tempo. Não há espera artificial."
        )
        gf.addRow("Relógio", self.time_ctrl)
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
        for label, key in level_options(include_manual=True):
            self.agent_level.addItem(label, key)
        idx = self.agent_level.findData(self.settings.sandbox_agent_level)
        self.agent_level.setCurrentIndex(max(0, idx))
        self.agent_level.currentIndexChanged.connect(self._levels_changed)
        af.addRow("Nível do agente", self.agent_level)
        self.agent_strength = _slider(self.settings.sandbox_agent_strength)
        self.agent_strength.valueChanged.connect(self._levels_changed)
        self.agent_strength_lbl = QLabel("")
        af.addRow(self.agent_strength_lbl, self.agent_strength)
        self.agent_pers = QComboBox()
        _fill_personalities(self.agent_pers, self.settings.sandbox_agent_personality)
        self.agent_pers.currentIndexChanged.connect(self._levels_changed)
        af.addRow("Personalidade", self.agent_pers)
        self.natural = QCheckBox("Jogo natural")
        self.natural.setToolTip(
            "Erra pouco em lances óbvios (recapturas) e mais em posições complexas, táticas e com pouco tempo no relógio"
        )
        self.natural.setChecked(self.settings.sandbox_natural)
        self.natural.toggled.connect(self._levels_changed)
        af.addRow(self.natural)
        self.adaptive = QCheckBox("Nivelamento automático")
        self.adaptive.setToolTip(
            "Depois de cada partida a força do agente sobe ou desce para o placar ficar perto de 50%"
        )
        self.adaptive.setChecked(self.settings.sandbox_adaptive)
        self.adaptive.toggled.connect(self._levels_changed)
        af.addRow(self.adaptive)
        self.level_desc = QLabel("")
        self.level_desc.setObjectName("Muted")
        self.level_desc.setWordWrap(True)
        self.level_desc.setFixedHeight(36)
        af.addRow(self.level_desc)
        self.learn = QCheckBox("Aprender com as partidas")
        self.learn.setToolTip(
            "Guarda localmente o resultado de cada lance das aberturas jogadas aqui e favorece, entre os "
            "lances aceitáveis do nível, os que levaram a vitórias. Não vale para o Super inteligente."
        )
        self.learn.setChecked(self.settings.sandbox_learning)
        self.learn.setEnabled(self.learning is not None)
        self.learn.toggled.connect(self._levels_changed)
        af.addRow(self.learn)
        mix_cfg = MoveMix.from_dict(self.settings.extra.get("move_mix"))
        self.mix_on = QCheckBox("Misturar lances: muito bons + aprendidos + razoáveis")
        self.mix_on.setToolTip(
            "Vale para o agente e para o adversário Stockfish. A cada lance o bot sorteia a fonte: "
            "muito bom (perde ≤ 0,25 para o melhor), aprendido (visto em partidas observadas ou que já "
            "venceu aqui; nunca um erro grave) ou razoável (perde 0,25–1,5: é assim que ele experimenta "
            "lances novos, e os que dão certo viram aprendidos). Com a mistura, a força vem dos pesos: "
            "medido, 50/30/20 joga entre Força 85 e 95 e 20/20/60 perto de Força 65."
        )
        self.mix_on.setChecked(bool((self.settings.extra.get("move_mix") or {}).get("on", False)))
        self.mix_on.toggled.connect(self._mix_changed)
        af.addRow(self.mix_on)
        mix_row = QHBoxLayout()
        self.mix_spins: dict[str, QSpinBox] = {}
        for key, label, value in (
            ("very_good", "Muito bons", mix_cfg.very_good),
            ("learned", "Aprendidos", mix_cfg.learned),
            ("reasonable", "Razoáveis", mix_cfg.reasonable),
        ):
            spin = QSpinBox()
            spin.setRange(0, 100)
            spin.setSuffix("%")
            spin.setValue(round(value))
            spin.setToolTip(f"Peso dos lances {label.lower()} (os pesos são normalizados)")
            spin.valueChanged.connect(self._mix_changed)
            mix_row.addWidget(QLabel(label))
            mix_row.addWidget(spin)
            self.mix_spins[key] = spin
        mix_host = QWidget()
        mix_host.setLayout(mix_row)
        mix_row.setContentsMargins(0, 0, 0, 0)
        af.addRow(mix_host)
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

        live_box = QGroupBox("Ao vivo")
        lvl = QVBoxLayout(live_box)
        self.clock_lbl = QLabel("")
        self.clock_lbl.setStyleSheet("font-size: 16pt; font-weight: 700;")
        self.clock_lbl.setFixedHeight(30)
        lvl.addWidget(self.clock_lbl)
        self.narration = QLabel("")
        self.narration.setWordWrap(True)
        self.narration.setFixedHeight(44)  # altura fixa: não pode mover o tabuleiro observado
        self.narration.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        lvl.addWidget(self.narration)
        self.summary_lbl = QLabel("O resumo aparece ao fim de cada partida.")
        self.summary_lbl.setWordWrap(True)
        self.summary_lbl.setObjectName("Muted")
        lvl.addWidget(self.summary_lbl)
        side.addWidget(live_box)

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
        side_scroll.setMinimumWidth(360)
        side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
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
            # o fim no tabuleiro recebido vale; sem ele (derrota por tempo), o resultado da partida
            outcome = board.outcome(claim_draw=True)
            result = outcome.result() if outcome is not None else self.game.outcome()[0]
            self._finished.append((board, agent_color, result))

    def _mix(self) -> MoveMix | None:
        if not self.mix_on.isChecked():
            return None
        return MoveMix(*(float(self.mix_spins[k].value()) for k in ("very_good", "learned", "reasonable")))

    def _mix_changed(self, *_: object) -> None:
        cfg = {k: spin.value() for k, spin in self.mix_spins.items()}
        self.settings.extra["move_mix"] = {"on": self.mix_on.isChecked(), **cfg}

    def _experience(self) -> object:
        return self.learning  # posição exata + estrutura de peões (``move_mix.LearnedMoves``)

    def _observed_only(self) -> bool:
        return bool(self.settings.extra.get("observed_only", False))

    def _observe_you(
        self, board: chess.Board, human: chess.Color, reviews: dict[int, MoveReview], opponent: str
    ) -> None:
        """Seus lances no laboratório também ensinam o seu espelho (estudo em segundo plano)."""
        if not self.settings.extra.get("observe_learn", True):
            return
        try:
            from argus.chess.observation import YOU
            from argus.storage.observation_store import ObservationStore
            from argus.ui.study_service import study_service

            added = ObservationStore().add_game(board, human, YOU, "Laboratório", reviews, opponent=opponent)
            if added is not None and self.settings.extra.get("observe_auto_study", True):
                study_service(self.settings).start()
        except Exception:
            log.exception("Falha ao registrar a partida para o aprendizado")

    def refresh_mirrors(self) -> None:
        """Atualiza os espelhos nos combos (novos perfis); não mexe durante uma partida do agente."""
        if self.agent_running:
            return
        _fill_personalities(self.agent_pers, str(self.agent_pers.currentData()))
        _fill_personalities(self.opp_pers, str(self.opp_pers.currentData()))

    def play_against_mirror(self, key: str) -> bool:
        """Página Aprendizado: o espelho joga no lugar do agente e VOCÊ joga o outro lado."""
        if self.agent_running:
            self.agent_msg.setText("Pare a partida do agente para trocar o adversário.")
            return False
        self.refresh_mirrors()
        idx = self.agent_pers.findData(key)
        if idx < 0:
            return False
        akey = str(self.agent_level.currentData())
        if akey in (MANUAL_KEY, SKILL_KEY) or akey.startswith("maia"):
            # manual/Skill não têm política e a Maia ignora o estilo; a força vem do perfil
            self.agent_level.setCurrentIndex(max(0, self.agent_level.findData(CUSTOM_KEY)))
        self.agent_pers.setCurrentIndex(idx)
        self.opp_kind.setCurrentIndex(1)  # Humano (você)
        you = "Pretas" if self.color.currentIndex() == 0 else "Brancas"
        self.agent_msg.setText(
            f"{self.agent_pers.currentText()} no lugar do agente: clique em Ativar agente e jogue de {you}."
        )
        return True

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh_mirrors()

    def _agent_value(self) -> int:
        return level_value(str(self.agent_level.currentData()), self.agent_strength.value())

    def _record_finished(self) -> None:
        while self._finished:
            board, agent_color, result = self._finished.pop(0)
            ctrl = self.sessions.controller
            try:
                reviews = dict(ctrl.reviews) if ctrl is not None else {}
                analyses = dict(ctrl.analysis_history) if ctrl is not None else {}
            except RuntimeError:  # dicionário mudou durante a cópia (thread do orquestrador)
                reviews, analyses = {}, {}
            acpl = agent_acpl(reviews, agent_color)
            agent_key, opp_key = self._run_levels
            agent_score = {"1-0": 1.0, "0-1": 0.0}.get(result, 0.5)
            if agent_color == chess.BLACK and result in ("1-0", "0-1"):
                agent_score = 1.0 - agent_score
            if self.learning is not None:
                try:
                    self.learning.record_game(
                        board,
                        agent_color,
                        agent_key,
                        opp_key,
                        acpl,
                        # com a mistura, a experiência é a fonte dos lances "aprendidos"
                        learn=self.learn.isChecked() or self.mix_on.isChecked(),
                        result=result,  # derrota no tempo não aparece no tabuleiro
                    )
                except Exception:
                    log.exception("Falha ao registrar partida do laboratório")
            summary = summarize(reviews, result)
            lines = list(summary.lines)
            for who, pol in (
                ("Agente", self._agent_policy),
                ("Adversário", getattr(self.opponent, "policy", None)),
            ):
                if isinstance(pol, MixPolicy):
                    if mixed := pol.summary():
                        lines.append(f"{who} — {mixed}")
                    pol.reset_counts()  # cada partida mostra a própria mistura
            try:
                lines += self._record_progress(board, agent_color, agent_score, reviews, analyses)
            except Exception:
                log.exception("Falha ao registrar progresso")
            self.summary_lbl.setText("<b>Resumo da partida</b><br>" + "<br>".join(lines))
            self._adapt(agent_score)
        self._refresh_perf()

    def _record_progress(
        self,
        board: chess.Board,
        agent_color: chess.Color,
        agent_score: float,
        reviews: dict[int, MoveReview],
        analyses: dict[int, EngineAnalysis],
    ) -> list[str]:
        """Elo local, conquistas, exercícios dos seus erros e o que o Rival aprende de você."""
        if self.progress is None:
            return []
        agent_key = str(self.agent_level.currentData())
        name = bot_name(agent_key, self.agent_strength.value(), str(self.agent_pers.currentData()))
        out: list[str] = []
        if self._run_levels[1] == "humano":
            human = not agent_color
            evals = [
                (a.lines[0].score_cp if a.lines and a.lines[0].score_cp is not None else 0)
                for a in analyses.values()
            ]
            worst = min((e if human == chess.WHITE else -e for e in evals), default=None)
            got = self.progress.record_human_game(
                board, human, name, initial_bot_rating(self._agent_value()), reviews, worst
            )
            from argus.storage.observation_store import ObservationStore

            ObservationStore()  # antes de gravar os lances do Rival: a migração única não os copia de novo
            self.progress.record_human_moves(board, human, reviews)
            self._observe_you(board, human, reviews, name)
            n = self.progress.add_puzzles_from_game(board, reviews, analyses, human, "laboratório")
            you, _ = self.progress.rating("Você")
            out.append(f"Seu rating local: {you:.0f}")
            if n:
                out.append(f"{n} novo(s) exercício(s) dos seus erros em Jogar & Treinar")
            out += [f"🏆 Conquista: {t}" for t in got]
        else:
            opp_key = str(self.opp_level.currentData())
            opp_name = bot_name(opp_key, self.opp_strength.value(), str(self.opp_pers.currentData()))
            if opp_name != name:
                self.progress.record_result(
                    name,
                    opp_name,
                    agent_score,
                    initial_bot_rating(self._agent_value()),
                    initial_bot_rating(level_value(opp_key, self.opp_strength.value())),
                )
        return out

    def _adapt(self, agent_score: float) -> None:
        """Nivelamento automático: ajusta a força do agente para a próxima partida."""
        if not self.adaptive.isChecked() or str(self.agent_level.currentData()).startswith(
            ("maia", MANUAL_KEY)
        ):
            return
        old = self._agent_value()
        new = adapt_strength(old, agent_score)
        self.agent_level.setCurrentIndex(self.agent_level.findData(CUSTOM_KEY))
        self.agent_strength.setValue(new)
        policy = self._agent_policy
        if isinstance(policy, MovePolicy):
            policy.strength = strength_from_value(new)
            ctrl = self.sessions.controller
            if ctrl is not None:
                ctrl.set_profile(ctrl.config.profile)  # recalcula as linhas MultiPV necessárias
        if new != old:
            self.agent_msg.setText(f"Nivelamento: força do agente {old} → {new}")

    def _levels_changed(self, *_: object) -> None:
        akey = str(self.agent_level.currentData())
        okey = str(self.opp_level.currentData())
        running = self.agent_running
        self.skill.setEnabled(okey == SKILL_KEY and not running)
        self._game_form.setRowVisible(self.skill, okey == SKILL_KEY)
        stockfish_agent = akey not in (MANUAL_KEY,) and not akey.startswith("maia")
        self.agent_pers.setEnabled(stockfish_agent and akey != "super" and not running)
        self.natural.setEnabled(stockfish_agent and akey != "super" and not running)
        self.agent_strength.setEnabled(akey == CUSTOM_KEY and not running)
        if akey in PRESET_VALUES:
            self.agent_strength.blockSignals(True)
            self.agent_strength.setValue(PRESET_VALUES[akey])
            self.agent_strength.blockSignals(False)
        self.agent_strength_lbl.setText(
            f"Força: {self.agent_strength.value()} ({maia_equivalent(self.agent_strength.value())})"
        )
        self.opp_strength.setEnabled(okey == CUSTOM_KEY and not running)
        if okey in PRESET_VALUES:
            self.opp_strength.blockSignals(True)
            self.opp_strength.setValue(PRESET_VALUES[okey])
            self.opp_strength.blockSignals(False)
        self.opp_strength_lbl.setText(
            f"Força: {self.opp_strength.value()} ({maia_equivalent(self.opp_strength.value())})"
        )
        self.opp_pers.setEnabled(
            okey not in (SKILL_KEY, "super") and not okey.startswith("maia") and not running
        )
        if akey == MANUAL_KEY:
            text = "Na vez do agente, você escolhe entre os candidatos e ele executa o lance."
        elif akey.startswith("maia"):
            text = "Rede Maia: escolhe o lance pela probabilidade de uma pessoa daquele rating jogá-lo."
        elif akey == CUSTOM_KEY:
            text = strength_from_value(self.agent_strength.value()).description
        else:
            text = level(akey).description
        pers = personality(str(self.agent_pers.currentData()))
        if stockfish_agent and akey != "super" and pers.key != "equilibrado":
            text = f"{pers.label}: {pers.description}"
        if akey not in ("super", MANUAL_KEY) and self.learn.isChecked():
            text += " Usa o histórico aprendido."
        self.level_desc.setText(text)
        self.settings.sandbox_agent_level = akey
        self.settings.sandbox_opponent_level = okey
        self.settings.sandbox_learning = self.learn.isChecked()
        self.settings.sandbox_agent_strength = self.agent_strength.value()
        self.settings.sandbox_opponent_strength = self.opp_strength.value()
        self.settings.sandbox_agent_personality = str(self.agent_pers.currentData())
        self.settings.sandbox_opponent_personality = str(self.opp_pers.currentData())
        self.settings.sandbox_natural = self.natural.isChecked()
        self.settings.sandbox_adaptive = self.adaptive.isChecked()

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
        policy = self._agent_policy
        strength = getattr(policy, "strength", None) if isinstance(policy, MovePolicy) else None
        if strength is not None and strength.temperature_cp <= 0:
            strength = None
        book = self.learning if self.learn.isChecked() and strength is not None else None
        cands = build_candidates(board, a, strength, book, openings=book_if_ready())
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

    def _tick_clock(self) -> None:
        clock = self.game.clock
        if clock is None:
            self.clock_lbl.setText("")
            return
        if self.game.check_flag():
            self.narration.setText("Bandeira caiu: derrota por tempo!")
        w = fmt_clock(clock.remaining(chess.WHITE))
        b = fmt_clock(clock.remaining(chess.BLACK))
        turn = self.game.board.turn
        self.clock_lbl.setText(
            f"{'▶ ' if turn == chess.WHITE else ''}Brancas {w}   ·   {'▶ ' if turn == chess.BLACK else ''}Pretas {b}"
        )

    def _narrate_last(self) -> None:
        board, last, _ = self.game.snapshot()
        n = len(board.move_stack)
        if last is None or n == self._last_narrated:
            return
        self._last_narrated = n
        before = board.copy()
        before.pop()
        ctrl = self.sessions.controller
        review = ctrl.reviews.get(n) if ctrl is not None and self.agent_running else None
        mover_is_agent = before.turn == self.game.agent_color
        pers = None
        if self.agent_running:
            pers = personality(
                str(self.agent_pers.currentData()) if mover_is_agent else str(self.opp_pers.currentData())
            )
        book = book_if_ready()
        named = book.name_of(board) if book is not None else None
        text = narrate(before, last, review, pers, self._narr_rng, named.label() if named else None)
        policy = self._agent_policy if mover_is_agent else getattr(self.opponent, "policy", None)
        choice = getattr(policy, "last_choice", None) if self.agent_running else None
        if choice is not None and choice.source and choice.move == last:
            text += f" [lance {choice.source}]"
            self.narration.setToolTip(choice.note or f"Fonte do lance: {choice.source}")
        self.narration.setText(text)

    def _poll(self) -> None:
        self._tick_clock()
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
            self._narrate_last()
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
            self.new_game(keep_color=True)
            self._announce_start()

    def _make_start(self, agent: chess.Color) -> chess.Board:
        return start_board(self.start_kind.currentText(), handicapped=agent)

    def _announce_start(self) -> None:
        """Início fora do padrão: o laboratório informa a posição (e os metadados) ao agente."""
        ctrl = self.sessions.controller
        board = self.game.start_board
        if ctrl is None or board.board_fen() == chess.Board().board_fen():
            return
        castling = board.castling_xfen() if board.castling_rights else "-"
        meta = FenMetadata(board.turn, castling, "-", 0, 1, verified=True)
        ctrl.set_initial_position(board.board_fen(), meta)

    def new_game(self, keep_color: bool = False) -> None:
        agent = (
            self.game.agent_color
            if keep_color
            else (chess.WHITE if self.color.currentIndex() == 0 else chess.BLACK)
        )
        self._last_narrated = -1
        self.game.new_game(agent, self._make_start(agent), TIME_CONTROLS[self.time_ctrl.currentText()])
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
        agent = chess.WHITE if self.color.currentIndex() == 0 else chess.BLACK
        self.new_game()  # partida nova com a cor, o início e o relógio escolhidos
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
            agent_rank = akey if akey != CUSTOM_KEY else f"forca-{self.agent_strength.value()}"
            opp_rank = okey if okey != CUSTOM_KEY else f"forca-{self.opp_strength.value()}"
            self._run_levels = (agent_rank, opp_rank)
            book = self.learning if self.learn.isChecked() else None
            manual = akey == MANUAL_KEY
            policy = make_policy(
                akey,
                self.agent_strength.value(),
                str(self.agent_pers.currentData()),
                natural=self.natural.isChecked(),
                book=book,
                openings=bot_openings(self._observed_only()),
                rival=self.progress,
                clock=self.game.remaining,
                observed_only=self._observed_only(),
                mix=self._mix(),
                experience=self._experience(),
            )
            self._agent_policy = policy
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
        self._announce_start()
        for w in self._config_widgets():
            w.setEnabled(False)  # vale para a sessão inteira; mude com o agente parado
        self.board.window().installEventFilter(self)
        self._start_opponent()
        self.agent_msg.setText(f"Observando via {src}. Mantenha o tabuleiro visível e a janela parada.")

    def _config_widgets(self) -> list[QWidget]:
        return [
            self.agent_level,
            self.agent_strength,
            self.agent_pers,
            self.natural,
            self.adaptive,
            self.opp_level,
            self.opp_strength,
            self.opp_pers,
            self.skill,
            self.learn,
            self.start_kind,
            self.time_ctrl,
            self.mix_on,
            *self.mix_spins.values(),
        ]

    def _start_opponent(self) -> None:
        if self.opp_kind.currentIndex() != 0:
            self.model.controls = {chess.WHITE, chess.BLACK}
            return
        try:
            from argus.chess.stockfish_client import EngineOptions, StockfishClient

            okey = str(self.opp_level.currentData())
            policy = make_policy(
                okey,
                self.opp_strength.value(),
                str(self.opp_pers.currentData()),
                natural=True,
                openings=bot_openings(self._observed_only()),
                clock=self.game.remaining,
                observed_only=self._observed_only(),
                mix=self._mix(),
                experience=self._experience(),
            )
            client = StockfishClient(
                self.settings.stockfish_path or None,
                EngineOptions(
                    threads=1, hash_mb=16, skill_level=self.skill.value() if okey == SKILL_KEY else None
                ),
            )
            self.opponent = StockfishOpponent(self.game, client, time_s=self.opp_time.value(), policy=policy)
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
            for w in self._config_widgets():
                w.setEnabled(True)
            self.learn.setEnabled(self.learning is not None)
            self._levels_changed()
            policy, self._agent_policy = self._agent_policy, None
            close_policy(policy)
            if self.game.clock is not None:
                self.game.clock.stop()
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
