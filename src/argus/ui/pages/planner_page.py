"""Planejador: monte as SUAS jogadas num tabuleiro de análise e veja o motor recalcular.

* Você joga os lances (dos dois lados) clicando no tabuleiro; a cada lance o Stockfish avalia o
  seu lance (melhor lance / boa / imprecisão / erro / erro grave), mostra a melhor resposta e a
  melhor continuação a partir da SUA jogada.
* Candidatos com cores/probabilidades (como no Monitor), jogadas conhecidas do livro de
  aberturas e o gráfico de avaliação da linha planejada.
* "Usar como plano" envia a linha para o Monitor, que acompanha se o plano está sendo seguido
  na partida real e se ainda vale.
* "Armadilhas práticas": lances que armam armadilhas contra um modelo humano (Maia, você ou o
  livro), calculados em segundo plano com um Stockfish próprio (``argus.chess.traps``).
* "Leitura da partida" da linha planejada: rumo da avaliação, estrutura e planos típicos, foco de
  cada lado, padrões e lances usados (``argus.chess.game_reading``).

Tabuleiro só deste app; nada é clicado em outras janelas.
"""

from __future__ import annotations

import logging
import threading

import chess
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent, QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from argus.chess.analysis import AnalysisProfile
from argus.chess.candidates import build_candidates, style_options
from argus.chess.coach import MoveReview, line_cp_white, pov, review_move
from argus.chess.game_reading import GameReading, read_game
from argus.chess.minigames import guess_points, plan_challenge
from argus.chess.openings import book_if_ready
from argus.chess.plan import Plan
from argus.chess.stockfish_client import (
    AnalysisService,
    EngineOptions,
    EngineUnavailableError,
    StockfishClient,
)
from argus.domain.types import EngineAnalysis, Orientation
from argus.sandbox.game import SandboxBoardModel, SandboxGame
from argus.storage.progress import ACHIEVEMENTS, ProgressStore
from argus.ui.components.candidates_panel import CandidatesPanel, candidate_color
from argus.ui.components.chess_board_widget import BoardArrow, ChessBoardWidget
from argus.ui.components.eval_chart import ChartMarker, EvalChart
from argus.ui.components.reading_panel import ReadingPanel
from argus.ui.components.traps_panel import TrapsPanel
from argus.ui.session_manager import SessionManager
from argus.ui.sounds import play as play_sound

log = logging.getLogger(__name__)


class _EngineBridge(QObject):
    result = Signal(object)  # EngineAnalysis (thread do motor -> thread da UI)
    human = Signal(str, object)  # fen, {uci: prob} da rede Maia


