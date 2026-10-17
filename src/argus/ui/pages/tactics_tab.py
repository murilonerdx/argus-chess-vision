"""Aba "Táticas & Finais" de Jogar & Treinar.

* ``TacticsTab``: exercícios de UM ou VÁRIOS lances (seus erros, análise, fábrica). A resposta do
  adversário sai sozinha ~400 ms depois do seu lance certo; dica destaca a peça; filtro por tema e
  origem; seleção adaptativa e rating Glicko-2 de táticas (``chess/puzzle_rating.py``) com a
  variação depois de cada exercício; controles da fábrica de exercícios.
* ``EndgamesTab``: catálogo de finais e posições aleatórias por material; você joga contra o
  Stockfish em força máxima (motor próprio numa thread) e o resultado é avaliado pelo objetivo.

Trabalho pesado (motor, fábrica) fica fora da thread da UI; os resultados voltam por sinais Qt.
"""

from __future__ import annotations

import logging
import queue
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import chess
from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from argus.analysis.training import SOURCE as ANALYSIS_SOURCE
from argus.chess.analysis import AnalysisProfile
from argus.chess.endgames import (
    CATALOG,
    SIGNATURES,
    Assessment,
    EndgameRun,
    EndgameSpec,
    GeneratedEndgame,
    format_value,
    generate_endgame,
    signature_label,
)
from argus.chess.move_tags import PIECE_NAME
from argus.chess.puzzle_factory import FACTORY_SOURCE, FactoryStats, PuzzleFactory
from argus.chess.puzzle_rating import (
    TACTICS_NAME,
    AttemptOutcome,
    choose_puzzle,
    pending_reviews,
    record_attempt,
    user_rating,
)
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.chess.strength import line_value
from argus.domain.types import Orientation
from argus.sandbox.game import SandboxBoardModel, SandboxGame
from argus.storage.progress import ACHIEVEMENTS, ProgressStore, Puzzle
from argus.ui.components.chess_board_widget import BoardArrow, ChessBoardWidget

log = logging.getLogger(__name__)

EngineFactory = Callable[[], StockfishClient | None]
ORIGINS = (
    ("", "Todas as origens"),
    ("seus erros", "Seus erros"),
    ("análise", "Análise"),
    ("fábrica", "Fábrica"),
)


def puzzle_origin(source: str) -> str:
    """Origem do exercício para o filtro: análise, fábrica ou seus erros (Monitor/laboratório)."""
    if source == ANALYSIS_SOURCE:
        return "análise"
    if source == FACTORY_SOURCE:
        return "fábrica"
    return "seus erros"


def puzzle_line(pz: Puzzle) -> list[str]:
    """Solução efetiva (lances alternados, terminando num lance de quem resolve)."""
    line = list(pz.solution) or [pz.best_uci]
    if len(line) % 2 == 0:
        line = line[:-1]
    return line


def _side(color: chess.Color) -> str:
    return "Brancas" if color == chess.WHITE else "Pretas"


# ====================================================================== motor numa thread
class _WorkerBridge(QObject):
    done = Signal(object, object)  # (callback, resultado)

    def __init__(self) -> None:
        super().__init__()
        self.done.connect(self._deliver)

    @Slot(object, object)
    def _deliver(self, callback: Callable[[object], None], result: object) -> None:
        callback(result)


class EngineWorker:
    """Um ``StockfishClient`` próprio numa thread daemon: tarefas em fila, resultado na thread da UI.

    O motor é criado na primeira tarefa e fechado em ``shutdown``; força máxima (sem Skill Level).
    """

    def __init__(self, make_engine: EngineFactory, options: EngineOptions | None = None) -> None:
        self.make_engine = make_engine
        self.options = options or EngineOptions(threads=1, hash_mb=64)
        self._q: queue.Queue[tuple[Callable[[StockfishClient], object], Callable[[object], None]] | None] = (
            queue.Queue()
        )
        self._bridge = _WorkerBridge()
        self._thread: threading.Thread | None = None
        self._client: StockfishClient | None = None

    def submit(self, job: Callable[[StockfishClient], object], on_done: Callable[[object], None]) -> bool:
        """Enfileira ``job(cliente)``; ``on_done(resultado ou exceção)`` roda na thread da UI."""
        if self._thread is None:
            client = self.make_engine()
            if client is None:
                return False
            client.configure(self.options)
            self._client = client
            self._thread = threading.Thread(
                target=self._run, args=(client,), name="argus-endgames", daemon=True
            )
            self._thread.start()
        self._q.put((job, on_done))
        return True

    def cancel_pending(self) -> None:
        """Descarta tarefas na fila e interrompe a análise em andamento."""
        try:
            while True:
                item = self._q.get_nowait()
                if item is None:  # pedido de parada: mantém
                    self._q.put(None)
                    break
        except queue.Empty:
            pass
        if self._client is not None:
            self._client.cancel()

    def _run(self, client: StockfishClient) -> None:
        try:
            while True:
                item = self._q.get()
                if item is None:
                    break
                job, callback = item
                try:
                    result = job(client)
                except Exception as exc:
                    log.exception("Tarefa do motor falhou")
                    result = exc
                self._bridge.done.emit(callback, result)
        finally:
            client.close()

    def shutdown(self, timeout: float = 3.0) -> None:
        t = self._thread
        if t is None:
            return
        self.cancel_pending()
        self._q.put(None)
        t.join(timeout)
        self._thread = None
        self._client = None


