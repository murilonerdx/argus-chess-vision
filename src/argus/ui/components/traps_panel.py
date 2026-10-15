"""Painel "Armadilhas práticas" do Planejador: lances que armam armadilhas contra um modelo humano.

Calcula em segundo plano (``traps.TrapService`` com um Stockfish PRÓPRIO) quando é a vez do lado
escolhido e a análise principal da posição já terminou; uma posição nova cancela o cálculo
anterior. Clicar num lance desenha as setas do lance-armadilha e do erro provável da resposta.

Só existe no Planejador (tabuleiro do próprio app) — nunca no Monitor de partidas ao vivo.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

import chess
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from argus.chess.human_model import BookModel, HumanModel, MaiaModel
from argus.chess.maia import available_ratings
from argus.chess.traps import (
    TrapEngine,
    TrapInfo,
    TrapRequest,
    TrapService,
    close_model,
    explain,
    pawns,
    pct,
    you_model,
)
from argus.storage.progress import YOU, ProgressStore
from argus.ui.components.chess_board_widget import BoardArrow

log = logging.getLogger(__name__)

MODEL_YOU = "voce"
MODEL_BOOK = "livro"
MODEL_OBSERVED = "obs:"  # + nome do jogador observado (aprendizado por observação)
TRAP_COLOR = "#ffcc00"  # distinto das cores dos candidatos
MISTAKE_COLOR = "#f0564f"
SIDE_MINE, SIDE_OPPONENT = 0, 1


def model_options() -> list[tuple[str, str]]:
    """(rótulo, chave) do combo de modelo humano; Maia só aparece se estiver instalado."""
    opts = [(f"Maia {r} (humanos ~{r})", f"maia-{r}") for r in available_ratings()]
    opts.append(("Você (seus lances + Maia/livro)", MODEL_YOU))
    opts.append(("Livro de aberturas", MODEL_BOOK))
    try:
        from argus.storage.observation_store import ObservationStore

        for summary in ObservationStore().players():
            if summary.positions:
                opts.append((f"{summary.player} (só o observado)", MODEL_OBSERVED + summary.player))
    except Exception:
        log.exception("Falha ao listar jogadores observados")
    return opts


def _color_name(color: chess.Color) -> str:
    return "Brancas" if color == chess.WHITE else "Pretas"


class _TrapBridge(QObject):
    done = Signal(str, object, bool, str)  # chave, list[TrapInfo], cancelado, erro
    progress = Signal(str, int, int)  # chave, consultas feitas, previstas


class TrapsPanel(QGroupBox):
    arrowsChanged = Signal()  # seleção mudou: o Planejador redesenha as setas
    changed = Signal()  # configuração mudou: o Planejador chama update_position de novo

    def __init__(
        self,
        engine_factory: Callable[[], TrapEngine | None],
        extra: dict[str, Any],
        progress_store: Callable[[], ProgressStore | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("Armadilhas práticas", parent)
        self._engine_factory = engine_factory
        self._extra = extra  # Settings.extra (preferências novas ficam aqui)
        self._progress_store = progress_store
        self._service: TrapService | None = None
        self._engine_missing = False
        self._models: dict[str, HumanModel] = {}
        self._wanted: str | None = None  # pedido em cálculo cujo resultado queremos mostrar
        self._results: OrderedDict[str, tuple[chess.Board, list[TrapInfo]]] = OrderedDict()
        self._shown_key: str | None = None
        self._against_me = False
        self.infos: list[TrapInfo] = []
        self.selected: TrapInfo | None = None
        self._bridge = _TrapBridge()
        self._bridge.done.connect(self._on_done)
        self._bridge.progress.connect(self._on_progress)

        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.enabled_cb = QCheckBox("Procurar")
        self.enabled_cb.setChecked(bool(extra.get("traps_enabled", True)))
        self.enabled_cb.setToolTip("Calcula as armadilhas em segundo plano com um Stockfish próprio")
        row.addWidget(self.enabled_cb)
        self.side_cb = QComboBox()
        self.side_cb.addItems(["Para mim (na minha vez)", "Do adversário (contra mim)"])
        self.side_cb.setCurrentIndex(1 if extra.get("traps_side") == SIDE_OPPONENT else 0)
        self.side_cb.setToolTip(
            "Quem arma a armadilha. 'Do adversário' mostra, na vez dele, os lances que podem pegar você — "
            "combine com o modelo 'Você' para usar os seus próprios lances registrados"
        )
        row.addWidget(self.side_cb, 1)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Quem responde:"))
        self.model_cb = QComboBox()
        for label, key in model_options():
            self.model_cb.addItem(label, key)
        wanted = extra.get("traps_model") or ("maia-1500" if 1500 in available_ratings() else MODEL_BOOK)
        self.model_cb.setCurrentIndex(max(0, self.model_cb.findData(wanted)))
        self.model_cb.setToolTip(
            "Modelo humano das respostas. Maia: redes treinadas com partidas de pessoas daquele rating "
            "no Lichess. Você: seus lances registrados pelo ARGUS misturados com Maia/livro. Livro: "
            "popularidade das linhas nomeadas (só na teoria). 'Só o observado': os lances que o ARGUS viu "
            "aquele jogador fazer (página Aprendizado). Se o modelo não conhece a posição, o "
            "motor estima as respostas (marcado no texto)."
        )
        row2.addWidget(self.model_cb, 1)
        lay.addLayout(row2)
        self.status = QLabel("")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setMinimumHeight(110)
        self.list.setMaximumHeight(240)
        self.list.setToolTip(
            "★ = armadilha: ≥ 25% de chance de uma resposta que perde 1,5 peão, ganho esperado ≥ 0,8 "
            "e o lance perde no máximo 0,5 para o melhor do motor. Clique para ver as setas."
        )
        self.list.currentRowChanged.connect(self._row_changed)
        lay.addWidget(self.list)
        self.enabled_cb.toggled.connect(self._config_changed)
        self.side_cb.currentIndexChanged.connect(self._config_changed)
        self.model_cb.currentIndexChanged.connect(self._config_changed)

    # ------------------------------------------------------------- configuração
    def model_key(self) -> str:
        return str(self.model_cb.currentData())

    def setter(self, my_color: chess.Color) -> chess.Color:
        """Cor de quem arma a armadilha."""
        return my_color if self.side_cb.currentIndex() == SIDE_MINE else not my_color

    def _config_changed(self, *_: object) -> None:
        self._extra["traps_enabled"] = self.enabled_cb.isChecked()
        self._extra["traps_side"] = self.side_cb.currentIndex()
        self._extra["traps_model"] = self.model_key()
        self.changed.emit()

    def _model(self, key: str) -> HumanModel:
        model = self._models.get(key)
        if model is None:
            if key.startswith("maia-"):
                model = MaiaModel(int(key.split("-")[1]))
            elif key.startswith(MODEL_OBSERVED):
                from argus.chess.observation import ObservedModel
                from argus.storage.observation_store import ObservationStore

                player = key[len(MODEL_OBSERVED) :]
                model = ObservedModel(ObservationStore().replies_of(player), player)
            elif key == MODEL_YOU:
                store = self._progress_store()
                if store is not None:
                    model = you_model(store.human_replies, rating=store.rating(YOU)[0])
                else:
                    model = you_model(lambda _b: [])
            else:
                model = BookModel()
            self._models[key] = model
        return model

    def _ensure_service(self) -> TrapService | None:
        if self._service is None and not self._engine_missing:
            engine = self._engine_factory()
            if engine is None:
                self._engine_missing = True
                return None
            self._service = TrapService(engine, self._bridge.done.emit, self._bridge.progress.emit)
            self._service.start()
        return self._service

    # --------------------------------------------------------------- posição
    def update_position(
        self, board: chess.Board, my_color: chess.Color, main_ready: bool, hide: bool = False
    ) -> None:
        """Chamado pelo Planejador a cada posição/análise nova (thread da interface)."""
        setter = self.setter(my_color)
        self._against_me = setter != my_color
        if not self.enabled_cb.isChecked():
            self._idle("Desligado — marque “Procurar” para calcular.")
            return
        if board.is_game_over():
            self._idle("")
            return
        if board.turn != setter:
            who = "na sua vez" if setter == my_color else "na vez do adversário"
            self._idle(f"Aparecem {who} ({_color_name(setter)}).")
            return
        if hide:
            self._idle("Escondido no Adivinhe o lance.")
            return
        key = f"{board.fen()}|{int(setter)}|{self.model_key()}"
        if key in self._results:
            self._cancel()
            self._results.move_to_end(key)
            if self._shown_key != key:
                self._show(key)
            return
        if not main_ready:
            self._idle("Aguardando a análise principal…")
            return
        if self._wanted == key:
            return  # já está calculando esta posição
        service = self._ensure_service()
        if service is None:
            self._idle("Stockfish não encontrado — as armadilhas precisam do motor.")
            return
        model = self._model(self.model_key())
        self._clear_list()
        self._wanted = key
        self.status.setText(f"Calculando com {model.name}…")
        service.submit(TrapRequest(key, board.copy(), model))

    def _cancel(self) -> None:
        if self._wanted is not None and self._service is not None:
            self._service.cancel()
        self._wanted = None

    def _idle(self, text: str) -> None:
        self._cancel()
        self._clear_list()
        self.status.setText(text)

    def _clear_list(self) -> None:
        had = self.selected is not None
        self._shown_key = None
        self.infos = []
        self.selected = None
        self.list.blockSignals(True)
        self.list.clear()
        self.list.blockSignals(False)
        if had:
            self.arrowsChanged.emit()

    # ------------------------------------------------------------- resultados
    def _on_progress(self, key: str, done: int, total: int) -> None:
        if key == self._wanted:
            self.status.setText(f"Calculando… {done}/{total} posições")

    def _on_done(self, key: str, infos: list[TrapInfo], cancelled: bool, error: str) -> None:
        if cancelled:
            return  # substituído por um pedido mais novo (ou posição mudou)
        if error:
            if key == self._wanted:
                self._wanted = None
                self.status.setText(f"Falha no cálculo: {error}")
            return
        board = chess.Board(key.split("|", 1)[0])
        self._results[key] = (board, infos)
        while len(self._results) > 32:
            self._results.popitem(last=False)
        if key == self._wanted:
            self._wanted = None
            self._show(key)

    def _show(self, key: str) -> None:
        board, infos = self._results[key]
        self._clear_list()
        self._shown_key = key
        self.infos = list(infos)
        traps = sum(1 for i in infos if i.is_trap)
        model = self._model(key.rsplit("|", 1)[1]).name
        if not infos:
            self.status.setText("Nenhum lance dentro de 0,8 peão do melhor para avaliar.")
            return
        note = " · respostas estimadas pelo motor em parte" if any(i.fallback for i in infos) else ""
        self.status.setText(f"{len(infos)} lance(s), {traps} armadilha(s) · quem responde: {model}{note}")
        for info in infos:
            head = (
                f"{'★ ' if info.is_trap else ''}{info.san} — erro provável {pct(info.p_error)} · "
                f"ganho esperado {pawns(info.gain_cp)} · contra a melhor defesa {pawns(info.engine_cp)}"
            )
            item = QListWidgetItem(f"{head}\n{explain(info, self._against_me)}")
            item.setToolTip(self._tooltip(board, info))
            if info.is_trap:
                item.setForeground(QBrush(QColor(TRAP_COLOR)))
            self.list.addItem(item)

    def _tooltip(self, board: chess.Board, info: TrapInfo) -> str:
        rows = [
            f"{r.san}: {pct(r.prob)} → {pawns(r.value_cp)}"
            + (f" (punição {r.punish_san})" if r.punish_san else "")
            + (" — erro" if r.is_error else "")
            for r in info.replies
        ]
        extra = " (cálculo parcial)" if info.partial else ""
        return (
            f"Respostas de {board.san(chess.Move.from_uci(info.move_uci))}{extra}:\n"
            + "\n".join(rows)
            + f"\nValor prático (risco 0,5): {pawns(info.practical_cp)} · "
            f"perde {pawns(info.own_loss_cp)} para o melhor lance"
        )

    # --------------------------------------------------------------- setas
    def _row_changed(self, row: int) -> None:
        self.selected = self.infos[row] if 0 <= row < len(self.infos) else None
        self.arrowsChanged.emit()

    def clear_selection(self) -> None:
        if self.selected is None:
            return
        self.list.blockSignals(True)
        self.list.setCurrentRow(-1)
        self.list.blockSignals(False)
        self.selected = None
        self.arrowsChanged.emit()

    def arrows(self) -> list[BoardArrow]:
        """Seta do lance-armadilha (destaque) e da resposta errada mais provável."""
        info = self.selected
        if info is None:
            return []
        mv = chess.Move.from_uci(info.move_uci)
        out = [BoardArrow(mv.from_square, mv.to_square, TRAP_COLOR, "★", emphasis=True)]
        lm = info.likely_mistake
        if lm is not None:
            rm = chess.Move.from_uci(lm.reply_uci)
            out.append(BoardArrow(rm.from_square, rm.to_square, MISTAKE_COLOR, pct(lm.prob), emphasis=False))
        return out

    @property
    def busy(self) -> bool:
        return self._wanted is not None

    def shutdown(self) -> None:
        if self._service is not None:
            self._service.stop()  # fecha o Stockfish do painel
            self._service = None
        for model in self._models.values():
            try:
                close_model(model)
            except Exception:
                log.debug("Falha ao fechar modelo humano", exc_info=True)
        self._models.clear()
