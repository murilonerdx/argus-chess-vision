"""Repertório: as suas aberturas com repetição espaçada (SM-2) e adversário "humano".

* Repertórios de Brancas e de Pretas (vários por cor) com a árvore das linhas em SAN; no
  tabuleiro, a seta verde é o seu lance preparado e as azuis, as respostas já preparadas.
* **Treinar**: o ARGUS joga as respostas do adversário sorteadas pelo modelo humano (Maia, se
  instalada, + livro) entre as que você preparou; na sua vez, jogue o lance preparado
  (de primeira = 5, com dica = 3, erro = 1). Fora do preparo, oferece a sugestão do motor.
* **Importar PGN** (com variações), **Gerar a partir de abertura** (livro + motor + modelo
  humano), **Buracos** (respostas humanas comuns sem preparo) e **Remover**.

Motor e rede humana rodam em threads de fundo (sinais Qt voltam à interface). Tabuleiro só deste
app: nada é clicado ou mostrado em outras janelas.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Sequence

import chess
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QComboBox,
    QCompleter,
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
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from argus.chess.human_model import BookModel, HumanModel, default_model
from argus.chess.maia import available_ratings
from argus.chess.openings import book_if_ready, default_book
from argus.chess.repertoire import (
    AddResult,
    GenerationResult,
    Hole,
    HoleReport,
    ImportResult,
    Repertoire,
    Suggestion,
    format_line,
    opening_choices,
    suggest_move,
)
from argus.chess.repertoire_trainer import (
    Attempt,
    EndReason,
    RepertoireTrainer,
    SessionMode,
    TrainingSession,
    close_model,
)
from argus.chess.srs import Card
from argus.domain.types import Orientation
from argus.sandbox.game import SandboxBoardModel, SandboxGame
from argus.storage.repertoire_store import RepertoireStore
from argus.ui.components.chess_board_widget import BoardArrow, ChessBoardWidget
from argus.ui.session_manager import SessionManager
from argus.ui.sounds import play as play_sound

log = logging.getLogger(__name__)

PREPARED = "#3fb950"  # seu lance preparado
REPLY = "#58a6ff"  # respostas do adversário já preparadas
NEW_PER_DAY = 20  # cartões novos por dia (o mesmo padrão do Anki); settings.extra["repertoire.new_per_day"]
_ROLE = Qt.ItemDataRole.UserRole


class _Bridge(QObject):
    done = Signal(str, object, object)  # (tarefa, resultado ou exceção, id do repertório): fundo -> interface
    progress = Signal(str)


class GenerateDialog(QDialog):
    """Abertura do livro (nome ou ECO, com autocompletar), profundidade e probabilidade mínima."""

    def __init__(self, parent: QWidget | None, choices: list[str]) -> None:
        super().__init__(parent)
        self.setWindowTitle("Gerar repertório a partir de abertura")
        form = QFormLayout(self)
        self.opening = QLineEdit()
        self.opening.setPlaceholderText("ex.: Sicilian Defense: Najdorf Variation, B90, Italian Game")
        if choices:
            comp = QCompleter(choices, self)
            comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            comp.setFilterMode(Qt.MatchFlag.MatchContains)
            self.opening.setCompleter(comp)
        form.addRow("Abertura (livro)", self.opening)
        self.depth_spin = QSpinBox()  # ("depth" já é método de QPaintDevice)
        self.depth_spin.setRange(1, 12)
        self.depth_spin.setValue(6)
        form.addRow("Lances seus a preparar", self.depth_spin)
        self.min_prob = QDoubleSpinBox()
        self.min_prob.setRange(0.05, 0.5)
        self.min_prob.setSingleStep(0.01)
        self.min_prob.setValue(0.12)
        form.addRow("Resposta humana mínima", self.min_prob)
        note = QLabel(
            "A partir da posição da abertura, o modelo humano escolhe as respostas prováveis do "
            "adversário e o Stockfish (tempo curto) o seu lance. Roda em segundo plano."
        )
        note.setWordWrap(True)
        note.setObjectName("Muted")
        form.addRow(note)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


OBSERVED_PREFIX = "obs:"  # adversário = jogadores observados (aprendizado por observação)


def observed_opponent_options(store: object = None) -> list[tuple[str, str]]:
    """Adversários observados para o combo: os que jogaram contra você (juntos) e cada jogador
    observado pelo nome (menos você)."""
    try:
        from argus.chess.observation import YOU
        from argus.storage.observation_store import ObservationStore

        obs = store if isinstance(store, ObservationStore) else ObservationStore()
        names = [p.player for p in obs.players() if p.player != YOU and p.positions]
        rivals = obs.opponents_of(YOU)
    except Exception:
        log.exception("Falha ao listar jogadores observados")
        return []
    out = [("Adversários reais (só o observado)", OBSERVED_PREFIX + "*")] if rivals else []
    out += [(f"{n} (só o observado)", OBSERVED_PREFIX + n) for n in names]
    return out


def observed_model(who: str, store: object = None) -> HumanModel:
    """``who="*"``: as respostas de quem jogou CONTRA você (Monitor) — não de qualquer jogador
    observado (um PGN de mestre importado na página Aprendizado não é seu adversário)."""
    from argus.chess.observation import YOU, ObservedModel
    from argus.storage.observation_store import ObservationStore

    store = store if isinstance(store, ObservationStore) else ObservationStore()
    if who == "*":
        return ObservedModel(store.replies_against(YOU), "adversários reais")
    return ObservedModel(store.replies_of(who), who)


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


class RepertoirePage(QWidget):
    def __init__(
        self,
        sessions: SessionManager,
        parent: QWidget | None = None,
        store: RepertoireStore | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(parent)
        self.sessions = sessions
        self.services = sessions.services
        self.clock = clock
        try:
            self.store: RepertoireStore | None = store or RepertoireStore(clock=clock)
        except Exception:
            log.exception("Repertório indisponível (SQLite)")
            self.store = None
        self.rep: Repertoire | None = None
        self.trainer: RepertoireTrainer | None = None
        self.session: TrainingSession | None = None
        self._token = 0  # muda a cada sessão (descarta lances do adversário agendados para a anterior)
        self._human: HumanModel | None = None
        self._human_key: object = None
        self._human_override: HumanModel | None = None
        self._retired: list[HumanModel] = []  # trocados durante uma tarefa de fundo: fechados no fim dela
        self._train_req = 0  # muda a cada pedido de linha e em "Parar treino" (descarta sorteios velhos)
        self._line_done = False  # a última linha terminou: o botão vira "Próxima linha"
        self._opponents_filled = False
        self._edits = 0  # repertório gravado N vezes (a importação em segundo plano confere se mudou)
        self._busy: str | None = None
        self._stop = threading.Event()
        self._bridge = _Bridge()
        self._bridge.done.connect(self._on_done)
        self._bridge.progress.connect(self._on_progress)
        self.suggestion: tuple[str, tuple[str, ...], Suggestion] | None = None  # (raiz, lances, sugestão)
        self.holes: list[Hole] = []
        self.last_generation: GenerationResult | None = None
        self.redo: list[chess.Move] = []
        self.last_attempt: Attempt | None = None
        self.due_now = 0  # vencidos agora (revisões + novos liberados hoje)
        self.opponent_delay_ms = 450
        self.game = SandboxGame(chess.WHITE)
        self.model = SandboxBoardModel(self.game)

        root = QHBoxLayout(self)
        left = QVBoxLayout()
        head = QHBoxLayout()
        title = QLabel("Repertório")
        title.setObjectName("Title")
        head.addWidget(title)
        head.addStretch(1)
        self.rep_cb = QComboBox()
        self.rep_cb.setMinimumWidth(240)
        self.rep_cb.setToolTip("Repertórios de Brancas e de Pretas")
        self.rep_cb.currentIndexChanged.connect(lambda _i: self._rep_selected())
        head.addWidget(self.rep_cb)
        new_btn = QPushButton("Novo…")
        new_btn.clicked.connect(self.new_repertoire_dialog)
        head.addWidget(new_btn)
        left.addLayout(head)
        note = QLabel(
            "Prepare as suas aberturas e treine com repetição espaçada: o ARGUS joga as respostas que "
            "pessoas costumam escolher (entre as que você preparou) e você joga o seu lance preparado."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        left.addWidget(note)
        self.board = ChessBoardWidget()
        self.board.coordinates = True
        self.board.set_model(self.model)
        self.board.moveMade.connect(self._board_moved)
        left.addWidget(self.board, 1)
        nav = QHBoxLayout()
        self.nav_buttons: list[QPushButton] = []
        for text, slot in (
            ("Início", self.goto_root),
            ("◀ Voltar", self.undo),
            ("Avançar ▶", self.redo_move),
            ("Inverter", self.flip),
        ):
            b = QPushButton(text)
            b.clicked.connect(slot)
            nav.addWidget(b)
            self.nav_buttons.append(b)
        self.add_line_btn = QPushButton("Adicionar linha do tabuleiro")
        self.add_line_btn.setToolTip("Acrescenta ao repertório os lances feitos no tabuleiro desde o início")
        self.add_line_btn.clicked.connect(self.add_board_line)
        nav.addWidget(self.add_line_btn)
        left.addLayout(nav)
        self.line_lbl = QLabel("")
        self.line_lbl.setObjectName("Mono")
        self.line_lbl.setWordWrap(True)
        left.addWidget(self.line_lbl)
        root.addLayout(left, 3)

        side = QVBoxLayout()
        card = QFrame()
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        self.stats_lbl = QLabel("")
        self.stats_lbl.setWordWrap(True)
        cl.addWidget(self.stats_lbl)
        side.addWidget(card)

        train_box = QGroupBox("Treino")
        tl = QVBoxLayout(train_box)
        row = QHBoxLayout()
        self.train_btn = QPushButton("Treinar")
        self.train_btn.setObjectName("Primary")
        self.train_btn.setToolTip("Treina o cartão vencido mais atrasado (ou o mais próximo de vencer)")
        self.train_btn.clicked.connect(self.start_training)
        row.addWidget(self.train_btn)
        self.hint_btn = QPushButton("Dica")
        self.hint_btn.setToolTip("Seleciona a peça a mover (o acerto passa a valer 3 em vez de 5)")
        self.hint_btn.clicked.connect(self.give_hint)
        self.hint_btn.setEnabled(False)
        row.addWidget(self.hint_btn)
        self.stop_btn = QPushButton("Parar treino")
        self.stop_btn.clicked.connect(self.stop_training)
        self.stop_btn.setEnabled(False)
        row.addWidget(self.stop_btn)
        tl.addLayout(row)
        opp = QHBoxLayout()
        opp.addWidget(QLabel("Adversário:"))
        self.opp_cb = QComboBox()
        self._fill_opponents()
        self.opp_cb.currentIndexChanged.connect(self._opponent_changed)
        self.opp_cb.setToolTip(
            "Modelo que sorteia as respostas do adversário entre as que você preparou "
            "(e acha os buracos). Maia: rede treinada para prever lances de pessoas daquele rating. "
            "'Adversários reais': as respostas de quem jogou contra você nas partidas que o ARGUS viu "
            "(Monitor); 'Fulano (só o observado)': os lances que o ARGUS viu Fulano jogar."
        )
        opp.addWidget(self.opp_cb, 1)
        tl.addLayout(opp)
        self.train_head = QLabel("Treine o repertório: os lances vencidos aparecem primeiro")
        self.train_head.setStyleSheet("font-size: 13pt; font-weight: 700;")
        self.train_head.setWordWrap(True)
        tl.addWidget(self.train_head)
        self.train_detail = QLabel("")
        self.train_detail.setWordWrap(True)
        tl.addWidget(self.train_detail)
        self.add_sugg_btn = QPushButton("Adicionar sugestão do motor")
        self.add_sugg_btn.setVisible(False)
        self.add_sugg_btn.clicked.connect(self.add_suggestion)
        tl.addWidget(self.add_sugg_btn)
        side.addWidget(train_box)

        lines_box = QGroupBox("Linhas do repertório")
        ll = QVBoxLayout(lines_box)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["Lance", "Revisão"])
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setStretchLastSection(False)
        self.tree.setMinimumHeight(220)
        self.tree.currentItemChanged.connect(lambda cur, _prev: self._tree_selected(cur))
        ll.addWidget(self.tree, 1)
        grid = QGridLayout()
        self.import_btn = QPushButton("Importar PGN…")
        self.import_btn.clicked.connect(self.import_pgn_dialog)
        self.export_btn = QPushButton("Exportar PGN…")
        self.export_btn.clicked.connect(self.export_pgn_dialog)
        self.gen_btn = QPushButton("Gerar a partir de abertura…")
        self.gen_btn.clicked.connect(self.generate_dialog)
        self.holes_btn = QPushButton("Buracos")
        self.holes_btn.setToolTip("Respostas humanas comuns (≥ 10%) sem lance seu preparado, por importância")
        self.holes_btn.clicked.connect(lambda: self.find_holes())
        self.remove_btn = QPushButton("Remover")
        self.remove_btn.setToolTip("Remove o lance selecionado na árvore e o que só se alcança por ele")
        self.remove_btn.clicked.connect(lambda: self.remove_selected())
        self.observed_btn = QPushButton("Montar com as suas partidas")
        self.observed_btn.setToolTip(
            "Linhas só com o que o ARGUS observou: na sua vez, o lance que você mais joga (Monitor/"
            "Laboratório); na vez do adversário, as respostas de quem já jogou contra você (Monitor)"
        )
        self.observed_btn.clicked.connect(lambda: self.build_from_observed())
        for i, b in enumerate(
            (
                self.import_btn,
                self.export_btn,
                self.gen_btn,
                self.holes_btn,
                self.remove_btn,
                self.observed_btn,
            )
        ):
            grid.addWidget(b, i // 2, i % 2)
        ll.addLayout(grid)
        side.addWidget(lines_box, 2)

        holes_box = QGroupBox("Buracos")
        hl = QVBoxLayout(holes_box)
        self.holes_list = QListWidget()
        self.holes_list.setMaximumHeight(170)
        self.holes_list.setToolTip("Clique para ver a posição e a sugestão do motor")
        self.holes_list.currentRowChanged.connect(self._hole_chosen)
        hl.addWidget(self.holes_list)
        side.addWidget(holes_box, 1)
        msg_row = QHBoxLayout()
        self.msg = QLabel("")
        self.msg.setObjectName("Muted")
        self.msg.setWordWrap(True)
        msg_row.addWidget(self.msg, 1)
        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._stop.set)
        msg_row.addWidget(self.cancel_btn)
        side.addLayout(msg_row)
        host = QWidget()
        host.setLayout(side)
        side_scroll = QScrollArea()  # só o painel lateral rola; o tabuleiro fica sempre visível
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(QFrame.Shape.NoFrame)
        side_scroll.setWidget(host)
        side_scroll.setMinimumWidth(400)
        root.addWidget(side_scroll, 3)

        self._edit_widgets = [
            self.add_line_btn,
            self.import_btn,
            self.gen_btn,
            self.holes_btn,
            self.remove_btn,
            self.observed_btn,
        ]
        self._load_repertoires()

    # ================================================================ repertórios
    def _load_repertoires(self, select_id: int | None = None) -> None:
        if self.store is None:
            self.train_head.setText("Repertório indisponível: o banco local (SQLite) não abriu")
            for w in (*self._edit_widgets, self.train_btn, self.export_btn):
                w.setEnabled(False)
            return
        infos = self.store.repertoires()
        if not infos:
            self.store.ensure_default(chess.WHITE)
            self.store.ensure_default(chess.BLACK)
            infos = self.store.repertoires()
        want = select_id if select_id is not None else self.services.settings.extra.get("repertoire.current")
        self.rep_cb.blockSignals(True)
        self.rep_cb.clear()
        for info in infos:
            self.rep_cb.addItem(info.label, info.id)
        idx = self.rep_cb.findData(want)
        self.rep_cb.setCurrentIndex(idx if idx >= 0 else 0)
        self.rep_cb.blockSignals(False)
        self._rep_selected()

    def _rep_selected(self) -> None:
        rid = self.rep_cb.currentData()
        if rid is None or self.store is None:
            return
        if self.session is not None:
            self.stop_training()
        self._stop.set()  # uma tarefa de fundo do repertório anterior é descartada
        self._line_done = False
        self.rep = self.store.load(int(rid))
        self.services.settings.extra["repertoire.current"] = int(rid)
        self.trainer = None  # o reforço do dia volta do banco no treinador novo
        self.holes = []
        self.holes_list.clear()
        self._clear_suggestion()
        self._set_orientation(self.rep.color)
        self.goto_root()
        self._refresh_content()

    def create_repertoire(self, name: str, color: chess.Color) -> Repertoire | None:
        if self.store is None:
            return None
        try:
            rep = self.store.create(name, color)
        except ValueError as exc:
            self.msg.setText(str(exc))
            return None
        self._load_repertoires(rep.id)
        return self.rep

    def new_repertoire_dialog(self) -> None:
        name, ok = QInputDialog.getText(self, "Novo repertório", "Nome:")
        if not ok or not name.strip():
            return
        side, ok = QInputDialog.getItem(
            self, "Novo repertório", "Você joga de:", ["Brancas", "Pretas"], 0, False
        )
        if ok:
            self.create_repertoire(name, chess.WHITE if side == "Brancas" else chess.BLACK)

    def _save(self) -> None:
        if self.store is not None and self.rep is not None:
            self._edits += 1
            self.store.save(self.rep)
            self.rep_cb.setItemText(self.rep_cb.currentIndex(), self.rep.label)

    def add_line(
        self, start_fen: str, moves_uci: Sequence[str], color: chess.Color, replace: bool = False
    ) -> AddResult:
        """Acrescenta uma linha ao repertório da cor ``color`` (o atual, se for dessa cor; senão o
        primeiro dessa cor). Ponto de entrada para o Planejador ("Adicionar ao repertório")."""
        if self.store is None:
            return AddResult(error="Repertório indisponível")
        if self.rep is None or self.rep.color != color:
            target = self.store.ensure_default(color)
            self._load_repertoires(target.id)
        assert self.rep is not None
        res = self.rep.add_line(start_fen, list(moves_uci), replace=replace)
        self._save()
        self._refresh_content()
        self.msg.setText(self._add_text(res))
        return res

    def build_from_observed(self, store: object = None) -> tuple[int, int]:
        """Acrescenta ao repertório atual as linhas observadas (você × adversários reais).
        Devolve (linhas, lances novos)."""
        if self.store is None or self.rep is None:
            self.msg.setText("Crie ou escolha um repertório primeiro.")
            return 0, 0
        from argus.chess.observation import YOU, observed_lines
        from argus.storage.observation_store import ObservationStore

        obs = store if isinstance(store, ObservationStore) else ObservationStore()
        # adversário = quem jogou contra você (Monitor); PGNs importados na página Aprendizado
        # ficam com o nome do cabeçalho e não são "você" nem seus adversários
        lines = observed_lines(obs.replies_of(YOU), obs.replies_against(YOU), self.rep.color)
        added = 0
        for line in lines:
            added += self.rep.add_line(chess.STARTING_FEN, line).added_moves
        if lines:
            self._save()
            self._refresh_content()
        side = "Brancas" if self.rep.color == chess.WHITE else "Pretas"
        self.msg.setText(
            f"{len(lines)} linha(s) observadas de {side}: {added} lance(s) novo(s) no repertório."
            if lines
            else f"Ainda não há partidas suas de {side} observadas (Monitor ou Laboratório)."
        )
        return len(lines), added

    def _add_text(self, res: AddResult) -> str:
        if res.error:
            return f"Linha não adicionada: {res.error}"
        if not res.conflicts:
            if not res.added_moves:
                return "A linha já estava no repertório (nenhum lance novo)."
            return f"Linha adicionada: {res.added_moves} lance(s) novo(s) no repertório."
        c = res.conflicts[0]
        b = chess.Board(c.fen)
        have = b.san(chess.Move.from_uci(c.existing_uci)) if c.existing_uci else "?"
        new = b.san(chess.Move.from_uci(c.new_uci))
        where = f"no lance {b.fullmove_number} você já prepara {have} (não {new})"
        if not res.added_moves:  # o conflito veio antes de qualquer lance novo: nada entrou
            return f"Linha não adicionada: {where}."
        return f"Linha adicionada até um conflito: {res.added_moves} lance(s) novo(s); {where}."

    def _replace_cost(self, start_fen: str, moves: Sequence[str]) -> tuple[int, int, int]:
        """O que ``add_line(..., replace=True)`` apagaria, simulado numa cópia: (posições
        removidas, cartões que somem ou recomeçam, quantos desses já tinham revisões)."""
        rep = self.rep
        if rep is None:
            return 0, 0, 0
        sim = rep.copy()
        sim.add_line(start_fen, list(moves), replace=True)
        positions = sum(1 for k in rep.nodes if k not in sim.nodes)
        after = dict(sim.cards())
        lost = [k for k, uci in rep.cards() if after.get(k) != uci]
        studied = set()
        if self.store is not None and rep.id is not None:
            studied = {c.key for c in self.store.cards(rep.id) if not c.is_new}
        return positions, len(lost), sum(1 for k in lost if k in studied)

    # ================================================================ tabuleiro (edição)
    def _set_orientation(self, color: chess.Color) -> None:
        self.model.orientation = (
            Orientation.WHITE_BOTTOM if color == chess.WHITE else Orientation.BLACK_BOTTOM
        )
        self.board.set_model(self.model)

    def flip(self) -> None:
        self._set_orientation(self.model.orientation != Orientation.WHITE_BOTTOM)

    def goto_position(self, root_fen: str, moves: Sequence[str]) -> None:
        """Mostra a posição ``root_fen`` + ``moves`` no modo edição (fora do treino)."""
        if self.session is not None:
            return
        b = chess.Board(root_fen)
        for uci in moves:
            b.push(chess.Move.from_uci(uci))
        self.redo.clear()
        self.model.selected = None
        self.model.promotion = None
        self.model.controls = {chess.WHITE, chess.BLACK}
        self.game.load(b)
        self._refresh_position()

    def goto_root(self) -> None:
        rep = self.rep
        root = rep.nodes[rep.roots[0]].fen if rep is not None and rep.roots else chess.STARTING_FEN
        self.goto_position(root, [])

    def undo(self) -> None:
        if self.session is not None:
            return
        mv = self.game.undo()
        if mv is not None:
            self.redo.append(mv)
            self._refresh_position()

    def redo_move(self) -> None:
        if self.session is None and self.redo:
            if not self.game.push(self.redo.pop(), by_agent=False):
                self.redo.clear()
            self._refresh_position()

    def add_board_line(self) -> None:
        if self.rep is None:
            return
        board, _, _ = self.game.snapshot()
        moves = [m.uci() for m in board.move_stack]
        if not moves:
            self.msg.setText("Faça os lances no tabuleiro (dos dois lados) e clique em Adicionar.")
            return
        root = board.root().fen()
        res = self.add_line(root, moves, self.rep.color)
        if res.conflicts:
            positions, cards, studied = self._replace_cost(root, moves)
            if positions or cards:
                cost = (
                    f"Isto remove {_plural(positions, 'posição', 'posições')} que só se alcançam pelo "
                    f"lance antigo e {_plural(cards, 'cartão', 'cartões')} de revisão (somem ou recomeçam)"
                    + (f", {studied} deles com progresso de revisão, que se perde." if studied else ".")
                )
            else:
                cost = "Nada além do lance trocado é removido."
            answer = QMessageBox.question(
                self,
                "Substituir lance preparado?",
                self._add_text(res) + f"\n\nSubstituir pelo lance novo? {cost}",
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.add_line(root, moves, self.rep.color, replace=True)

    def _refresh_position(self) -> None:
        board, _, _ = self.game.snapshot()
        self.board.update()
        if self.session is not None:
            return
        rep = self.rep
        line = format_line(board.root().fen(), [m.uci() for m in board.move_stack])
        parts = [line or "Posição inicial"]
        book = book_if_ready()
        if book is not None:
            op = book.identify(board)
            if op is not None:
                parts.append(op.label())
        arrows: list[BoardArrow] = []
        if rep is not None:
            node = rep.node(board)
            if node is None:
                parts.append("fora do repertório")
            elif board.turn == rep.color:
                mine = node.my_move
                if mine:
                    mv = chess.Move.from_uci(mine)
                    parts.append(f"seu lance preparado: {board.san(mv)}")
                    arrows.append(BoardArrow(mv.from_square, mv.to_square, PREPARED, "preparado"))
                else:
                    parts.append("sua vez — sem lance preparado")
            else:
                sans = []
                for uci in node.replies:
                    mv = chess.Move.from_uci(uci)
                    sans.append(board.san(mv))
                    arrows.append(BoardArrow(mv.from_square, mv.to_square, REPLY, emphasis=False))
                parts.append("respostas preparadas: " + (", ".join(sans) if sans else "nenhuma"))
        self.board.set_arrows(arrows)
        self.line_lbl.setText(" · ".join(parts))

    def _board_moved(self) -> None:
        if self.session is None:
            self.redo.clear()
            self._refresh_position()
            return
        self._training_move()

    # ================================================================ árvore
    def _refresh_tree(self) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        rep = self.rep
        if rep is None or self.store is None or rep.id is None:
            self.tree.blockSignals(False)
            return
        cards = {c.key: c for c in self.store.cards(rep.id)}
        now = self.clock()
        expanded: set[str] = set()
        bold = QFont()
        bold.setBold(True)
        for root in rep.roots:
            if root not in rep.nodes or root in expanded:
                continue
            root_fen = rep.nodes[root].fen
            if root_fen.split(" ")[0] != chess.STARTING_BOARD_FEN:
                head = QTreeWidgetItem([f"(posição de partida: {root_fen})", ""])
                head.setData(0, _ROLE, (root_fen, ()))
                self.tree.addTopLevelItem(head)
                parent: QTreeWidgetItem | None = head
            else:
                parent = None
            self._add_children(parent, chess.Board(root_fen), root, root_fen, (), expanded, cards, now, bold)
        self.tree.expandToDepth(7)
        self.tree.blockSignals(False)

    def _add_children(
        self,
        parent: QTreeWidgetItem | None,
        board: chess.Board,
        key: str,
        root_fen: str,
        path: tuple[str, ...],
        expanded: set[str],
        cards: dict[str, Card],
        now: float,
        bold: QFont,
    ) -> None:
        rep = self.rep
        assert rep is not None
        if key in expanded:
            return
        expanded.add(key)
        mine = board.turn == rep.color
        for uci, child_key in rep.children(key):  # chaves já conhecidas: sem ``board.epd()`` por item
            mv = chess.Move.from_uci(uci)
            san = board.san(mv)
            num = f"{board.fullmove_number}." if board.turn == chess.WHITE else f"{board.fullmove_number}…"
            transposes = child_key in expanded
            item = QTreeWidgetItem([num + san + (" (transpõe)" if transposes else ""), ""])
            item.setData(0, _ROLE, (root_fen, (*path, uci)))
            if mine:
                item.setFont(0, bold)
                item.setForeground(0, QColor(PREPARED))
                c = cards.get(key)
                if c is not None:
                    item.setText(1, _card_status(c, now))
            if parent is None:
                self.tree.addTopLevelItem(item)
            else:
                parent.addChild(item)
            if not transposes:
                child = board.copy(stack=False)
                child.push(mv)
                self._add_children(item, child, child_key, root_fen, (*path, uci), expanded, cards, now, bold)

    def _tree_selected(self, item: QTreeWidgetItem | None) -> None:
        if item is None or self.session is not None:
            return
        data = item.data(0, _ROLE)
        if data:
            root_fen, path = data
            self.goto_position(root_fen, list(path))

    def select_line(self, moves: Sequence[str]) -> bool:
        """Seleciona na árvore o item da linha ``moves`` (a partir da raiz)."""
        want = tuple(moves)

        def walk(item: QTreeWidgetItem) -> QTreeWidgetItem | None:
            data = item.data(0, _ROLE)
            if data and tuple(data[1]) == want:
                return item
            for i in range(item.childCount()):
                hit = walk(item.child(i))
                if hit is not None:
                    return hit
            return None

        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            hit = walk(top) if top is not None else None
            if hit is not None:
                self.tree.setCurrentItem(hit)
                return True
        return False

    def remove_selected(self, confirm: bool = True) -> int:
        item = self.tree.currentItem()
        if item is None or self.rep is None or self.session is not None:
            self.msg.setText("Selecione na árvore o lance a remover.")
            return 0
        root_fen, path = item.data(0, _ROLE)
        text = format_line(root_fen, path) or "a posição de partida"
        if confirm:
            answer = QMessageBox.question(
                self, "Remover do repertório", f"Remover {text} e o que vem depois?"
            )
            if answer != QMessageBox.StandardButton.Yes:
                return 0
        removed = self.rep.remove_line(root_fen, list(path))
        self._save()
        self._refresh_content()
        self.goto_position(root_fen, list(path)[:-1])
        self.msg.setText(f"Removido: {text} ({removed} posição(ões) a menos).")
        return removed

    # ================================================================ PGN
    def import_pgn_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Importar PGN para o repertório", "", "PGN (*.pgn)")
        if not path:
            return
        with open(path, encoding="utf-8", errors="replace") as f:
            self.import_pgn_text(f.read())

    def import_pgn_text(self, text: str) -> bool:
        """Importa em segundo plano (um PGN grande leva segundos), numa cópia do repertório."""
        if self.rep is None or self.session is not None:
            return False
        rep = self.rep.copy()
        edits = self._edits

        def work() -> tuple[Repertoire, ImportResult, int]:
            return rep, rep.import_pgn(text), edits

        return self._run_bg("importar", work)

    def _imported(self, result: tuple[Repertoire, ImportResult, int]) -> None:
        rep, res, edits = result
        assert self.rep is not None
        if edits == self._edits:
            self.rep = rep  # nada mudou durante a importação: a cópia importada vira o repertório
        else:
            self.rep.merge(rep)  # editado no meio (ex.: linha do Planejador): junta sem perder nada
        self._save()
        self._refresh_content()
        self.goto_root()
        parts = [f"PGN: {res.games} partida(s), {res.added_moves} lance(s) novo(s)"]
        if res.conflicts:
            parts.append(f"{len(res.conflicts)} alternativa(s) sua(s) ignorada(s) (um lance por posição)")
        if res.errors:
            parts.append(f"{len(res.errors)} erro(s): {res.errors[0]}")
        self.msg.setText(" · ".join(parts))

    def export_pgn_dialog(self) -> None:
        if self.rep is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportar repertório", f"{self.rep.name}.pgn", "PGN (*.pgn)"
        )
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.rep.export_pgn())
            self.msg.setText(f"Repertório exportado: {path}")

    # ================================================================ tarefas de fundo
    def _run_bg(self, task: str, fn: Callable[[], object]) -> bool:
        """Roda ``fn`` numa thread daemon; o resultado volta por sinal Qt (``_on_done``)."""
        if self._busy is not None:
            self.msg.setText(f"Aguarde: {self._busy} em andamento…")
            return False
        self._busy = task
        self._stop.clear()
        self._set_busy(True)
        bridge = self._bridge
        rep_id = self.rep.id if self.rep is not None else None

        def work() -> None:
            try:
                result = fn()
            except Exception as exc:
                log.exception("Tarefa de repertório falhou: %s", task)
                result = exc
            with contextlib.suppress(RuntimeError):  # a página foi destruída
                bridge.done.emit(task, result, rep_id)

        threading.Thread(target=work, name=f"argus-repertorio-{task}", daemon=True).start()
        return True

    def _set_busy(self, busy: bool) -> None:
        for w in (*self._edit_widgets, self.train_btn):
            w.setEnabled(not busy and (self.session is None or w is self.train_btn))
        self.cancel_btn.setVisible(busy and self._busy in ("gerar", "buracos"))
        # "Parar treino" também cancela o sorteio da próxima linha em andamento
        self.stop_btn.setEnabled(self.session is not None or (busy and self._busy == "treino"))
        if busy:
            self.msg.setText(f"{self._busy.capitalize() if self._busy else ''}…")

    @property
    def busy(self) -> bool:
        return self._busy is not None

    def _on_progress(self, text: str) -> None:
        self.msg.setText(text)

    def _on_done(self, task: str, result: object, rep_id: object) -> None:
        self._busy = None
        self._close_retired()  # a tarefa terminou: ninguém mais usa os modelos trocados durante ela
        self._set_busy(False)
        if isinstance(result, Exception):
            self.msg.setText(f"Falha ({task}): {result}")
            return
        if self.rep is None or self.rep.id != rep_id:
            self.msg.setText(f"Resultado descartado ({task}): o repertório foi trocado no meio.")
            return
        handlers: dict[str, Callable[[object], None]] = {
            "treino": self._begin_session,  # type: ignore[dict-item]
            "gerar": self._generated,  # type: ignore[dict-item]
            "buracos": self._holes_ready,  # type: ignore[dict-item]
            "importar": self._imported,  # type: ignore[dict-item]
            "sugestão": self._suggestion_ready,  # type: ignore[dict-item]
        }
        handlers[task](result)

    # ---------------------------------------------------------------- modelo humano
    def set_human_model(self, model: HumanModel | None) -> None:
        """Usa ``model`` (ex.: um modelo aprendido observando adversários) no lugar da escolha da
        interface — para o treino, a geração e os buracos; ``None`` volta à escolha da interface.
        Quem passa o modelo continua dono dele (a página não o fecha)."""
        self._human_override = model
        if self.trainer is not None:
            self.trainer.set_model(self.human_model())

    def human_model(self) -> HumanModel:
        if self._human_override is not None:
            return self._human_override
        key = self.opp_cb.currentData()
        if self._human is None or self._human_key != key:
            self._close_human()
            if isinstance(key, str) and key.startswith(OBSERVED_PREFIX):
                self._human = observed_model(key[len(OBSERVED_PREFIX) :])
            else:
                self._human = default_model(int(key)) if key else BookModel()
            self._human_key = key
        return self._human

    def _opponent_changed(self) -> None:
        self.services.settings.extra["repertoire.opponent"] = self.opp_cb.currentData()

    def _close_human(self) -> None:
        model, self._human = self._human, None
        self._human_key = None
        if model is None:
            return
        if self._busy is None:
            close_model(model)
        else:
            # uma tarefa de fundo pode estar consultando este modelo: fechar agora travaria a
            # interface esperando o lc0; fecha quando ela terminar (``_on_done``)
            self._retired.append(model)

    def _close_retired(self) -> None:
        models, self._retired = self._retired, []
        for model in models:
            close_model(model)

    # ---------------------------------------------------------------- geração
    def generate_dialog(self) -> None:
        book = book_if_ready()
        dlg = GenerateDialog(self, opening_choices(book) if book is not None else [])
        if dlg.exec() and dlg.opening.text().strip():
            self.generate(dlg.opening.text().strip(), dlg.depth_spin.value(), dlg.min_prob.value())

    def generate(self, opening: str, depth: int = 6, min_prob: float = 0.12, time_s: float = 0.15) -> bool:
        """Gera (em segundo plano) linhas a partir de uma abertura do livro — nome ou ECO."""
        if self.rep is None or self.session is not None:
            return False
        rep = self.rep.copy()
        model = self.human_model()
        services = self.services
        stop = self._stop
        progress = self._bridge.progress

        def work() -> tuple[Repertoire, GenerationResult]:
            book = default_book()
            if book is None:
                raise RuntimeError("livro de aberturas indisponível")
            engine = services.make_engine()
            if engine is None:
                raise RuntimeError("Stockfish não encontrado — a geração precisa do motor")
            try:
                res = rep.generate_from_opening(
                    opening, engine, model, depth, min_prob, time_s=time_s, book=book,
                    on_progress=progress.emit, stop=stop,
                )  # fmt: skip
            finally:
                engine.close()
            return rep, res

        return self._run_bg("gerar", work)

    def _generated(self, result: tuple[Repertoire, GenerationResult]) -> None:
        rep, res = result
        self.last_generation = res
        label = res.opening.label()
        if res.line.conflicts or res.line.error:
            self.msg.setText(f"{label}: " + self._add_text(res.line) + " Nada foi gerado.")
            return
        assert self.rep is not None
        # junta (em vez de trocar): o que foi editado durante a geração não se perde
        self.rep.merge(rep)
        self._save()
        self._refresh_content()
        self.goto_position(chess.STARTING_FEN, list(res.opening.moves_uci))
        extra = " (interrompido)" if res.stopped else ""
        fallback = f", {res.fallback_replies} pela melhor resposta do motor" if res.fallback_replies else ""
        self.msg.setText(
            f"{label}: {res.my_moves} lance(s) seu(s) e {res.replies} resposta(s) humana(s){fallback} · "
            f"{res.expanded} posições, {res.engine_calls} consultas ao motor{extra}."
        )

    # ---------------------------------------------------------------- buracos
    def find_holes(self, min_prob: float = 0.1) -> bool:
        if self.rep is None or self.session is not None:
            return False
        rep = self.rep.copy()
        model = self.human_model()
        services = self.services
        stop = self._stop

        def work() -> HoleReport:
            engine = services.make_engine()  # opcional: sem motor, buracos sem sugestão
            try:
                return rep.hole_report(
                    model, min_prob, engine=engine, suggest_top=8, book=book_if_ready(), stop=stop
                )
            finally:
                if engine is not None:
                    engine.close()

        return self._run_bg("buracos", work)

    def _holes_ready(self, report: HoleReport) -> None:
        holes = report.holes
        self.holes = holes
        self.holes_list.blockSignals(True)
        self.holes_list.clear()
        for h in holes:
            tail = f" → sugestão: {h.suggestion.san}" if h.suggestion is not None else ""
            self.holes_list.addItem(h.label() + tail)
        self.holes_list.blockSignals(False)
        if report.stopped:
            self.msg.setText(
                f"Busca de buracos cancelada — resultado parcial: {_plural(len(holes), 'buraco', 'buracos')} "
                "até ali (busque de novo para a lista completa)."
            )
        elif holes:
            self.msg.setText(f"{len(holes)} buraco(s), do mais provável para o menos provável.")
        else:
            self.msg.setText("Nenhum buraco: toda resposta humana comum (≥ 10%) tem um lance seu preparado.")

    def _hole_chosen(self, row: int) -> None:
        if not 0 <= row < len(self.holes) or self.session is not None:
            return
        h = self.holes[row]
        moves = (*h.path_uci, h.reply_uci)
        self.goto_position(h.root_fen, list(moves))
        if h.suggestion is not None:
            self._offer(h.root_fen, moves, h.suggestion)
        else:
            self.request_suggestion(h.root_fen, moves)

    # ---------------------------------------------------------------- sugestão do motor
    def request_suggestion(self, root_fen: str, moves: Sequence[str]) -> bool:
        board = chess.Board(root_fen)
        for uci in moves:
            board.push(chess.Move.from_uci(uci))
        services = self.services
        path = tuple(moves)

        def work() -> tuple[str, tuple[str, ...], Suggestion | None]:
            engine = services.make_engine()
            if engine is None:
                raise RuntimeError("Stockfish não encontrado — sem sugestão do motor")
            try:
                return root_fen, path, suggest_move(board, engine, 0.3, book_if_ready())
            finally:
                engine.close()

        return self._run_bg("sugestão", work)

    def _suggestion_ready(self, result: tuple[str, tuple[str, ...], Suggestion | None]) -> None:
        root_fen, moves, sug = result
        if sug is not None:
            self._offer(root_fen, moves, sug)

    def _offer(self, root_fen: str, moves: Sequence[str], sug: Suggestion) -> None:
        self.suggestion = (root_fen, tuple(moves), sug)
        value = (
            f" ({sug.value_cp / 100:+.2f} para você)"
            if sug.value_cp is not None and abs(sug.value_cp) < 90_000
            else ""
        )
        book = " · teoria" if sug.from_book else ""
        self.add_sugg_btn.setText(f"Adicionar {sug.san} ao repertório — sugestão do motor{value}{book}")
        self.add_sugg_btn.setVisible(True)
        self.add_sugg_btn.setEnabled(True)

    def _clear_suggestion(self) -> None:
        self.suggestion = None
        self.add_sugg_btn.setVisible(False)

    def add_suggestion(self) -> AddResult | None:
        if self.suggestion is None or self.rep is None:
            return None
        root_fen, moves, sug = self.suggestion
        self._clear_suggestion()
        res = self.rep.add_line(root_fen, [*moves, sug.uci])
        self._save()
        self._refresh_content()
        self.msg.setText(f"{sug.san} entrou no repertório como lance novo. " + self._add_text(res))
        if self.session is None:
            self.goto_position(root_fen, list(moves))
        return res

    # ================================================================ treino
    def _new_per_day(self) -> int:
        try:
            return max(0, int(self.services.settings.extra.get("repertoire.new_per_day", NEW_PER_DAY)))
        except (TypeError, ValueError):
            return NEW_PER_DAY

    def _ensure_trainer(self) -> RepertoireTrainer | None:
        rep = self.rep
        if rep is None or rep.id is None or self.store is None:
            return None
        if self.trainer is None or self.trainer.rep is not rep:
            self.trainer = RepertoireTrainer(
                rep, self.store, self.human_model(), new_per_day=self._new_per_day(), now=self.clock()
            )
        return self.trainer

    def start_training(self) -> bool:
        trainer = self._ensure_trainer()
        if trainer is None or self.rep is None:
            return False
        if not self.rep.cards():
            self.train_head.setText("Nada para treinar ainda")
            self.train_detail.setText(
                "Adicione linhas: jogue no tabuleiro e clique em Adicionar, importe um PGN ou gere a partir "
                "de uma abertura do livro."
            )
            return False
        trainer.set_model(self.human_model())  # a escolha atual do adversário
        now = self.clock()
        self._clear_suggestion()
        self._train_req += 1
        req = self._train_req
        return self._run_bg("treino", lambda: (req, trainer.new_session(now)))

    def _begin_session(self, result: tuple[int, TrainingSession | None]) -> None:
        req, session = result
        if req != self._train_req:  # "Parar treino" durante o sorteio: a linha sorteada é descartada
            self.msg.setText("Treino parado: a linha sorteada foi descartada.")
            return
        if session is None or self.rep is None:
            self.train_head.setText("Nada para treinar")
            return
        self.session = session
        self._line_done = False
        self._token += 1
        self.redo.clear()
        self.game.new_game(self.rep.color, start=chess.Board(session.root_fen))
        self.model.selected = None
        self.model.promotion = None
        self.model.controls = set()
        self._set_orientation(self.rep.color)
        self.board.set_arrows([])
        self.stop_btn.setEnabled(True)
        for w in self._edit_widgets:
            w.setEnabled(False)
        target = format_line(session.root_fen, session.moves[: session.target_ply + 1])
        self.line_lbl.setText(f"Treino ({session.mode.value}) · alvo: {target}")
        self.train_detail.setText("")
        self._advance()

    def _advance(self) -> None:
        s = self.session
        if s is None or self.rep is None:
            return
        self.board.update()
        if s.finished:
            self._session_finished()
            return
        step = s.current_step()
        if step is None:
            self.model.controls = set()
            self.hint_btn.setEnabled(False)
            self.train_head.setText("Vez do adversário…")
            token = self._token
            QTimer.singleShot(self.opponent_delay_ms, lambda: self._opponent_step(token))
            return
        self.model.controls = {self.rep.color}
        if step.new and not step.hint:
            uci = s.reveal() or step.move_uci
            mv = chess.Move.from_uci(uci)
            self.board.set_arrows([BoardArrow(mv.from_square, mv.to_square, PREPARED, "novo")])
            self.train_head.setText(f"Lance novo do seu repertório: jogue {step.san}")
        elif not step.errors:
            self.train_head.setText("Sua vez: jogue o seu lance preparado")
        self.hint_btn.setEnabled(not step.hint)

    def _opponent_step(self, token: int) -> None:
        s = self.session
        if token != self._token or s is None:
            return
        uci = s.play_opponent()
        if uci is None:
            return
        self.game.push(chess.Move.from_uci(uci), by_agent=False)
        self._advance()

    def give_hint(self) -> None:
        s = self.session
        if s is None or not s.my_turn():
            return
        sq = s.hint()
        if sq is None:
            return
        self.model.selected = sq
        self.board.update()
        self.hint_btn.setEnabled(False)
        self.train_head.setText(f"Dica: mova a peça de {chess.square_name(sq)}")

    def _training_move(self) -> None:
        s = self.session
        _board, last, _ = self.game.snapshot()
        if s is None or last is None or not s.my_turn():
            return
        a = s.submit(last.uci(), self.clock())
        self.last_attempt = a
        if a.correct:
            self.board.set_arrows([])
            step = s.steps[s.ply - 1]
            if a.recorded is not None:
                note = f" · nota {a.recorded} registrada"
            elif step.errors:
                note = ""  # o erro já foi registrado
            elif step.graded_today:
                note = " · já revisado hoje: não muda o agendamento"
            elif s.mode == SessionMode.RELEARN:
                note = " · reforço do dia: não muda o agendamento"
            elif s.mode == SessionMode.AHEAD:
                note = " · treino adiantado: não muda o agendamento"
            else:
                note = " · revisão não vencida: não muda o agendamento"
            self.train_detail.setText(a.message + note)
            play_sound("good" if a.quality >= 5 else "move", self.services.settings.sounds_enabled)
            self._refresh_stats()
            self._advance()
            return
        self.game.undo()
        mv = chess.Move.from_uci(a.expected_uci)
        self.board.set_arrows([BoardArrow(mv.from_square, mv.to_square, PREPARED, "preparado")])
        self.train_head.setText("Não é o lance preparado")
        self.train_detail.setText(a.message)
        self.hint_btn.setEnabled(False)
        play_sound("bad", self.services.settings.sounds_enabled)
        self.board.update()

    def _session_finished(self) -> None:
        """Fim da linha: o resumo fica na tela e a página volta ao modo edição (árvore, Voltar,
        Remover, Buracos...) na posição final; "Próxima linha" sorteia outra."""
        s = self.session
        if s is None:
            return
        self.session = None
        self._line_done = True
        self._token += 1
        self.model.controls = {chess.WHITE, chess.BLACK}
        self.model.selected = None
        self.hint_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        for w in self._edit_widgets:
            w.setEnabled(not self.busy)
        self._refresh_position()
        if s.end_reason == EndReason.UNPREPARED and s.unprepared_fen is not None:
            self.train_head.setText("Você ainda não preparou isto")
            self.train_detail.setText(
                f"Depois de {format_line(s.root_fen, s.moves)} você não tem lance preparado. "
                f"Peça a sugestão do motor e adicione ao repertório. {s.summary()}"
            )
            self.request_suggestion(s.root_fen, s.moves)
        else:
            self.train_head.setText("Linha concluída ✔")
            self.train_detail.setText(s.summary() + " · Explore a posição ou treine a próxima linha.")
        self._refresh_content()

    def stop_training(self) -> None:
        self.session = None
        self._line_done = False
        self._token += 1
        self._train_req += 1  # um sorteio em andamento (próxima linha) é descartado ao terminar
        self.model.controls = {chess.WHITE, chess.BLACK}
        self.model.selected = None
        self.stop_btn.setEnabled(False)
        self.hint_btn.setEnabled(False)
        for w in self._edit_widgets:
            w.setEnabled(not self.busy)
        self.train_head.setText("Treino parado — explore a posição ou treine de novo")
        self._refresh_position()
        self._refresh_content()

    # ================================================================ geral
    def _refresh_stats(self) -> None:
        rep = self.rep
        if rep is None or rep.id is None or self.store is None:
            return
        now = self.clock()
        st = self.store.stats(rep.id, now)
        trainer = self._ensure_trainer()
        reviews, new = trainer.due_counts(now) if trainer is not None else (0, 0)
        self.due_now = reviews + new
        self.stats_lbl.setText(
            f"<b>{rep.label}</b> · {_plural(len(rep), 'posição', 'posições')}<br>{st.text()}"
            + ("<br><i>sanguessuga = lance esquecido 4 vezes ou mais</i>" if st.leeches else "")
        )
        parts = ([_plural(reviews, "revisão", "revisões")] if reviews else []) + (
            [_plural(new, "novo", "novos")] if new else []
        )
        label = "Próxima linha" if self._line_done else "Treinar"
        self.train_btn.setText(f"{label} ({' + '.join(parts) or 'nada vencido'})")

    def _fill_opponents(self) -> None:
        """(Re)monta o combo de adversários — Maia por rating, livro e os jogadores observados até
        agora (a página Aprendizado e o Monitor acrescentam jogadores com o app aberto)."""
        first = not self._opponents_filled
        self._opponents_filled = True
        if first:
            wanted = self.services.settings.extra.get("repertoire.opponent", 1500)
        else:
            wanted = self.opp_cb.currentData()
        self.opp_cb.blockSignals(True)
        self.opp_cb.clear()
        for r in available_ratings():
            self.opp_cb.addItem(f"Maia {r} + livro (humano ~{r})", r)
        self.opp_cb.addItem("Livro de aberturas (popularidade)", 0)
        for label, key in observed_opponent_options():
            self.opp_cb.addItem(label, key)
        idx = self.opp_cb.findData(wanted)
        self.opp_cb.setCurrentIndex(idx if idx >= 0 else 0)
        self.opp_cb.blockSignals(False)
        if not first and self.opp_cb.currentData() != wanted:
            self._opponent_changed()  # o jogador escolhido sumiu (apagado na página Aprendizado)

    def _refresh_content(self) -> None:
        """Árvore, estatísticas e contagem de vencidos (depois de cada mudança)."""
        self._refresh_tree()
        self._refresh_stats()

    def refresh(self) -> None:
        """Ao abrir a página: adversários observados, árvore, estatísticas e vencidos."""
        self._fill_opponents()
        self._refresh_content()

    def shutdown(self) -> None:
        self._stop.set()
        self.session = None
        self._token += 1
        self._train_req += 1
        models = [m for m in (*self._retired, self._human) if m is not None]
        self._retired, self._human, self._human_key = [], None, None
        if self._busy is None:
            for m in models:
                close_model(m)
        elif models:
            # a tarefa de fundo ainda pode estar no meio de uma consulta: fecha sem travar a
            # interface (o modelo fechado não reabre o lc0 — ``MaiaModel.close``)
            def close_all() -> None:
                for m in models:
                    close_model(m)

            threading.Thread(target=close_all, name="argus-repertorio-fechar", daemon=True).start()


def _card_status(c: Card, now: float) -> str:
    if c.leech:
        return "sanguessuga"
    if c.is_new:
        return "novo"
    days = c.days_until_due(now)
    return "hoje" if days == 0 else f"em {days} d"
