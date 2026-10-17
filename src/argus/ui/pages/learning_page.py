"""Aprendizado: o que o ARGUS aprendeu observando VOCÊ e os seus adversários jogarem.

Cada jogador observado (Monitor, Laboratório, PGN importado) tem: força estimada, erros por fase,
gostos (tipos de lance que prefere ou evita, ajustados por máxima verossimilhança), o repertório
de aberturas observado e o quanto o espelho acerta os lances dele. "Jogar contra o espelho" leva
para o Laboratório com um bot que joga como aquele jogador.

Fair play: o espelho de um adversário serve para treinar no Laboratório (como estudar as partidas
dele); nada disso é mostrado no Monitor durante uma partida.
"""

from __future__ import annotations

import logging
from pathlib import Path

import chess.pgn
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from argus.chess.move_tags import Tag
from argus.chess.observation import CV_MIN_DECISIONS, YOU, ObservedProfile, mirror_key
from argus.storage.observation_store import ObservationStore, PlayerSummary
from argus.storage.settings import Settings
from argus.ui.study_service import StudyService, study_service

log = logging.getLogger(__name__)

PHASES = ("abertura", "meio-jogo", "final")


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _bar(value: float, limit: float = 100.0) -> str:
    """Barra de texto centrada em zero (◀ evita · prefere ▶)."""
    n = min(10, round(abs(value) / limit * 10))
    return (
        ("◀" * n).rjust(10, "·") + "│" + "·" * 10 if value < 0 else "·" * 10 + "│" + ("▶" * n).ljust(10, "·")
    )


def _style_caveat(prof: ObservedProfile) -> str:
    if prof.style_prior > 0:
        return "."
    if prof.decisions < CV_MIN_DECISIONS:
        return f" (poucos lances para avaliar o estilo: a partir de {CV_MIN_DECISIONS})."
    return " (validação cruzada: sem estilo confiável)."


def profile_lines(prof: ObservedProfile) -> dict[str, str]:
    """Textos do cartão do perfil (também usados nos testes)."""
    phase = " · ".join(f"{p}: {prof.phase_acpl[p]:.0f}" for p in PHASES if p in prof.phase_acpl)
    likes = prof.shown_bonus()
    style = (
        "\n".join(
            f"{_bar(v)}  {'Prefere' if v > 0 else 'Evita'} {Tag(t).value} ({v:+.0f} cp)" for t, v in likes
        )
        if likes
        else "Ainda sem gostos claros (precisa de mais partidas ou o jogador é equilibrado)."
    )
    diffs = sorted(
        ((t, mine, best) for t, (mine, best) in prof.tag_rates.items() if mine + best > 0.02),
        key=lambda x: -abs(x[1] - x[2]),
    )[:5]
    rates = "\n".join(
        f"{t}: {_pct(mine)} dos lances (melhor do motor: {_pct(best)})" for t, mine, best in diffs
    )
    return {
        "level": f"{prof.level_text} · rating local ≈ {prof.rating:.0f}",
        "errors": (
            f"Perda média {prof.acpl:.0f} cp por lance · erros graves {_pct(prof.blunder_rate)} · "
            f"igual ao motor {_pct(prof.engine_match)}"
            + (f"\nPor fase (perda média): {phase}" if phase else "")
        ),
        "style": style,
        "rates": rates,
        "fit": (
            f"O espelho dá o lance jogado como 1º palpite em {_pct(prof.top1)} das vezes "
            f"(probabilidade média {_pct(prof.mean_p)}); o estilo explica "
            f"{prof.style_gain:+.3f} nats/lance a mais que só a força, nos lances estudados"
            + _style_caveat(prof)
        ),
        "data": f"{prof.games} partida(s) estudada(s), {prof.decisions} lances",
    }