@dataclass(frozen=True)
class EngineTurn:
    value_user: int | None  # avaliação da posição (antes do lance do motor), do ponto de vista do usuário
    move_uci: str | None  # lance do motor (melhor da análise)


def engine_turn(client: StockfishClient, board: chess.Board, user: chess.Color, time_s: float) -> EngineTurn:
    """Uma análise em força máxima dá a avaliação para o usuário e o lance do motor."""
    a = client.analyse(board, "final", AnalysisProfile("final", time_s, 1))
    value = line_value(a.lines[0], user) if a.lines else None
    return EngineTurn(value, a.best_move_uci)


# ====================================================================== exercícios
class _FactoryBridge(QObject):
    update = Signal(object)
    finished = Signal(object, str)


class TacticsTab(QWidget):
    REPLY_MS = 400  # resposta automática do adversário
    RETRY_MS = 700  # lance errado volta sozinho

    def __init__(
        self,
        progress: ProgressStore | None,
        make_engine: EngineFactory,
        parent: QWidget | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(parent)
        self.progress = progress
        self.make_engine = make_engine
        self.clock = clock  # tempo injetável (testes de revisão)
        lay = QHBoxLayout(self)
        self.pz_game = SandboxGame()
        self.pz_model = SandboxBoardModel(self.pz_game)
        self.pz_board = ChessBoardWidget()
        self.pz_board.coordinates = True
        self.pz_board.set_model(self.pz_model)
        self.pz_board.moveMade.connect(self._pz_moved)
        lay.addWidget(self.pz_board, 3)
        side = QVBoxLayout()
        self.pz_rating = QLabel("")
        self.pz_rating.setStyleSheet("font-size: 13pt; font-weight: 700;")
        side.addWidget(self.pz_rating)
        filters = QHBoxLayout()
        self.pz_theme = QComboBox()
        self.pz_theme.addItem("Todos os temas", "")
        self.pz_theme.currentIndexChanged.connect(self._filter_changed)
        filters.addWidget(self.pz_theme, 1)
        self.pz_origin = QComboBox()
        for key, label in ORIGINS:
            self.pz_origin.addItem(label, key)
        self.pz_origin.currentIndexChanged.connect(self._filter_changed)
        filters.addWidget(self.pz_origin, 1)
        side.addLayout(filters)
        self.pz_head = QLabel("")
        self.pz_head.setStyleSheet("font-size: 14pt; font-weight: 700;")
        self.pz_head.setWordWrap(True)
        side.addWidget(self.pz_head)
        self.pz_detail = QLabel("")
        self.pz_detail.setWordWrap(True)
        side.addWidget(self.pz_detail)
        row = QHBoxLayout()
        self.pz_buttons: dict[str, QPushButton] = {}
        for text, slot in (
            ("Próximo", self.next_puzzle),
            ("Dica", self.hint),
            ("Mostrar solução", self.show_solution),
            ("Tentar de novo", self.retry_puzzle),
        ):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
            self.pz_buttons[text] = b
        side.addLayout(row)
        self.pz_stats = QLabel("")
        self.pz_stats.setObjectName("Muted")
        self.pz_stats.setWordWrap(True)
        side.addWidget(self.pz_stats)
        how = QLabel(
            "Exercícios dos seus erros (Monitor com 'Eu jogo de' e Laboratório), da página Análise e da "
            "fábrica. Nos de vários lances o adversário responde sozinho. Seu rating de táticas (Glicko-2) "
            "só muda na 1ª tentativa de cada exercício; com dica vale meio ponto. Os errados voltam após "
            "1, 3 e 7 dias."
        )
        how.setObjectName("Muted")
        how.setWordWrap(True)
        side.addWidget(how)
        side.addWidget(self._build_factory())
        side.addStretch(1)
        lay.addLayout(side, 2)

        self._pz: Puzzle | None = None
        self._pz_queue: list[Puzzle] = []  # fila explícita (tem prioridade sobre a seleção adaptativa)
        self._line: list[str] = []
        self._step = 0  # índice, em ``_line``, do próximo lance a jogar
        self._me: chess.Color = chess.WHITE
        self._hint = False
        self._failed = False
        self._finished = False
        self._free = False  # repetição livre (tudo resolvido no filtro)
        self.last_outcome: AttemptOutcome | None = None
        self._reply_timer = QTimer(self)
        self._reply_timer.setSingleShot(True)
        self._reply_timer.setInterval(self.REPLY_MS)
        self._reply_timer.timeout.connect(self._play_reply)
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.setInterval(self.RETRY_MS)
        self._retry_timer.timeout.connect(self._undo_wrong)

    # ------------------------------------------------------------ fábrica
    def _build_factory(self) -> QWidget:
        box = QGroupBox("Fábrica de exercícios")
        bl = QVBoxLayout(box)
        note = QLabel(
            "Bots do laboratório (força 35–60) jogam entre si e as táticas das partidas viram exercícios; "
            "também varre as suas partidas salvas no Histórico. Usa um Stockfish próprio (1 thread)."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        bl.addWidget(note)
        row = QHBoxLayout()
        self.fac_start = QPushButton("Iniciar fábrica")
        self.fac_start.clicked.connect(lambda: self.start_factory())  # sem o ``checked`` do sinal
        row.addWidget(self.fac_start)
        self.fac_harvest = QPushButton("Colher partidas salvas")
        self.fac_harvest.clicked.connect(lambda: self.harvest_saved())
        row.addWidget(self.fac_harvest)
        self.fac_stop = QPushButton("Parar")
        self.fac_stop.setEnabled(False)
        self.fac_stop.clicked.connect(self.stop_factory)
        row.addWidget(self.fac_stop)
        bl.addLayout(row)
        self.fac_label = QLabel("Parada.")
        self.fac_label.setWordWrap(True)
        bl.addWidget(self.fac_label)
        self._fac_bridge = _FactoryBridge()
        self._fac_bridge.update.connect(self._factory_update)
        self._fac_bridge.finished.connect(self._factory_finished)
        self.factory: PuzzleFactory | None = None
        if self.progress is not None:
            self.factory = PuzzleFactory(
                self.progress,
                self.make_engine,
                on_update=self._fac_bridge.update.emit,
                on_finished=self._fac_bridge.finished.emit,
            )
        return box

    def start_factory(self, games: int | None = None, saved: bool = False) -> bool:
        if self.factory is None:
            self.fac_label.setText("Progresso indisponível: a fábrica precisa do banco local.")
            return False
        sessions = None
        if saved:
            from argus.storage.sqlite import SessionStore

            sessions = SessionStore(self.factory.store.path)
        err = self.factory.start(games=games, sessions=sessions)
        if err is not None:
            self.fac_label.setText(err)
            return False
        self.fac_start.setEnabled(False)
        self.fac_harvest.setEnabled(False)
        self.fac_stop.setEnabled(True)
        self.fac_label.setText("Colhendo das partidas salvas…" if saved else "Jogando a 1ª partida…")
        return True

    def harvest_saved(self) -> bool:
        return self.start_factory(games=0, saved=True)

    def stop_factory(self) -> None:
        if self.factory is not None and self.factory.running:
            self.factory.stop()
            self.fac_label.setText("Parando…")

    @staticmethod
    def _factory_text(st: FactoryStats) -> str:
        txt = f"{st.saved} exercício(s) novo(s) · {st.games} partida(s) bot × bot"
        if st.sessions:
            txt += f" · {st.sessions} partida(s) salva(s)"
        if st.positions and st.seconds:
            txt += f" · {st.positions / st.seconds:.1f} posições/s"
        if st.last:
            txt += f"<br>Último: {st.last}"
        return txt

    def _factory_update(self, st: FactoryStats) -> None:
        self.fac_label.setText("Rodando: " + self._factory_text(st))
        self._refresh_stats()

    def _factory_finished(self, st: FactoryStats, msg: str) -> None:
        self.fac_start.setEnabled(True)
        self.fac_harvest.setEnabled(True)
        self.fac_stop.setEnabled(False)
        self.fac_label.setText((msg + " · " if msg else "Parada: ") + self._factory_text(st))
        self.refresh()

    # ------------------------------------------------------------ seleção
    def _filter_changed(self, _i: int = 0) -> None:
        self._pz_queue.clear()
        self.next_puzzle()

    def candidates(self) -> list[Puzzle]:
        """Exercícios do filtro atual (tema e origem)."""
        if self.progress is None:
            return []
        theme = self.pz_theme.currentData() or None
        origin = self.pz_origin.currentData() or ""
        pzs = self.progress.puzzles(theme=theme)
        if origin:
            pzs = [p for p in pzs if puzzle_origin(p.source) == origin]
        return pzs

    def next_puzzle(self) -> None:
        if self.progress is None:
            return
        if self._pz_queue:
            self._free = False
            self.load_puzzle(self._pz_queue.pop(0))
            return
        cands = self.candidates()
        now = self.clock()
        exclude = {self._pz.id} if self._pz is not None else set()
        pz = choose_puzzle(
            cands,
            user_rating(self.progress, now).rating,
            pending_reviews(self.progress),
            now,
            exclude=exclude,
        )
        self._free = False
        if pz is None and cands:
            # tudo resolvido neste filtro: repete o menos tentado (repetição não mexe no rating)
            pool = [p for p in cands if p.id not in exclude] or cands
            pz = min(pool, key=lambda p: (p.attempts, p.id))
            self._free = True
        if pz is None:
            self._pz = None
            self._finished = True
            self.pz_model.controls = set()
            self.pz_head.setText(
                "Nenhum exercício ainda" if not self.progress.puzzles() else "Nada neste filtro"
            )
            self.pz_detail.setText(
                "Jogue partidas com sua cor definida (cada erro seu vira exercício), analise partidas na "
                "página Análise ou ligue a fábrica de exercícios abaixo."
            )
            return
        self.load_puzzle(pz)

    # ------------------------------------------------------------ exercício
    def load_puzzle(self, pz: Puzzle) -> None:
        self._pz = pz
        self._line = puzzle_line(pz)
        self._me = chess.Board(pz.fen).turn
        self._hint = False
        self._failed = False
        self.last_outcome = None
        self._reset_board()
        n = (len(self._line) + 1) // 2
        mate = next((t for t in pz.theme.split(",") if t.startswith("mate em")), "")
        if mate:
            goal = mate
        elif n > 1:
            goal = f"ache a sequência ({n} lances seus)"
        else:
            goal = "ache o melhor lance"
        self.pz_head.setText(f"Jogam as {_side(self._me)}: {goal}")
        self.pz_detail.setText(self._puzzle_text(pz))

    def _puzzle_text(self, pz: Puzzle) -> str:
        origin = puzzle_origin(pz.source)
        if origin == "seus erros":
            txt = f"Na partida você jogou <b>{pz.played_san}</b> aqui e perdeu {pz.loss_cp / 100:.1f} peão."
        elif origin == "análise":
            txt = f"Na partida analisada jogou-se <b>{pz.played_san}</b> (perda de {pz.loss_cp / 100:.1f} peão)."
        else:
            txt = "Achado pela fábrica" + (
                f"; na partida jogou-se <b>{pz.played_san}</b>." if pz.played_san else "."
            )
        if pz.theme:
            txt += f" Tema: {pz.theme.replace(',', ', ')}."
        txt += f" Dificuldade: {pz.rating:.0f}. Origem: {pz.source}. Tentativas: {pz.attempts}."
        if self._free:
            txt += " <i>Repetição livre: tudo neste filtro já foi resolvido (não altera o rating).</i>"
        return txt

    def _reset_board(self) -> None:
        self._reply_timer.stop()
        self._retry_timer.stop()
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
        self._step = 0
        self._finished = False

    def _pz_moved(self) -> None:
        pz = self._pz
        board, last, _ = self.pz_game.snapshot()
        if pz is None or last is None or self._finished or self._step >= len(self._line):
            return
        before = board.copy()
        before.pop()
        if before.turn != self._me:
            return
        uci = last.uci()
        expected = self._line[self._step]
        alt = self._step == 0 and uci in pz.accepted and uci != expected
        ok = uci == expected or board.is_checkmate() or alt
        san = before.san(last)
        if not ok:
            self._wrong(san)
            return
        if board.is_checkmate() or alt or self._step + 1 >= len(self._line):
            self._solved(san, uci)
            return
        self._step += 1  # agora é a resposta do adversário
        self.pz_model.controls = set()
        self.pz_model.selected = None
        self.pz_head.setText(f"{san} ✔ — boa! O adversário responde…")
        self._reply_timer.start()

    def _play_reply(self) -> None:
        if self._pz is None or self._finished or self._step >= len(self._line):
            return
        board, _, _ = self.pz_game.snapshot()
        mv = chess.Move.from_uci(self._line[self._step])
        if mv not in board.legal_moves:  # dado corrompido: encerra como resolvido
            self._solved("", "")
            return
        san = board.san(mv)
        self.pz_game.push(mv, by_agent=False)
        self._step += 1
        self.pz_model.controls = {self._me}
        left = (len(self._line) - self._step + 1) // 2
        self.pz_head.setText(f"Resposta: {san}. Sua vez — falta(m) {left} lance(s).")
        self.pz_board.update()

    def _wrong(self, san: str) -> None:
        if not self._failed:
            self._failed = True
            self._record(False)
            if self.progress is not None:
                self.progress.bump("puzzle_streak", reset=True)
                self._refresh_stats()
        self.pz_model.controls = set()
        self.pz_model.selected = None
        self.pz_head.setText(f"{san} não resolve — tente de novo")
        self._retry_timer.start()

    def _undo_wrong(self) -> None:
        """Desfaz só o lance errado: você tenta de novo do mesmo ponto da solução."""
        if self._pz is None or self._finished:
            return
        board, _, _ = self.pz_game.snapshot()
        if board.move_stack and board.turn != self._me:
            self.pz_game.undo()
        self.pz_model.controls = {self._me}
        self.pz_board.update()

    def _solved(self, san: str, uci: str) -> None:
        pz = self._pz
        assert pz is not None
        self._finished = True
        self.pz_model.controls = set()
        self.pz_model.selected = None
        outcome = self._record(True)
        streak = (
            self.progress.bump("puzzle_streak") if self.progress is not None and not self._failed else 0.0
        )
        self._refresh_stats()
        multi = len(self._line) > 1
        self.pz_head.setText(f"Correto! {san} ✔" + (" — sequência completa" if multi else ""))
        board = chess.Board(pz.fen)
        if multi:
            msg = f"Solução: {self._line_san()}."
        elif uci and uci != pz.best_uci and chess.Move.from_uci(pz.best_uci) in board.legal_moves:
            msg = f"O melhor do motor era {board.san(chess.Move.from_uci(pz.best_uci))}."
        else:
            msg = "Era exatamente o melhor lance."
        if self._hint:
            msg += " (com dica: vale meio ponto)"
        if streak >= 5 and self.progress is not None and self.progress.unlock("puzzle5"):
            msg += f" 🏆 {ACHIEVEMENTS['puzzle5'][0]}"
        if streak:
            msg += f" Sequência: {streak:.0f}."
        msg += self._outcome_text(outcome)
        self.pz_detail.setText(msg)

    def _record(self, solved: bool) -> AttemptOutcome | None:
        if self.progress is None or self._pz is None:
            return None
        try:
            out = record_attempt(self.progress, self._pz.id, solved, self._hint, self.clock())
        except Exception:
            log.exception("Falha ao registrar a tentativa")
            return None
        if self.last_outcome is None or out.rated:
            self.last_outcome = out
        self._refresh_rating()
        self._refresh_stats()
        return out

    def _outcome_text(self, out: AttemptOutcome | None) -> str:
        out = out if out is not None and out.rated else self.last_outcome
        if out is None:
            return ""
        if out.rated and out.rating is not None:
            r = out.rating
            txt = (
                f" Seu rating de táticas: {r.user_after.rating:.0f} ({r.delta:+.0f}); "
                f"exercício: {r.puzzle_after.rating:.0f}."
            )
        else:
            txt = " Repetição: o rating não muda."
        if out.review is not None:
            days = max(0.0, (out.review.due - self.clock()) / 86_400)
            txt += f" Volta para revisão em {days:.0f} dia(s)."
        return txt

    def _line_san(self) -> str:
        pz = self._pz
        if pz is None:
            return ""
        board = chess.Board(pz.fen)
        moves = [chess.Move.from_uci(u) for u in self._line]
        if len(moves) == 1:
            return board.san(moves[0])
        return board.variation_san(moves)

    def hint(self) -> None:
        """Destaca a peça que deve jogar (o exercício passa a valer meio ponto)."""
        pz = self._pz
        if pz is None or self._finished or self._step >= len(self._line) or not self.pz_model.controls:
            return
        board, _, _ = self.pz_game.snapshot()
        mv = chess.Move.from_uci(self._line[self._step])
        piece = board.piece_at(mv.from_square)
        if piece is None:
            return
        self._hint = True
        self.pz_model.selected = mv.from_square
        self.pz_board.update()
        self.pz_detail.setText(
            f"Dica: jogue com {'a' if piece.piece_type in (chess.ROOK, chess.QUEEN, chess.KING) else 'o'} "
            f"{PIECE_NAME[piece.piece_type]} de {chess.square_name(mv.from_square)} (destacada)."
        )

    def retry_puzzle(self) -> None:
        if self._pz is not None:
            self._reset_board()
            self.pz_head.setText(f"Jogam as {_side(self._me)}: de novo do começo")

    def show_solution(self) -> None:
        pz = self._pz
        if pz is None:
            return
        if not self._finished and not self._failed:
            self._failed = True
            self._record(False)  # ver a solução conta como erro
        self._reset_board()
        self._finished = True
        self.pz_model.controls = set()
        board = chess.Board(pz.fen)
        arrows = []
        for i, uci in enumerate(self._line):
            mv = chess.Move.from_uci(uci)
            color = "#3fb950" if i % 2 == 0 else "#f0564f"
            arrows.append(
                BoardArrow(mv.from_square, mv.to_square, color, str(i // 2 + 1) if i % 2 == 0 else "", i == 0)
            )
        self.pz_board.set_arrows(arrows)
        alts = [
            board.san(chess.Move.from_uci(u))
            for u in pz.accepted
            if chess.Move.from_uci(u) in board.legal_moves
        ]
        txt = f"Solução: <b>{self._line_san()}</b>."
        if len(alts) > 1:
            txt += f" Também valiam: {', '.join(alts)}."
        self.pz_detail.setText(txt + self._outcome_text(None))

    # ------------------------------------------------------------ painel
    def _refresh_rating(self) -> None:
        if self.progress is None:
            self.pz_rating.setText("")
            return
        g = user_rating(self.progress, self.clock())
        txt = f"{TACTICS_NAME}: {g.rating:.0f} ± {g.rd:.0f}"
        out = self.last_outcome
        if out is not None and out.rated:
            color = "#3fb950" if out.delta >= 0 else "#f0564f"
            txt += f"  <span style='color:{color}'>({out.delta:+.0f})</span>"
        self.pz_rating.setText(txt)

    def _refresh_stats(self) -> None:
        if self.progress is None:
            return
        all_pz = self.progress.puzzles()
        solved = sum(p.solved for p in all_pz)
        now = self.clock()
        due = sum(1 for r in pending_reviews(self.progress).values() if r.due <= now)
        by_origin: dict[str, int] = {}
        for p in all_pz:
            o = puzzle_origin(p.source)
            by_origin[o] = by_origin.get(o, 0) + 1
        origins = ", ".join(f"{n} {o}" for o, n in sorted(by_origin.items()))
        self.pz_stats.setText(
            f"{solved}/{len(all_pz)} resolvidos ({origins or 'nenhum'}) · {due} revisão(ões) vencida(s) · "
            f"sequência atual {self.progress.counter('puzzle_streak'):.0f}"
        )

    def _refresh_themes(self) -> None:
        if self.progress is None:
            return
        themes = sorted({t for p in self.progress.puzzles() for t in p.theme.split(",") if t})
        current = self.pz_theme.currentData()
        self.pz_theme.blockSignals(True)
        self.pz_theme.clear()
        self.pz_theme.addItem("Todos os temas", "")
        for t in themes:
            self.pz_theme.addItem(t, t)
        idx = self.pz_theme.findData(current)
        self.pz_theme.setCurrentIndex(max(0, idx))
        self.pz_theme.blockSignals(False)

    def refresh(self) -> None:
        if self.progress is None:
            return
        self._refresh_themes()
        self._refresh_rating()
        self._refresh_stats()
        if self._pz is None:
            self.next_puzzle()

    def shutdown(self) -> None:
        self._reply_timer.stop()
        self._retry_timer.stop()
        if self.factory is not None:
            self.factory.stop()
            self.factory.join(3.0)


# ====================================================================== finais
class EndgamesTab(QWidget):
    ENGINE_TIME_S = 0.4  # tempo do motor por lance (força máxima, sem Skill Level)

    def __init__(self, make_engine: EngineFactory, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.engine_time_s = self.ENGINE_TIME_S
        self.worker = EngineWorker(make_engine)
        self.rng = random.Random()
        lay = QHBoxLayout(self)
        self.eg_game = SandboxGame()
        self.eg_model = SandboxBoardModel(self.eg_game)
        self.eg_model.controls = set()
        self.eg_board = ChessBoardWidget()
        self.eg_board.coordinates = True
        self.eg_board.set_model(self.eg_model)
        self.eg_board.moveMade.connect(self._eg_moved)
        lay.addWidget(self.eg_board, 3)
        side = QVBoxLayout()
        side.addWidget(QLabel("<b>Catálogo</b>"))
        self.eg_list = QListWidget()
        for spec in CATALOG:
            item = QListWidgetItem(spec.title + (" (difícil)" if spec.optional else ""))
            item.setData(Qt.ItemDataRole.UserRole, spec.key)
            item.setToolTip(spec.goal.text() + " " + spec.note)
            self.eg_list.addItem(item)
        self.eg_list.setCurrentRow(0)
        self.eg_list.itemDoubleClicked.connect(lambda _i: self.start_selected())
        side.addWidget(self.eg_list, 1)
        self.eg_start = QPushButton("Começar o final escolhido")
        self.eg_start.clicked.connect(self.start_selected)
        side.addWidget(self.eg_start)
        box = QGroupBox("Aleatório por material")
        grid = QGridLayout(box)
        self.eg_sig = QComboBox()
        for sig in SIGNATURES:
            self.eg_sig.addItem(signature_label(sig), sig)
        grid.addWidget(QLabel("Material"), 0, 0)
        grid.addWidget(self.eg_sig, 0, 1)
        self.eg_want = QComboBox()
        for label, key in (("Posição ganha (você vence)", "vitória"), ("Posição de empate (você defende)", "empate"),
                           ("Qualquer uma", "")):  # fmt: skip
            self.eg_want.addItem(label, key)
        grid.addWidget(QLabel("Tipo"), 1, 0)
        grid.addWidget(self.eg_want, 1, 1)
        self.eg_flip = QCheckBox("Lado forte com as Pretas")
        grid.addWidget(self.eg_flip, 2, 0, 1, 2)
        self.eg_random = QPushButton("Gerar e começar")
        self.eg_random.clicked.connect(self.start_random)
        grid.addWidget(self.eg_random, 3, 0, 1, 2)
        side.addWidget(box)
        self.eg_title = QLabel("Escolha um final.")
        self.eg_title.setStyleSheet("font-size: 14pt; font-weight: 700;")
        self.eg_title.setWordWrap(True)
        side.addWidget(self.eg_title)
        self.eg_goal = QLabel("")
        self.eg_goal.setWordWrap(True)
        side.addWidget(self.eg_goal)
        self.eg_status = QLabel("Você joga contra o Stockfish em força máxima.")
        self.eg_status.setWordWrap(True)
        side.addWidget(self.eg_status)
        self.eg_bar = QProgressBar()
        self.eg_bar.setRange(0, 100)
        side.addWidget(self.eg_bar)
        self.eg_restart = QPushButton("Recomeçar")
        self.eg_restart.clicked.connect(self.restart)
        side.addWidget(self.eg_restart)
        lay.addLayout(side, 2)
        self.spec: EndgameSpec | None = None
        self.run: EndgameRun | None = None
        self._token = 0

    # ------------------------------------------------------------ início
    def start_selected(self) -> None:
        item = self.eg_list.currentItem()
        key = item.data(Qt.ItemDataRole.UserRole) if item is not None else CATALOG[0].key
        self.start(next(s for s in CATALOG if s.key == key))

    def start_random(self) -> None:
        sig = self.eg_sig.currentData()
        want = self.eg_want.currentData() or None
        flip = self.eg_flip.isChecked()
        self._token += 1
        token = self._token
        self.worker.cancel_pending()
        self.run = None
        self.eg_model.controls = set()
        self.eg_title.setText(f"Sorteando {signature_label(sig)}…")
        self.eg_goal.setText("")
        self.eg_status.setText("O motor classifica as posições sorteadas (vitória/empate).")
        rng = random.Random(self.rng.randrange(1 << 30))
        ok = self.worker.submit(
            lambda c: generate_endgame(sig, c, want, rng, tries=40, time_s=0.12, flip=flip),
            lambda res: self._random_ready(token, sig, want, res),
        )
        if not ok:
            self.eg_status.setText("Stockfish não encontrado.")

    def _random_ready(self, token: int, sig: str, want: str | None, res: object) -> None:
        if token != self._token:
            return
        if isinstance(res, BaseException):
            self.eg_status.setText(f"Erro no motor: {res}")
            return
        if not isinstance(res, GeneratedEndgame):
            kind = {"vitória": "ganha", "empate": "de empate"}.get(want or "", "classificável")
            self.eg_title.setText("Nenhuma posição achada")
            self.eg_status.setText(f"Não achei posição {kind} com {signature_label(sig)} em 40 sorteios.")
            return
        self.start(res.as_spec())

    def start(self, spec: EndgameSpec) -> None:
        self._token += 1
        self.worker.cancel_pending()
        self.spec = spec
        self.run = EndgameRun(spec)
        board = spec.board
        self.eg_game.new_game(spec.user, start=board)
        self.eg_model.orientation = (
            Orientation.WHITE_BOTTOM if spec.user == chess.WHITE else Orientation.BLACK_BOTTOM
        )
        self.eg_model.selected = None
        self.eg_board.set_model(self.eg_model)
        self.eg_title.setText(f"{spec.title} — você joga de {_side(spec.user)}")
        self.eg_goal.setText(spec.goal.text() + (f" <i>{spec.note}</i>" if spec.note else ""))
        self.eg_bar.setValue(0)
        if board.turn == spec.user:
            self.eg_model.controls = {spec.user}
            self.eg_status.setText("Sua vez.")
        else:
            self.eg_model.controls = set()
            self._engine_move(assess_value=False)

    def restart(self) -> None:
        if self.spec is not None:
            self.start(self.spec)

    # ------------------------------------------------------------ partida
    def _eg_moved(self) -> None:
        run = self.run
        board, last, _ = self.eg_game.snapshot()
        if run is None or last is None or run.result is not None or board.turn == run.spec.user:
            return
        run.user_moved(last)
        self.eg_model.controls = set()
        a = run.assess(board)
        if a.status != "andamento":
            self._show(a)
            return
        self._engine_move(assess_value=True)

    def _engine_move(self, assess_value: bool) -> None:
        spec = self.spec
        if spec is None:
            return
        board, _, _ = self.eg_game.snapshot()
        token = self._token
        self.eg_status.setText("Motor pensando…")
        ok = self.worker.submit(
            lambda c: engine_turn(c, board, spec.user, self.engine_time_s),
            lambda res: self._engine_done(token, res, assess_value),
        )
        if not ok:
            self.eg_status.setText("Stockfish não encontrado: os finais precisam do motor.")

    def _engine_done(self, token: int, res: object, assess_value: bool) -> None:
        run = self.run
        if token != self._token or run is None:
            return
        user = run.spec.user
        if isinstance(res, BaseException) or not isinstance(res, EngineTurn):
            self.eg_status.setText(f"Erro no motor: {res}")
            self.eg_model.controls = {user}
            return
        board, _, _ = self.eg_game.snapshot()
        if assess_value:
            a = run.assess(board, res.value_user)
            if a.status != "andamento":
                self._show(a, res.value_user)
                return
        mv = chess.Move.from_uci(res.move_uci) if res.move_uci else None
        if mv is None or mv not in board.legal_moves:
            self.eg_status.setText("O motor não devolveu lance.")
            self.eg_model.controls = {user}
            return
        self.eg_game.push(mv, by_agent=False)
        after, _, _ = self.eg_game.snapshot()
        a = run.assess(after)
        self._show(a, res.value_user, board.san(mv))
        if a.status == "andamento":
            self.eg_model.controls = {user}
        self.eg_board.update()

    def _show(self, a: Assessment, value: int | None = None, engine_san: str = "") -> None:
        self.eg_bar.setValue(round(a.progress * 100))
        prefix = f"Motor: {engine_san}. " if engine_san else ""
        if a.status == "sucesso":
            self.eg_status.setText(f"✔ {a.message}")
        elif a.status == "falha":
            self.eg_status.setText(f"✘ {a.message} Use Recomeçar para tentar de novo.")
        else:
            self.eg_status.setText(prefix + a.message)
        if a.status != "andamento":
            self.eg_model.controls = set()
        if value is not None and a.status == "andamento" and "Avaliação" not in a.message:
            self.eg_status.setText(self.eg_status.text() + f" Avaliação (você): {format_value(value)}.")

    def shutdown(self) -> None:
        self._token += 1
        self.worker.shutdown()


class TacticsAndEndgames(QWidget):
    """Conteúdo da aba "Táticas & Finais": sub-abas Exercícios e Finais."""

    def __init__(
        self, progress: ProgressStore | None, make_engine: EngineFactory, parent: QWidget | None = None
    ):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        self.exercises = TacticsTab(progress, make_engine)
        self.endgames = EndgamesTab(make_engine)
        self.tabs.addTab(self.exercises, "Exercícios")
        self.tabs.addTab(self.endgames, "Finais")
        lay.addWidget(self.tabs)

    def refresh(self) -> None:
        self.exercises.refresh()

    def shutdown(self) -> None:
        self.exercises.shutdown()
        self.endgames.shutdown()