class PlannerPage(QWidget):
    addToRepertoire = Signal(str, object, object)  # FEN inicial, [uci], cor (Repertório.add_line)

    def __init__(self, sessions: SessionManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.sessions = sessions
        self.services = sessions.services
        self.game = SandboxGame(chess.WHITE)
        self.model = SandboxBoardModel(self.game)
        self.start_fen = chess.STARTING_FEN
        self.redo: list[chess.Move] = []
        self.cache: dict[str, EngineAnalysis] = {}  # fen -> análise (final quando completa)
        self.client: StockfishClient | None = None
        self.service: AnalysisService | None = None
        self._submitted: str | None = None
        self._bridge = _EngineBridge()
        self._bridge.result.connect(self._on_result)
        self._bridge.human.connect(self._on_human)
        self._maia: object = None
        self._maia_busy = False
        self._maia_pending: str | None = None
        self.guess_score = 0

        root = QHBoxLayout(self)
        left = QVBoxLayout()
        head = QHBoxLayout()
        title = QLabel("Planejador")
        title.setObjectName("Title")
        head.addWidget(title)
        head.addStretch(1)
        left.addLayout(head)
        note = QLabel(
            "Monte as suas jogadas: mova as peças dos dois lados e o Stockfish recalcula a cada lance — "
            "avalia o seu lance, mostra a melhor resposta e a melhor continuação a partir dele."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        left.addWidget(note)
        tools = QHBoxLayout()
        for text, slot in (
            ("Posição inicial", self.reset_start),
            ("Posição do Monitor", self.load_from_monitor),
            ("FEN…", self.ask_fen),
            ("◀ Voltar", self.undo),
            ("Avançar ▶", self.redo_move),
            ("Inverter", self.flip),
        ):
            b = QPushButton(text)
            b.clicked.connect(slot)
            tools.addWidget(b)
        left.addLayout(tools)
        self.board = ChessBoardWidget()
        self.board.coordinates = True
        self.board.set_model(self.model)
        self.board.moveMade.connect(self._user_moved)
        left.addWidget(self.board, 1)
        self.line_lbl = QLabel("")
        self.line_lbl.setWordWrap(True)
        self.line_lbl.setObjectName("Mono")
        left.addWidget(self.line_lbl)
        root.addLayout(left, 3)

        side = QVBoxLayout()
        me_row = QHBoxLayout()
        me_row.addWidget(QLabel("Minhas jogadas são das:"))
        self.my_color_cb = QComboBox()
        self.my_color_cb.addItems(["Brancas", "Pretas"])
        self.my_color_cb.currentIndexChanged.connect(lambda _i: self._refresh())
        me_row.addWidget(self.my_color_cb)
        self.guess_cb = QCheckBox("Adivinhe o lance")
        self.guess_cb.setToolTip(
            "Esconde as opções na SUA vez: jogue o lance que acha melhor e ganhe 3 pontos se for o melhor "
            "do motor, 1 se estiver entre os 3 primeiros"
        )
        self.guess_cb.toggled.connect(lambda _on: self._refresh())
        me_row.addWidget(self.guess_cb)
        me_row.addStretch(1)
        side.addLayout(me_row)
        self.guess_lbl = QLabel("")
        self.guess_lbl.setWordWrap(True)
        side.addWidget(self.guess_lbl)

        self.verdict = QFrame()
        self.verdict.setObjectName("Card")
        vl = QVBoxLayout(self.verdict)
        self.verdict_head = QLabel("Faça um lance no tabuleiro")
        self.verdict_head.setStyleSheet("font-size: 14pt; font-weight: 700;")
        self.verdict_head.setWordWrap(True)
        vl.addWidget(self.verdict_head)
        self.verdict_detail = QLabel("")
        self.verdict_detail.setWordWrap(True)
        vl.addWidget(self.verdict_detail)
        btns = QHBoxLayout()
        self.reply_btn = QPushButton("Jogar a melhor resposta")
        self.reply_btn.setToolTip("Aplica o melhor lance do motor para quem está na vez")
        self.reply_btn.clicked.connect(self.play_best)
        btns.addWidget(self.reply_btn)
        self.complete_btn = QPushButton("Completar a linha (4 lances)")
        self.complete_btn.setToolTip("Acrescenta os próximos lances da melhor continuação calculada")
        self.complete_btn.clicked.connect(self.complete_line)
        btns.addWidget(self.complete_btn)
        vl.addLayout(btns)
        self.opening_lbl = QLabel("")
        self.opening_lbl.setWordWrap(True)
        vl.addWidget(self.opening_lbl)
        side.addWidget(self.verdict)

        self.cands = CandidatesPanel(
            "Opções nesta posição", allow_play=True, play_hint=" 'Jogar' coloca o lance no tabuleiro."
        )
        self.cands.set_play_enabled(True)
        self.cands.selected.connect(self._candidate_clicked)
        self.cands.playRequested.connect(self._play_uci)
        side.addWidget(self.cands, 2)
        self.human_lbl = QLabel("")
        self.human_lbl.setWordWrap(True)
        self.human_lbl.setToolTip(
            "Rede Maia (CSSLab): probabilidade de uma pessoa de ~1500 no Lichess jogar cada lance nesta posição"
        )
        side.addWidget(self.human_lbl)
        self.traps = TrapsPanel(self._make_trap_engine, self.services.settings.extra, self._progress)
        self.traps.arrowsChanged.connect(self._paint_arrows)
        self.traps.changed.connect(self._update_traps)
        side.addWidget(self.traps)

        reading_box = QGroupBox("Leitura da partida (linha planejada)")
        rl = QVBoxLayout(reading_box)
        self.reading = ReadingPanel(title="")
        rl.addWidget(self.reading)
        side.addWidget(reading_box)

        known_box = QGroupBox("Jogadas conhecidas (livro de aberturas)")
        kl = QVBoxLayout(known_box)
        self.known = QListWidget()
        self.known.setMaximumHeight(130)
        self.known.itemDoubleClicked.connect(self._play_known)
        self.known.setToolTip("Duplo clique joga o lance")
        kl.addWidget(self.known)
        side.addWidget(known_box)

        chart_box = QGroupBox("Avaliação da linha (sua perspectiva)")
        chl = QVBoxLayout(chart_box)
        self.chart = EvalChart()
        chl.addWidget(self.chart)
        plan_row = QHBoxLayout()
        self.plan_btn = QPushButton("Usar como plano no Monitor")
        self.plan_btn.setToolTip(
            "O Monitor acompanha esta linha na partida real: se está sendo seguida, se o adversário "
            "saiu dela e se o plano ainda vale"
        )
        self.plan_btn.clicked.connect(self.send_plan)
        plan_row.addWidget(self.plan_btn)
        self.challenge_btn = QPushButton("Desafio do plano")
        self.challenge_btn.setToolTip(
            "O bot (melhor lance do motor) tenta sair do seu plano em cada lance do adversário"
        )
        self.challenge_btn.clicked.connect(self.challenge_plan)
        plan_row.addWidget(self.challenge_btn)
        self.rep_btn = QPushButton("Adicionar ao repertório")
        self.rep_btn.setToolTip(
            "Guarda esta linha no seu repertório (da sua cor) para treinar com repetição espaçada"
        )
        self.rep_btn.clicked.connect(self.add_to_repertoire)
        plan_row.addWidget(self.rep_btn)
        self.plan_msg = QLabel("")
        self.plan_msg.setObjectName("Muted")
        self.plan_msg.setWordWrap(True)
        plan_row.addWidget(self.plan_msg, 1)
        chl.addLayout(plan_row)
        side.addWidget(chart_box, 1)
        host = QWidget()
        host.setLayout(side)
        side_scroll = QScrollArea()  # só o painel lateral rola; o tabuleiro fica sempre visível
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(QFrame.Shape.NoFrame)
        side_scroll.setWidget(host)
        side_scroll.setMinimumWidth(380)
        root.addWidget(side_scroll, 3)

        self.game.add_listener(self._changed_threadsafe)
        self._dirty = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(60)
        self._refresh()

    # ----------------------------------------------------------- motor
    def _ensure_engine(self) -> bool:
        if self.service is not None:
            return True
        client = self.services.make_engine()
        if client is None:
            self.verdict_head.setText("Stockfish não encontrado — o Planejador precisa do motor")
            return False
        base = self.services.profile()
        profile = AnalysisProfile("planejador", max(base.time_s, 0.45), max(4, base.multipv), base.depth)
        self.client = client
        self.service = AnalysisService(client, self._bridge.result.emit, profile)
        self.service.start()
        return True

    def _pump(self) -> None:
        """Analisa a posição atual; depois, as posições da linha que ainda não têm avaliação."""
        if not self.isVisible() and self.service is None:
            return
        if not self._ensure_engine():
            return
        assert self.service is not None
        board, _, _ = self.game.snapshot()
        targets = [board]
        line = chess.Board(self.start_fen)
        targets.append(line.copy())
        for mv in board.move_stack:
            line.push(mv)
            targets.append(line.copy())
        for b in targets:
            fen = b.fen()
            a = self.cache.get(fen)
            if b.is_game_over() or (a is not None and a.complete):
                continue
            if self._submitted != fen:
                self._submitted = fen
                self.service.submit(fen, b)
            return
        self._submitted = None

    def _on_result(self, a: EngineAnalysis) -> None:
        prev = self.cache.get(a.position_id)
        if prev is not None and prev.complete and not a.complete:
            return
        self.cache[a.position_id] = a
        board, _, _ = self.game.snapshot()
        if a.position_id == board.fen() or a.complete:  # posição anterior completa -> avalia o lance
            self._refresh_engine_views(board)
            # análise da posição atual = projeção; das anteriores = tendência (parciais: ~4×/s)
            self.reading.request(self._compute_reading, urgent=a.complete and a.position_id == board.fen())
        if a.complete:
            if self._submitted == a.position_id:
                self._submitted = None
            self._refresh_chart(board)
            if a.position_id == board.fen():
                self._update_traps()  # análise principal terminou: vez das armadilhas
            self._pump()

    # ------------------------------------------------------- armadilhas
    def _make_trap_engine(self) -> StockfishClient | None:
        """Stockfish PRÓPRIO do painel de armadilhas (1 thread: muitas buscas curtas)."""
        try:
            return StockfishClient(
                self.services.settings.stockfish_path or None, EngineOptions(threads=1, hash_mb=32)
            )
        except EngineUnavailableError:
            return None

    def _update_traps(self) -> None:
        board, _, _ = self.game.snapshot()
        a = self.cache.get(board.fen())
        hide = self.guess_cb.isChecked() and board.turn == self.my_color()
        self.traps.update_position(board, self.my_color(), a is not None and a.complete, hide)

    def _candidate_clicked(self, _uci: str) -> None:
        if self.traps.selected is not None:
            self.traps.clear_selection()  # redesenha as setas pelo sinal
        else:
            self._paint_arrows()

    # --------------------------------------------------------- posição
    def _changed_threadsafe(self) -> None:
        self._dirty = True

    def _poll(self) -> None:
        if self._dirty:
            self._dirty = False
            self._refresh()

    def _user_moved(self) -> None:
        self.redo.clear()
        if not self.guess_cb.isChecked():
            return
        board, last, _ = self.game.snapshot()
        if last is None:
            return
        before = board.copy()
        before.pop()
        if before.turn != self.my_color():
            return
        a = self.cache.get(before.fen())
        cands = build_candidates(before, a) if a is not None and a.complete else ()
        res = guess_points(cands, last.uci(), before.san(last))
        self.guess_score += res.points
        extra = ""
        progress = self._progress()
        if progress is not None and res.points:
            total = progress.bump("guess_points", res.points)
            if total >= 10 and progress.unlock("guess10"):
                extra = f" · 🏆 {ACHIEVEMENTS['guess10'][0]}"
        self.guess_lbl.setText(f"<b>Adivinhe o lance</b>: {res.text} · placar {self.guess_score}{extra}")
        play_sound("good" if res.points else "bad", self.services.settings.sounds_enabled)

    def _progress(self) -> ProgressStore | None:
        if not hasattr(self, "_progress_store"):
            try:
                self._progress_store: ProgressStore | None = ProgressStore()
            except Exception:
                self._progress_store = None
        return self._progress_store

    def challenge_plan(self) -> None:
        board, _, _ = self.game.snapshot()
        moves = tuple(m.uci() for m in self._line_moves(board))
        res = plan_challenge(self.start_fen, moves, self.my_color(), self.cache)
        text = res.text()
        progress = self._progress()
        complete = res.survived and res.total and res.checked == res.total
        if complete and progress is not None and progress.unlock("plan_survived"):
            text += f" 🏆 {ACHIEVEMENTS['plan_survived'][0]}"
        self.plan_msg.setText(text)

    # ------------------------------------------------------------- humanos (Maia)
    def _ask_human(self, board: chess.Board) -> None:
        if board.is_game_over():
            self.human_lbl.setText("")
            return
        if self._maia is None:
            from argus.chess.maia import MaiaClient, MaiaUnavailableError

            try:
                self._maia = MaiaClient(1500)
            except MaiaUnavailableError:
                self._maia = False
        if self._maia is False:
            return
        fen = board.fen()
        if self._maia_busy:
            self._maia_pending = fen
            return
        self._maia_busy = True
        client = self._maia

        def work() -> None:
            try:
                probs = client.policy(chess.Board(fen))  # type: ignore[attr-defined]
            except Exception:
                log.exception("Maia falhou")
                probs = {}
            self._bridge.human.emit(fen, probs)

        threading.Thread(target=work, name="argus-maia", daemon=True).start()

    def _on_human(self, fen: str, probs: dict[str, float]) -> None:
        self._maia_busy = False
        board, _, _ = self.game.snapshot()
        if self._maia_pending is not None:
            pending, self._maia_pending = self._maia_pending, None
            if pending == board.fen() and pending != fen:
                self._ask_human(board)
                return
        if fen != board.fen() or not probs:
            return
        if self.guess_cb.isChecked() and board.turn == self.my_color():
            self.human_lbl.setText("<i>Humanos ~1500: escondido no Adivinhe o lance</i>")
            return
        top = sorted(probs.items(), key=lambda kv: -kv[1])[:5]
        parts = [f"{board.san(chess.Move.from_uci(u))} {p * 100:.0f}%" for u, p in top]
        self.human_lbl.setText("<b>Humanos ~1500 jogam aqui:</b> " + " · ".join(parts))

    def _play_uci(self, uci: str) -> None:
        mv = chess.Move.from_uci(uci)
        if self.game.push(mv, by_agent=False):
            self.redo.clear()

    def _play_known(self, _item: object) -> None:
        row = self.known.currentRow()
        moves = getattr(self, "_known_moves", [])
        if 0 <= row < len(moves):
            self._play_uci(moves[row].move_uci)

    def load_board(self, board: chess.Board) -> None:
        """Começa a planejar a partir de ``board`` (posição inicial do plano = posição atual)."""
        self.start_fen = board.fen()
        self.redo.clear()
        self.game.load(chess.Board(self.start_fen))
        self.model.selected = None
        self.model.promotion = None

    def reset_start(self) -> None:
        self.load_board(chess.Board())

    def load_from_monitor(self) -> None:
        ctrl = self.sessions.controller
        pos = ctrl.tracker.position() if ctrl is not None else None
        if pos is None:
            self.verdict_head.setText("O Monitor ainda não tem uma posição reconhecida")
            return
        self.load_board(chess.Board(pos.fen))
        mon_color = getattr(ctrl, "my_color", None)
        if mon_color is not None:
            self.my_color_cb.setCurrentIndex(0 if mon_color == chess.WHITE else 1)
            self._set_orientation(mon_color)

    def ask_fen(self) -> None:
        fen, ok = QInputDialog.getText(self, "Posição por FEN", "FEN:")
        if not ok or not fen.strip():
            return
        try:
            board = chess.Board(fen.strip())
        except ValueError as exc:
            self.verdict_head.setText(f"FEN inválido: {exc}")
            return
        self.load_board(board)

    def undo(self) -> None:
        board, _, _ = self.game.snapshot()
        if not board.move_stack:
            return
        mv = self.game.undo()
        if mv is not None:
            self.redo.append(mv)

    def redo_move(self) -> None:
        if self.redo:
            mv = self.redo.pop()
            if not self.game.push(mv, by_agent=False):
                self.redo.clear()

    def flip(self) -> None:
        self.model.orientation = (
            Orientation.BLACK_BOTTOM
            if self.model.orientation == Orientation.WHITE_BOTTOM
            else Orientation.WHITE_BOTTOM
        )
        self.board.set_model(self.model)

    def _set_orientation(self, color: chess.Color) -> None:
        self.model.orientation = (
            Orientation.WHITE_BOTTOM if color == chess.WHITE else Orientation.BLACK_BOTTOM
        )
        self.board.set_model(self.model)

    def play_best(self) -> None:
        board, _, _ = self.game.snapshot()
        a = self.cache.get(board.fen())
        if a is not None and a.best_move_uci:
            self._play_uci(a.best_move_uci)

    def complete_line(self, n: int = 4) -> None:
        board, _, _ = self.game.snapshot()
        a = self.cache.get(board.fen())
        if a is None or not a.lines:
            return
        for uci in a.lines[0].moves_uci[:n]:
            if not self.game.push(chess.Move.from_uci(uci), by_agent=False):
                break
        self.redo.clear()

    # ------------------------------------------------------------- telas
    def my_color(self) -> chess.Color:
        return chess.WHITE if self.my_color_cb.currentIndex() == 0 else chess.BLACK

    def _line_moves(self, board: chess.Board) -> list[chess.Move]:
        """Lances planejados (o tabuleiro do planejador começa sem histórico em ``start_fen``)."""
        return list(board.move_stack)

    def _refresh(self) -> None:
        board, _, _ = self.game.snapshot()
        self._update_traps()  # posição nova cancela o cálculo anterior
        self.board.update()
        start = chess.Board(self.start_fen)
        sans: list[str] = []
        b = start.copy()
        for mv in self._line_moves(board):
            num = (
                f"{b.fullmove_number}."
                if b.turn == chess.WHITE
                else (f"{b.fullmove_number}…" if not sans else "")
            )
            sans.append(f"{num}{b.san(mv)}")
            b.push(mv)
        self.line_lbl.setText("Linha planejada: " + (" ".join(sans) if sans else "— (faça os lances)"))
        book = book_if_ready()
        self.known.clear()
        self._known_moves = book.known_moves(board)[:12] if book is not None else []
        for k in self._known_moves:
            name = k.named.label() if k.named else (k.examples[0] if k.examples else "")
            self.known.addItem(f"{k.san} — {k.lines} linha(s) · {name}")
        if book is not None:
            op = book.identify(board)
            self.opening_lbl.setText(
                f"Abertura: <b>{op.label()}</b>{'' if book.in_book(board) else ' — fora da teoria'}"
                if op
                else ""
            )
        self._refresh_engine_views(board)
        self._refresh_chart(board)
        self.reading.request(self._compute_reading, urgent=True)
        self._pump()
        self._ask_human(board)

    def _compute_reading(self) -> GameReading:
        """Leitura da linha planejada: análises do cache como histórico (por ply desde o início do plano)."""
        board, _, _ = self.game.snapshot()
        history: dict[int, EngineAnalysis] = {}
        b = chess.Board(self.start_fen)
        for ply in range(len(board.move_stack) + 1):
            a = self.cache.get(b.fen())
            if a is not None and a.complete:
                history[ply] = a
            if ply < len(board.move_stack):
                b.push(board.move_stack[ply])
        return read_game(board, self.cache.get(board.fen()), history, self.my_color(), book_if_ready())

    def _review_last(self, board: chess.Board) -> MoveReview | None:
        if not self._line_moves(board):
            return None
        before = board.copy()
        mv = before.pop()
        a_before = self.cache.get(before.fen())
        a_after = self.cache.get(board.fen())
        if a_before is None:
            return None
        return review_move(before, mv, len(board.move_stack), a_before, a_after)

    def _refresh_engine_views(self, board: chess.Board) -> None:
        a = self.cache.get(board.fen())
        if board.is_game_over():
            self.cands.clear(f"Fim de partida: {board.result(claim_draw=True)}")
            self.verdict_head.setText(f"Fim de partida ({board.result(claim_draw=True)})")
            self.verdict_detail.setText("")
            self.board.set_arrows([])
            return
        mine = board.turn == self.my_color()
        hide = self.guess_cb.isChecked() and mine
        if hide:
            self.cands.clear("Adivinhe o lance: faça a sua jogada; as opções aparecem depois.")
        elif a is None:
            self.cands.clear("Calculando…")
        else:
            cands = build_candidates(board, a, openings=book_if_ready())
            title = "Suas opções nesta posição" if mine else "Respostas possíveis do adversário"
            self.cands.set_candidates(cands, style_options(cands), title)
        review = self._review_last(board)
        parts: list[str] = []
        if review is not None:
            who = "Seu lance" if review.color == self.my_color() else "Lance do adversário"
            head = f"{who} {review.san}: {review.quality.value}"
            if review.best_san and review.best_san != review.san:
                head += f" — o motor preferia {review.best_san}"
            self.verdict_head.setText(head)
        else:
            self.verdict_head.setText(
                "Faça um lance no tabuleiro" if a is None or mine else "Vez do adversário"
            )
        if a is not None and a.lines:
            line = a.lines[0]
            cp = line_cp_white(a)
            ev = (
                f"{pov(cp, self.my_color()) / 100:+.2f}"
                if cp is not None and abs(cp) < 90_000
                else a.score_text()
            )
            if mine:
                parts.append(f"Sua melhor jogada agora: <b>{line.san[0]}</b> · avaliação para você {ev}")
            else:
                parts.append(
                    f"Melhor resposta do adversário: <b>{line.san[0]}</b> · avaliação para você {ev}"
                )
            parts.append("Melhor continuação a partir daqui: " + " ".join(line.san[:8]))
            if not a.complete:
                parts.append("<i>(calculando…)</i>")
        self.verdict_detail.setText("<br>".join(parts))
        if hide:
            parts = [
                "Sua vez: qual é o melhor lance?"
                + ("" if a is not None and a.complete else " (motor calculando…)")
            ]
            self.verdict_detail.setText("<br>".join(parts))
        self.reply_btn.setEnabled(a is not None and a.best_move_uci is not None and not hide)
        self.complete_btn.setEnabled(a is not None and bool(a.lines))
        self._paint_arrows()

    def _paint_arrows(self) -> None:
        if self.traps.selected is not None:  # lance-armadilha + erro provável
            self.board.set_arrows(self.traps.arrows())
            return
        arrows = []
        chosen = self.cands.chosen or (self.cands.candidates[0].move_uci if self.cands.candidates else None)
        for c in self.cands.candidates:
            mv = c.move
            arrows.append(
                BoardArrow(
                    mv.from_square,
                    mv.to_square,
                    candidate_color(c.rank),
                    f"{c.expected * 100:.0f}%",
                    emphasis=c.move_uci == chosen,
                )
            )
        self.board.set_arrows(arrows)

    def _line_evals(self, board: chess.Board) -> list[tuple[int, int]]:
        pts: list[tuple[int, int]] = []
        b = chess.Board(self.start_fen)
        seq = [b.copy()]
        for mv in self._line_moves(board):
            b.push(mv)
            seq.append(b.copy())
        for i, pos in enumerate(seq):
            if pos.is_checkmate():
                cp_white = -100_000 if pos.turn == chess.WHITE else 100_000
            else:
                a = self.cache.get(pos.fen())
                if a is None or not a.complete:
                    continue
                c = line_cp_white(a)
                if c is None:
                    continue
                cp_white = c
            pts.append((i, pov(cp_white, self.my_color())))
        return pts

    def _refresh_chart(self, board: chess.Board) -> None:
        pts = self._line_evals(board)
        n = len(self._line_moves(board))
        caption = f"{len(pts)}/{n + 1} posições avaliadas" if n else "faça os lances para ver a curva"
        self.chart.set_data(pts, markers=[ChartMarker(0, "#8b97a5", "início")], caption=caption)

    # --------------------------------------------------------------- plano
    def current_plan(self) -> Plan | None:
        board, _, _ = self.game.snapshot()
        moves = self._line_moves(board)
        if not moves:
            return None
        start = self.cache.get(chess.Board(self.start_fen).fen())
        promised = None
        pts = self._line_evals(board)
        if pts:
            promised = pts[-1][1]  # avaliação ao fim da linha planejada
        elif start is not None and (c := line_cp_white(start)) is not None:
            promised = pov(c, self.my_color())
        sans = Plan(self.start_fen, tuple(m.uci() for m in moves), self.my_color()).san_list()
        return Plan(
            self.start_fen,
            tuple(m.uci() for m in moves),
            self.my_color(),
            label=" ".join(sans[:8]),
            promised_cp=promised,
            source="planejador",
        )

    def add_to_repertoire(self) -> None:
        board, _, _ = self.game.snapshot()
        moves = [m.uci() for m in self._line_moves(board)]
        if not moves:
            self.plan_msg.setText("Faça pelo menos um lance para adicionar ao repertório.")
            return
        self.addToRepertoire.emit(self.start_fen, moves, self.my_color())

    def send_plan(self) -> None:
        plan = self.current_plan()
        if plan is None:
            self.plan_msg.setText("Faça pelo menos um lance para montar o plano.")
            return
        self.sessions.set_plan(plan)
        self.plan_msg.setText(f"Plano enviado ao Monitor: {plan.label}")

    def shutdown(self) -> None:
        self.traps.shutdown()
        maia, self._maia = self._maia, False
        if maia not in (None, False):
            maia.close()  # type: ignore[attr-defined]
        if self.service is not None:
            self.service.stop()
            self.service = None
        if self.client is not None:
            self.client.close()
            self.client = None

    def showEvent(self, e: QShowEvent) -> None:
        super().showEvent(e)
        self._pump()

    def keyPressEvent(self, e: QKeyEvent) -> None:
        if e.key() == Qt.Key.Key_PageUp:
            self.undo()
        elif e.key() == Qt.Key.Key_PageDown:
            self.redo_move()
        else:
            super().keyPressEvent(e)
