"""Jogar & Treinar: torneio entre personalidades, seu rating/conquistas e treino dos seus erros."""

from __future__ import annotations

import logging
import threading
import time

import chess
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from argus.chess.maia import available_ratings
from argus.chess.openings import book_if_ready
from argus.chess.personality import PERSONALITIES
from argus.domain.types import Orientation
from argus.sandbox.game import SandboxBoardModel, SandboxGame
from argus.sandbox.tournament import BotSpec, TournamentResult, run_tournament
from argus.storage.progress import ACHIEVEMENTS, YOU, ProgressStore, Puzzle
from argus.ui.components.chess_board_widget import ChessBoardWidget
from argus.ui.session_manager import SessionManager

log = logging.getLogger(__name__)


class LineChart(QWidget):
    """Linha simples (ex.: seu rating ao longo do tempo)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.values: list[float] = []
        self.caption = ""

    def set_values(self, values: list[float], caption: str = "") -> None:
        self.values = values
        self.caption = caption
        self.update()

    def paintEvent(self, _e: object) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(QRectF(self.rect()), QColor("#11161c"))
        r = QRectF(self.rect()).adjusted(40, 10, -10, -20)
        p.setPen(QColor("#8b97a5"))
        if len(self.values) < 2:
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, self.caption or "jogue partidas para ver a evolução")
            p.end()
            return
        lo, hi = min(self.values), max(self.values)
        pad = max(20.0, (hi - lo) * 0.1)
        lo, hi = lo - pad, hi + pad
        for v in (lo, (lo + hi) / 2, hi):
            yy = r.bottom() - (v - lo) / (hi - lo) * r.height()
            p.setPen(QPen(QColor("#2a333e"), 1))
            p.drawLine(QPointF(r.left(), yy), QPointF(r.right(), yy))
            p.setPen(QColor("#8b97a5"))
            p.drawText(QRectF(0, yy - 7, 36, 14), Qt.AlignmentFlag.AlignRight, f"{v:.0f}")
        path = QPainterPath()
        n = len(self.values)
        for i, v in enumerate(self.values):
            pt = QPointF(r.left() + i / (n - 1) * r.width(), r.bottom() - (v - lo) / (hi - lo) * r.height())
            if i == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        p.setPen(QPen(QColor("#2bd4c4"), 2))
        p.drawPath(path)
        p.setPen(QColor("#8b97a5"))
        p.drawText(QRectF(r.left(), r.bottom() + 2, r.width(), 16), Qt.AlignmentFlag.AlignLeft, self.caption)
        p.end()


class _TourBridge(QObject):
    progress = Signal(int, int, str)
    finished = Signal(object)


class PlayPage(QWidget):
    def __init__(self, sessions: SessionManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.sessions = sessions
        try:
            self.progress: ProgressStore | None = ProgressStore()
        except Exception:
            log.exception("Progresso indisponível")
            self.progress = None
        root = QVBoxLayout(self)
        title = QLabel("Jogar & Treinar")
        title.setObjectName("Title")
        root.addWidget(title)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_tournament(), "Torneio de personalidades")
        self.tabs.addTab(self._build_rating(), "Seu rating e conquistas")
        self.tabs.addTab(self._build_puzzles(), "Treino dos seus erros")
        self.tabs.currentChanged.connect(lambda _i: self.refresh())
        self.refresh()

    # ============================================================== torneio
    def _build_tournament(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        left = QVBoxLayout()
        box = QGroupBox("Participantes")
        bl = QVBoxLayout(box)
        self.tour_checks: dict[str, QCheckBox] = {}
        for key, pers in PERSONALITIES.items():
            if pers.rival:
                continue  # o Rival estuda VOCÊ; num torneio de bots ele não tem o que aprender
            cb = QCheckBox(f"{pers.label} — {pers.description}")
            cb.setChecked(key in ("equilibrado", "atacante", "muralha", "posicional"))
            bl.addWidget(cb)
            self.tour_checks[key] = cb
        self.tour_maia: dict[int, QCheckBox] = {}
        for r in available_ratings():
            cb = QCheckBox(f"Maia {r} (rede humana)")
            bl.addWidget(cb)
            self.tour_maia[r] = cb
        if not self.tour_maia:
            hint = QLabel("Maia não instalado (scripts\\install.ps1 -WithMaia) — só personalidades.")
            hint.setObjectName("Muted")
            bl.addWidget(hint)
        left.addWidget(box)
        form = QGridLayout()
        form.addWidget(QLabel("Força dos bots (0–100)"), 0, 0)
        self.tour_strength = QSpinBox()
        self.tour_strength.setRange(0, 100)
        self.tour_strength.setValue(50)
        form.addWidget(self.tour_strength, 0, 1)
        form.addWidget(QLabel("Partidas por par"), 1, 0)
        self.tour_games = QSpinBox()
        self.tour_games.setRange(1, 20)
        self.tour_games.setValue(2)
        form.addWidget(self.tour_games, 1, 1)
        form.addWidget(QLabel("Tempo por lance (s)"), 2, 0)
        self.tour_time = QDoubleSpinBox()
        self.tour_time.setRange(0.01, 2.0)
        self.tour_time.setSingleStep(0.05)
        self.tour_time.setValue(0.05)
        form.addWidget(self.tour_time, 2, 1)
        left.addLayout(form)
        row = QHBoxLayout()
        self.tour_start = QPushButton("Começar torneio")
        self.tour_start.clicked.connect(self.start_tournament)
        row.addWidget(self.tour_start)
        self.tour_stop = QPushButton("Parar")
        self.tour_stop.setEnabled(False)
        self.tour_stop.clicked.connect(self.stop_tournament)
        row.addWidget(self.tour_stop)
        left.addLayout(row)
        self.tour_bar = QProgressBar()
        left.addWidget(self.tour_bar)
        self.tour_msg = QLabel("")
        self.tour_msg.setWordWrap(True)
        left.addWidget(self.tour_msg)
        left.addStretch(1)
        lay.addLayout(left, 2)
        right = QVBoxLayout()
        right.addWidget(QLabel("<b>Classificação</b>"))
        self.tour_table = QTableWidget(0, 6)
        self.tour_table.setHorizontalHeaderLabels(["Bot", "Pontos", "V", "E", "D", "Rating"])
        self.tour_table.horizontalHeader().setStretchLastSection(False)
        self.tour_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tour_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tour_table.verticalHeader().setVisible(False)
        right.addWidget(self.tour_table, 2)
        right.addWidget(QLabel("<b>Partidas</b>"))
        self.tour_games_list = QListWidget()
        right.addWidget(self.tour_games_list, 1)
        lay.addLayout(right, 3)
        self._tour_bridge = _TourBridge()
        self._tour_bridge.progress.connect(self._tour_progress)
        self._tour_bridge.finished.connect(self._tour_finished)
        self._tour_stop = threading.Event()
        self._tour_thread: threading.Thread | None = None
        return w

    def tournament_bots(self) -> list[BotSpec]:
        bots = [
            BotSpec(k, self.tour_strength.value()) for k, cb in self.tour_checks.items() if cb.isChecked()
        ]
        bots += [BotSpec(maia=r) for r, cb in self.tour_maia.items() if cb.isChecked()]
        return bots

    def start_tournament(self) -> None:
        bots = self.tournament_bots()
        if len(bots) < 2:
            self.tour_msg.setText("Escolha pelo menos dois participantes.")
            return
        client = self.sessions.services.make_engine()
        if client is None:
            self.tour_msg.setText("Stockfish não encontrado.")
            return
        self._tour_stop.clear()
        self.tour_start.setEnabled(False)
        self.tour_stop.setEnabled(True)
        self.tour_games_list.clear()
        games, t = self.tour_games.value(), self.tour_time.value()
        total = len(bots) * (len(bots) - 1) // 2 * games
        self.tour_bar.setRange(0, total)
        self.tour_bar.setValue(0)
        self.tour_msg.setText(f"{len(bots)} bots · {total} partidas…")

        def work() -> None:
            try:
                res = run_tournament(
                    bots,
                    client,
                    games,
                    t,
                    store=self.progress,
                    openings=book_if_ready(),
                    on_game=lambda d, n, w, b, r: self._tour_bridge.progress.emit(d, n, f"{w} × {b}: {r}"),
                    stop=self._tour_stop,
                    seed=int(time.time()),
                )
            except Exception as exc:
                log.exception("Torneio falhou")
                res = TournamentResult(cancelled=True)
                self._tour_bridge.progress.emit(0, 0, f"Erro: {exc}")
            finally:
                client.close()
            self._tour_bridge.finished.emit(res)

        self._tour_thread = threading.Thread(target=work, name="argus-tournament", daemon=True)
        self._tour_thread.start()

    def stop_tournament(self) -> None:
        self._tour_stop.set()
        self.tour_msg.setText("Parando ao fim da partida atual…")

    def _tour_progress(self, done: int, total: int, text: str) -> None:
        self.tour_bar.setValue(done)
        self.tour_games_list.addItem(text)
        self.tour_games_list.scrollToBottom()

    def _tour_finished(self, res: TournamentResult) -> None:
        self.tour_start.setEnabled(True)
        self.tour_stop.setEnabled(False)
        self.tour_table.setRowCount(len(res.standings))
        for i, st in enumerate(res.standings):
            vals = [
                st.name,
                f"{st.points:g}",
                str(st.wins),
                str(st.draws),
                str(st.losses),
                f"{st.rating:.0f}",
            ]
            for j, v in enumerate(vals):
                self.tour_table.setItem(i, j, QTableWidgetItem(v))
        if res.cancelled:
            self.tour_msg.setText("Torneio interrompido (classificação parcial).")
        else:
            champ = res.standings[0].name if res.standings else "—"
            self.tour_msg.setText(f"Campeão: <b>{champ}</b>")
            if self.progress is not None and self.progress.unlock("tournament"):
                self.tour_msg.setText(self.tour_msg.text() + f" · 🏆 {ACHIEVEMENTS['tournament'][0]}")
        self.last_tournament = res
        self.refresh()

    # ================================================================ rating
    def _build_rating(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        left = QVBoxLayout()
        self.you_lbl = QLabel("")
        self.you_lbl.setStyleSheet("font-size: 22pt; font-weight: 800;")
        left.addWidget(self.you_lbl)
        note = QLabel(
            "Rating local do ARGUS (Elo, K=32 nas 20 primeiras partidas): relativo aos bots deste app, não é "
            "FIDE nem Lichess. Sobe quando você vence bots no Laboratório (Adversário: Humano)."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        left.addWidget(note)
        self.rating_chart = LineChart()
        left.addWidget(self.rating_chart)
        left.addWidget(QLabel("<b>Tabela de ratings</b>"))
        self.board_table = QTableWidget(0, 3)
        self.board_table.setHorizontalHeaderLabels(["Jogador", "Rating", "Partidas"])
        self.board_table.horizontalHeader().setStretchLastSection(False)
        self.board_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.board_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.board_table.verticalHeader().setVisible(False)
        left.addWidget(self.board_table, 1)
        lay.addLayout(left, 3)
        right = QVBoxLayout()
        right.addWidget(QLabel("<b>Conquistas</b>"))
        self.ach_list = QListWidget()
        right.addWidget(self.ach_list, 1)
        lay.addLayout(right, 2)
        return w

    # ============================================================ exercícios
    def _build_puzzles(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        self.pz_game = SandboxGame()
        self.pz_model = SandboxBoardModel(self.pz_game)
        self.pz_board = ChessBoardWidget()
        self.pz_board.coordinates = True
        self.pz_board.set_model(self.pz_model)
        self.pz_board.moveMade.connect(self._pz_moved)
        lay.addWidget(self.pz_board, 3)
        side = QVBoxLayout()
        self.pz_head = QLabel("")
        self.pz_head.setStyleSheet("font-size: 14pt; font-weight: 700;")
        self.pz_head.setWordWrap(True)
        side.addWidget(self.pz_head)
        self.pz_detail = QLabel("")
        self.pz_detail.setWordWrap(True)
        side.addWidget(self.pz_detail)
        row = QHBoxLayout()
        for text, slot in (
            ("Próximo", self.next_puzzle),
            ("Mostrar solução", self.show_solution),
            ("Tentar de novo", self.retry_puzzle),
        ):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        side.addLayout(row)
        self.pz_stats = QLabel("")
        self.pz_stats.setObjectName("Muted")
        side.addWidget(self.pz_stats)
        how = QLabel(
            "Os exercícios vêm das posições em que VOCÊ errou (erro ou erro grave) no Monitor (com 'Eu jogo "
            "de' definido) e nas suas partidas no Laboratório. Vale qualquer lance a até 0,5 peão do melhor."
        )
        how.setObjectName("Muted")
        how.setWordWrap(True)
        side.addWidget(how)
        side.addStretch(1)
        lay.addLayout(side, 2)
        self._pz: Puzzle | None = None
        self._pz_queue: list[Puzzle] = []
        self._pz_solved_now = False
        return w

    def next_puzzle(self) -> None:
        if self.progress is None:
            return
        if not self._pz_queue:
            self._pz_queue = self.progress.puzzles(only_unsolved=True) or self.progress.puzzles()
        if not self._pz_queue:
            self._pz = None
            self.pz_head.setText("Nenhum exercício ainda")
            self.pz_detail.setText(
                "Jogue partidas com sua cor definida: cada erro seu vira um exercício aqui."
            )
            return
        self._pz = self._pz_queue.pop(0)
        self._load_puzzle()

    def _load_puzzle(self) -> None:
        pz = self._pz
        if pz is None:
            return
        board = chess.Board(pz.fen)
        self.pz_game.new_game(board.turn, start=board)
        self.pz_model.orientation = (
            Orientation.WHITE_BOTTOM if board.turn == chess.WHITE else Orientation.BLACK_BOTTOM
        )
        self.pz_model.controls = {board.turn}
        self.pz_model.selected = None
        self.pz_board.set_model(self.pz_model)
        self.pz_board.set_arrows([])
        side = "Brancas" if board.turn == chess.WHITE else "Pretas"
        self.pz_head.setText(f"Jogam as {side}: ache um lance melhor")
        self.pz_detail.setText(
            f"Na partida você jogou <b>{pz.played_san}</b> aqui e perdeu {pz.loss_cp / 100:.1f} peão."
            f" Origem: {pz.source}. Tentativas: {pz.attempts}."
        )
        self._pz_solved_now = False

    def _pz_moved(self) -> None:
        pz = self._pz
        _board, last, _ = self.pz_game.snapshot()
        if pz is None or last is None or self.progress is None:
            return
        ok = self.progress.attempt_puzzle(pz.id, last.uci())
        before = chess.Board(pz.fen)
        san = before.san(last)
        if ok:
            self._pz_solved_now = True
            streak = self.progress.bump("puzzle_streak")
            self.pz_head.setText(f"Correto! {san} ✔")
            best = before.san(chess.Move.from_uci(pz.best_uci))
            msg = (
                f"O melhor do motor era {best}."
                if pz.best_uci != last.uci()
                else "Era exatamente o melhor lance."
            )
            if streak >= 5 and self.progress.unlock("puzzle5"):
                msg += f" 🏆 {ACHIEVEMENTS['puzzle5'][0]}"
            self.pz_detail.setText(msg + f" Sequência: {streak:.0f}.")
        else:
            self.progress.bump("puzzle_streak", reset=True)
            self.pz_head.setText(f"{san} não resolve — tente de novo")
            QTimer.singleShot(700, self.retry_puzzle)
        self._refresh_pz_stats()

    def retry_puzzle(self) -> None:
        if self._pz is not None:
            self._load_puzzle()

    def show_solution(self) -> None:
        pz = self._pz
        if pz is None:
            return
        mv = chess.Move.from_uci(pz.best_uci)
        from argus.ui.components.chess_board_widget import BoardArrow

        self.pz_board.set_arrows([BoardArrow(mv.from_square, mv.to_square, "#3fb950", "solução")])
        board = chess.Board(pz.fen)
        alts = [board.san(chess.Move.from_uci(u)) for u in pz.accepted]
        self.pz_detail.setText(f"Solução: <b>{board.san(mv)}</b>. Também valiam: {', '.join(alts)}.")

    def _refresh_pz_stats(self) -> None:
        if self.progress is None:
            return
        all_pz = self.progress.puzzles()
        solved = sum(p.solved for p in all_pz)
        self.pz_stats.setText(
            f"{solved}/{len(all_pz)} resolvidos · sequência atual {self.progress.counter('puzzle_streak'):.0f}"
        )

    # ================================================================= geral
    def refresh(self) -> None:
        if self.progress is None:
            return
        r, g = self.progress.rating(YOU)
        self.you_lbl.setText(f"Você: {r:.0f}  <span style='font-size:11pt'>({g} partidas)</span>")
        self.rating_chart.set_values([v for _, v in self.progress.history(YOU)], "seu rating por partida")
        rows = self.progress.leaderboard()
        self.board_table.setRowCount(len(rows))
        for i, (name, rating, games) in enumerate(rows):
            for j, v in enumerate((name, f"{rating:.0f}", str(games))):
                self.board_table.setItem(i, j, QTableWidgetItem(v))
        got = self.progress.achievements()
        self.ach_list.clear()
        for key, (title, desc) in ACHIEVEMENTS.items():
            when = got.get(key)
            mark = "🏆" if when else "🔒"
            extra = f" — {time.strftime('%d/%m/%Y', time.localtime(when))}" if when else ""
            item = QListWidgetItem(f"{mark} {title}: {desc}{extra}")
            if not when:
                item.setForeground(QColor("#8b97a5"))
            self.ach_list.addItem(item)
        self._refresh_pz_stats()
        if self._pz is None:
            self.next_puzzle()

    def shutdown(self) -> None:
        self._tour_stop.set()