class LearningPage(QWidget):
    playAgainst = Signal(str)  # chave da personalidade espelho (espelho:<jogador>)

    def __init__(
        self, settings: Settings, store: ObservationStore | None = None, service: StudyService | None = None
    ) -> None:
        super().__init__()
        self.settings = settings
        self.store = store or ObservationStore()
        self.service = service or study_service(settings)
        self.service.progress.connect(self._on_progress)
        self.service.finished.connect(self._on_finished)
        self.service.failed.connect(self._on_failed)
        self.service.busyChanged.connect(self._on_busy)
        self.service.imported.connect(self._on_imported)
        self._summaries: list[PlayerSummary] = []

        root = QVBoxLayout(self)
        title = QLabel("Aprendizado por observação")
        title.setObjectName("Title")
        root.addWidget(title)
        intro = QLabel(
            "O ARGUS aprende vendo VOCÊ e os seus adversários jogarem (Monitor, Laboratório e PGNs que "
            "você importar): estima a força, os erros e os gostos de cada um e guarda o repertório "
            "observado. Com isso cria um espelho — um bot que joga como aquela pessoa — para você treinar "
            "no Laboratório. Nada disso aparece no Monitor durante uma partida."
        )
        intro.setWordWrap(True)
        intro.setObjectName("Muted")
        root.addWidget(intro)

        opts = QHBoxLayout()
        extra = settings.extra
        self.learn_cb = QCheckBox("Aprender com as partidas")
        self.learn_cb.setChecked(bool(extra.get("observe_learn", True)))
        self.learn_cb.toggled.connect(lambda on: extra.__setitem__("observe_learn", on))
        opts.addWidget(self.learn_cb)
        self.auto_cb = QCheckBox("Estudar sozinho ao fim de cada partida")
        self.auto_cb.setChecked(bool(extra.get("observe_auto_study", True)))
        self.auto_cb.toggled.connect(lambda on: extra.__setitem__("observe_auto_study", on))
        opts.addWidget(self.auto_cb)
        self.only_cb = QCheckBox("Bots usam só o que observaram")
        self.only_cb.setChecked(bool(extra.get("observed_only", False)))
        self.only_cb.setToolTip(
            "Laboratório sem nada de repositórios: o livro de aberturas dos bots vira o das partidas "
            "observadas e o Armadilheiro prevê os SEUS lances observados (em vez da rede Maia)."
        )
        self.only_cb.toggled.connect(lambda on: extra.__setitem__("observed_only", on))
        opts.addWidget(self.only_cb)
        opts.addStretch(1)
        root.addLayout(opts)

        body = QHBoxLayout()
        root.addLayout(body, 1)
        left = QVBoxLayout()
        body.addLayout(left, 2)
        self.players = QListWidget()
        self.players.setMinimumWidth(240)
        self.players.currentRowChanged.connect(lambda _r: self._show_current())
        left.addWidget(self.players, 1)
        row = QHBoxLayout()
        self.study_btn = QPushButton("Estudar pendentes")
        self.study_btn.setToolTip(
            "Analisa com o Stockfish as partidas ainda não estudadas e reajusta os perfis"
        )
        self.study_btn.clicked.connect(self.study)
        row.addWidget(self.study_btn)
        self.stop_btn = QPushButton("Parar")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.service.stop)
        row.addWidget(self.stop_btn)
        left.addLayout(row)
        self.import_btn = QPushButton("Importar partidas (PGN)…")
        self.import_btn.setToolTip(
            "Partidas de um jogador (ex.: exportadas do seu histórico); você escolhe quem observar"
        )
        self.import_btn.clicked.connect(self._import_dialog)
        left.addWidget(self.import_btn)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        left.addWidget(self.progress)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setObjectName("Muted")
        left.addWidget(self.status)

        card = QFrame()
        card.setObjectName("Card")
        body.addWidget(card, 5)
        grid = QGridLayout(card)
        self.name_lbl = QLabel("")
        self.name_lbl.setObjectName("Title")
        grid.addWidget(self.name_lbl, 0, 0, 1, 2)
        self.fields: dict[str, QLabel] = {}
        for r, (key, caption) in enumerate(
            [
                ("level", "Força estimada"),
                ("errors", "Erros"),
                ("style", "Gostos aprendidos"),
                ("rates", "Tipos de lance"),
                ("fit", "Quão bem o espelho imita"),
                ("repertoire", "Repertório observado"),
                ("data", "Dados"),
            ],
            start=1,
        ):
            cap = QLabel(caption)
            cap.setObjectName("Muted")
            cap.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            grid.addWidget(cap, r, 0)
            val = QLabel("")
            val.setWordWrap(True)
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            if key == "style":
                val.setStyleSheet("font-family: monospace;")
            grid.addWidget(val, r, 1)
            self.fields[key] = val
        grid.setColumnStretch(1, 1)
        actions = QHBoxLayout()
        self.play_btn = QPushButton("Jogar contra o espelho no Laboratório")
        self.play_btn.clicked.connect(self._play_mirror)
        actions.addWidget(self.play_btn)
        self.refit_btn = QPushButton("Reajustar")
        self.refit_btn.setToolTip("Refaz o ajuste com as decisões já estudadas (sem motor)")
        self.refit_btn.clicked.connect(self._refit_current)
        actions.addWidget(self.refit_btn)
        self.delete_btn = QPushButton("Apagar jogador")
        self.delete_btn.clicked.connect(self._delete_current)
        actions.addWidget(self.delete_btn)
        actions.addStretch(1)
        grid.addLayout(actions, 9, 0, 1, 2)
        grid.setRowStretch(10, 1)
        self.refresh()

    # ------------------------------------------------------------------ dados
    def refresh(self) -> None:
        current = self.current_player()
        try:
            self._summaries = self.store.players()
        except Exception as exc:
            log.exception("Falha ao ler o aprendizado")
            self.status.setText(f"Não foi possível ler os dados: {exc}")
            self._summaries = []
        self.players.blockSignals(True)
        self.players.clear()
        for s in self._summaries:
            lvl = f" · força {s.profile.strength}" if s.profile is not None else ""
            pend = f" · {s.pending} a estudar" if s.pending else ""
            item = QListWidgetItem(f"{s.player}\n{s.games} partida(s){lvl}{pend}")
            item.setData(Qt.ItemDataRole.UserRole, s.player)
            self.players.addItem(item)
        self.players.blockSignals(False)
        names = [s.player for s in self._summaries]
        row = names.index(current) if current in names else (0 if names else -1)
        self.players.setCurrentRow(row)
        pending = sum(s.pending for s in self._summaries)
        if not self.service.running:
            if pending:
                self.status.setText(f"{pending} partida(s) esperando estudo.")
            elif self._summaries:
                self.status.setText("Tudo estudado.")
            else:
                self.status.setText(
                    "Nenhuma partida observada ainda: use o Monitor, o Laboratório ou importe um PGN."
                )
        self.study_btn.setEnabled(pending > 0 and not self.service.running)
        self._show_current()

    def current_player(self) -> str | None:
        item = self.players.currentItem() if hasattr(self, "players") else None
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None

    def _summary(self, player: str | None) -> PlayerSummary | None:
        return next((s for s in self._summaries if s.player == player), None)

    def _show_current(self) -> None:
        s = self._summary(self.current_player())
        has_profile = s is not None and s.profile is not None
        self.play_btn.setEnabled(has_profile)
        idle = not self.service.running  # nada de reajustar/apagar com o estudo rodando
        self.refit_btn.setEnabled(idle and s is not None and s.decisions > 0)
        self.delete_btn.setEnabled(idle and s is not None)
        if s is None:
            self.name_lbl.setText("")
            for lbl in self.fields.values():
                lbl.setText("")
            return
        who = "você" if s.player == YOU else s.player
        self.name_lbl.setText(s.player)
        if s.profile is None:
            need = (
                "estude as partidas pendentes"
                if s.pending
                else "observe mais partidas (mínimo ~12 lances estudados)"
            )
            for lbl in self.fields.values():
                lbl.setText("")
            self.fields["level"].setText(f"Ainda sem perfil de {who}: {need}.")
        else:
            for key, text in profile_lines(s.profile).items():
                self.fields[key].setText(text)
        try:
            rep = self.store.repertoire(s.player)
        except Exception:
            rep = []
        self.fields["repertoire"].setText("\n".join(f"{line}  ({n}×)" for line, n in rep[:5]) or "—")
        self.fields["data"].setText(
            (self.fields["data"].text() + " · " if s.profile else "")
            + f"{s.games} partida(s) observada(s), {s.positions} posição(ões) no repertório, {s.pending} a estudar"
        )

    # ------------------------------------------------------------------ ações
    def study(self, player: str | None = None) -> bool:
        started = self.service.start(player)
        if started:
            self.status.setText("Estudando as partidas com o Stockfish…")
        return started

    def _on_progress(self, done: int, total: int, player: str) -> None:
        self.progress.setVisible(True)
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(done)
        if player:
            self.status.setText(f"Estudando {done + 1}/{total}: {player}")

    def _on_finished(self, profiles: object) -> None:
        names = [p.player for p in profiles] if isinstance(profiles, list) else []
        self.refresh()  # antes do texto: o resultado não pode ser sobrescrito pelo resumo da lista
        self.status.setText(
            "Perfis atualizados: " + ", ".join(names)
            if names
            else "Estudo concluído (sem perfis novos ainda)."
        )

    def _on_failed(self, msg: str) -> None:
        self.status.setText(f"O estudo falhou: {msg}")

    def _on_busy(self, busy: bool) -> None:
        self.stop_btn.setEnabled(busy)
        self.study_btn.setEnabled(not busy and sum(s.pending for s in self._summaries) > 0)
        self.import_btn.setEnabled(not busy)
        self.progress.setVisible(busy)
        if busy:
            self.refit_btn.setEnabled(False)
            self.delete_btn.setEnabled(False)
        else:
            self._show_current()  # reabilita Reajustar/Apagar conforme o jogador escolhido

    def import_pgn_text(self, text: str, player: str) -> tuple[int, int]:
        """Importação síncrona (testes e PGNs pequenos); o diálogo usa ``import_pgn_async``."""
        added, skipped = self.store.import_pgn(text, player)
        self._on_imported(added, skipped, player)
        return added, skipped

    def import_pgn_async(self, text: str, player: str) -> bool:
        started = self.service.import_pgn(text, player)
        if started:
            self.status.setText(f"Importando as partidas de {player}…")
        return started

    def _on_imported(self, added: int, skipped: int, player: str) -> None:
        self.refresh()
        self.status.setText(f"{added} partida(s) de {player} importada(s); {skipped} ignorada(s).")
        if added and self.settings.extra.get("observe_auto_study", True):
            self.study()

    def _import_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Partidas para observar", "", "PGN (*.pgn);;Todos os arquivos (*)"
        )
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self.status.setText(f"Não foi possível ler o arquivo: {exc}")
            return
        names = _player_names(text)
        if not names:
            self.status.setText("Nenhuma partida com nomes de jogadores (cabeçalhos White/Black) no arquivo.")
            return
        name, ok = QInputDialog.getItem(self, "Quem observar?", "Aprender os lances de:", names, 0, True)
        if ok and name.strip() and not self.import_pgn_async(text, name.strip()):
            self.status.setText("Espere o estudo em andamento terminar para importar.")

    def _play_mirror(self) -> None:
        player = self.current_player()
        if player is not None:
            self.playAgainst.emit(mirror_key(player))

    def _refit_current(self) -> None:
        player = self.current_player()
        if player is not None and self.service.refit(player):
            self.status.setText(f"Reajustando o perfil de {player}…")

    def _delete_current(self) -> None:
        player = self.current_player()
        if player is None:
            return
        answer = QMessageBox.question(self, "Apagar jogador", f"Apagar tudo o que foi aprendido de {player}?")
        if answer == QMessageBox.StandardButton.Yes:
            self.store.delete_player(player)
            self.refresh()

    def shutdown(self) -> None:
        """Fecha o app: interrompe o estudo (a partida pela metade volta a ficar pendente)."""
        self.service.stop()
        self.service.wait(5.0)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()


def _player_names(text: str, limit: int = 2000) -> list[str]:
    """Nomes que aparecem como White/Black, do mais frequente ao menos."""
    import io

    counts: dict[str, int] = {}
    stream = io.StringIO(text)
    for _ in range(limit):
        headers = chess.pgn.read_headers(stream)
        if headers is None:
            break
        for key in ("White", "Black"):
            name = headers.get(key, "").strip()
            if name and name != "?":
                counts[name] = counts.get(name, 0) + 1
    return sorted(counts, key=lambda n: (-counts[n], n.lower()))
