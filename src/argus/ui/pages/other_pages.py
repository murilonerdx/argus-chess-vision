"""Páginas Home, Motor, Histórico, Benchmarks e Configurações."""

from __future__ import annotations

import datetime as _dt
import json
import shutil
import threading
from pathlib import Path

import chess
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from argus.bootstrap import Services
from argus.chess.analysis import PROFILES
from argus.storage.settings import app_data_dir
from argus.storage.sqlite import SessionStore
from argus.ui.bindings import (
    ACTIONS,
    SETTINGS_KEY,
    Binding,
    effective_bindings,
    fixed_shortcuts,
    global_supported,
    normalize,
    problems,
    to_settings,
)
from argus.ui.components.common import EngineScore
from argus.ui.icons import icon


def _title(text: str, sub: str = "") -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 8)
    t = QLabel(text)
    t.setObjectName("Title")
    lay.addWidget(t)
    if sub:
        s = QLabel(sub)
        s.setObjectName("Subtitle")
        s.setWordWrap(True)
        lay.addWidget(s)
    return w


# ===================================================================== Home
class HomePage(QWidget):
    startAnalysis = Signal()
    openImage = Signal()
    importPgn = Signal()
    openLab = Signal()

    def __init__(self, services: Services, store: SessionStore | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        self.store = store
        root = QVBoxLayout(self)
        root.addWidget(
            _title(
                "ARGUS Chess Vision",
                "Agente visual local-first: observe um tabuleiro na tela, "
                "reconstrua a partida e consulte o Stockfish. Autoplay somente no laboratório local.",
            )
        )
        actions = QHBoxLayout()
        for text, ic, sig, primary in (
            ("Iniciar análise", "play", self.startAnalysis, True),
            ("Abrir imagem", "image", self.openImage, False),
            ("Importar PGN", "file", self.importPgn, False),
            ("Laboratório local", "sandbox", self.openLab, False),
        ):
            b = QPushButton(icon(ic, "#06201d" if primary else "#e6edf3", 22), text)
            b.setMinimumHeight(56)
            if primary:
                b.setObjectName("Primary")
            b.clicked.connect(sig)
            actions.addWidget(b)
        root.addLayout(actions)
        row = QHBoxLayout()
        health_box = QGroupBox("Saúde dos componentes")
        hl = QVBoxLayout(health_box)
        self.health = QLabel()
        self.health.setWordWrap(True)
        self.health.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        hl.addWidget(self.health)
        recheck = QPushButton("Verificar novamente")
        recheck.clicked.connect(self.refresh)
        hl.addWidget(recheck)
        hl.addStretch(1)
        row.addWidget(health_box, 1)
        sess_box = QGroupBox("Últimas sessões")
        sl = QVBoxLayout(sess_box)
        self.sessions = QListWidget()
        sl.addWidget(self.sessions)
        row.addWidget(sess_box, 1)
        root.addLayout(row, 1)
        flow = QLabel(
            "Fluxo de 60 s: Laboratório local → Ativar agente (Renderização interna ou Captura de tela) → "
            "acompanhe o Monitor: posição reconhecida, recomendação, execução local e confirmação visual. "
            "Emergência: botão PARAR (sempre visível) ou F12."
        )
        flow.setObjectName("Muted")
        flow.setWordWrap(True)
        root.addWidget(flow)
        self.refresh()

    def refresh(self) -> None:
        lines = []
        for h in self.services.health():
            mark = "<span style='color:#3fb950'>●</span>" if h.ok else "<span style='color:#f0564f'>●</span>"
            lines.append(f"{mark} <b>{h.component}</b>: {h.detail}")
        self.health.setText("<br>".join(lines))
        self.sessions.clear()
        if self.store is not None:
            for r in self.store.recent(10):
                when = _dt.datetime.fromtimestamp(r.started_at).strftime("%d/%m %H:%M")
                self.sessions.addItem(f"{when} · {r.mode} · {r.plies} meios-lances · {r.source}")


# =================================================================== Motor
class _Worker(QObject):
    done = Signal(object)


class EnginePage(QWidget):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        s = services.settings
        root = QVBoxLayout(self)
        root.addWidget(
            _title(
                "Motor",
                "Stockfish roda como processo separado via UCI. Perfis são sugestões: "
                "não garantem força nem latência.",
            )
        )
        box = QGroupBox("Configuração")
        f = QFormLayout(box)
        path_row = QHBoxLayout()
        self.path = QLineEdit(s.stockfish_path)
        self.path.setPlaceholderText("detecção automática (ARGUS_STOCKFISH, engines/, PATH)")
        path_row.addWidget(self.path, 1)
        browse = QPushButton("Procurar…")
        browse.clicked.connect(self._browse)
        path_row.addWidget(browse)
        f.addRow("Executável", path_row)
        self.detected = QLabel()
        self.detected.setObjectName("Muted")
        f.addRow("Detectado", self.detected)
        self.threads = QSpinBox()
        self.threads.setRange(1, 64)
        self.threads.setValue(s.engine_threads)
        f.addRow("Threads", self.threads)
        self.hash = QSpinBox()
        self.hash.setRange(16, 4096)
        self.hash.setValue(s.engine_hash_mb)
        f.addRow("Hash (MB)", self.hash)
        self.profile = QComboBox()
        self.profile.addItems(list(PROFILES))
        self.profile.setCurrentText(s.analysis_profile)
        f.addRow("Perfil", self.profile)
        self.multipv = QSpinBox()
        self.multipv.setRange(1, 8)
        self.multipv.setValue(s.multipv)
        f.addRow("MultiPV", self.multipv)
        self.profiles_lbl = QLabel(
            " · ".join(f"{p.name}: ~{p.time_s * 1000:.0f} ms" for p in PROFILES.values())
        )
        self.profiles_lbl.setObjectName("Muted")
        f.addRow("", self.profiles_lbl)
        btns = QHBoxLayout()
        save = QPushButton("Salvar")
        save.setObjectName("Primary")
        save.clicked.connect(self._save)
        btns.addWidget(save)
        test = QPushButton("Testar (posição inicial)")
        test.clicked.connect(self._test)
        btns.addWidget(test)
        f.addRow(btns)
        root.addWidget(box)
        self.preview = EngineScore()
        prev_box = QGroupBox("Pré-visualização da avaliação")
        QVBoxLayout(prev_box).addWidget(self.preview)
        root.addWidget(prev_box)
        root.addStretch(1)
        self._worker = _Worker()
        self._worker.done.connect(self._test_done)
        self._refresh_detected()

    def _refresh_detected(self) -> None:
        p = self.services.stockfish_path()
        self.detected.setText(str(p) if p else "não encontrado")

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Executável do Stockfish")
        if path:
            self.path.setText(path)

    def _save(self) -> None:
        s = self.services.settings
        s.stockfish_path = self.path.text().strip()
        s.engine_threads = self.threads.value()
        s.engine_hash_mb = self.hash.value()
        s.analysis_profile = self.profile.currentText()
        s.multipv = self.multipv.value()
        self.services.save()
        self._refresh_detected()

    def _test(self) -> None:
        self._save()
        self.preview.clear("testando…")

        def run() -> None:
            eng = self.services.make_engine()
            if eng is None:
                self._worker.done.emit("Stockfish não encontrado")
                return
            try:
                with eng:
                    self._worker.done.emit(eng.analyse(chess.Board(), "teste", self.services.profile()))
            except Exception as exc:
                self._worker.done.emit(f"{type(exc).__name__}: {exc}")

        threading.Thread(target=run, daemon=True).start()

    def _test_done(self, result: object) -> None:
        if isinstance(result, str):
            self.preview.clear(result)
        else:
            self.preview.set_analysis(result)  # type: ignore[arg-type]


# =============================================================== Histórico
class HistoryPage(QWidget):
    def __init__(self, store: SessionStore | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.store = store
        root = QVBoxLayout(self)
        root.addWidget(
            _title("Histórico", "Sessões salvas localmente (SQLite). Nenhuma imagem é armazenada aqui.")
        )
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._show)
        root.addWidget(self.list, 1)
        self.pgn = QPlainTextEdit()
        self.pgn.setObjectName("Mono")
        self.pgn.setReadOnly(True)
        root.addWidget(self.pgn, 1)
        row = QHBoxLayout()
        exp = QPushButton("Exportar PGN…")
        exp.clicked.connect(self._export)
        row.addWidget(exp)
        clear = QPushButton("Apagar histórico")
        clear.clicked.connect(self._clear)
        row.addWidget(clear)
        row.addStretch(1)
        root.addLayout(row)
        self._records: list = []
        self.refresh()

    def refresh(self) -> None:
        self.list.clear()
        self._records = self.store.recent(100) if self.store else []
        for r in self._records:
            when = _dt.datetime.fromtimestamp(r.started_at).strftime("%d/%m/%Y %H:%M")
            self.list.addItem(
                f"{when} · {r.mode} · {r.plies} meios-lances · incidentes {sum(r.incidents.values())}"
            )

    def _show(self, row: int) -> None:
        if 0 <= row < len(self._records):
            r = self._records[row]
            self.pgn.setPlainText(
                r.pgn
                + "\n\n"
                + json.dumps(
                    {"incidents": r.incidents, "metrics": r.metrics, "source": r.source},
                    indent=2,
                    ensure_ascii=False,
                )
            )

    def _export(self) -> None:
        row = self.list.currentRow()
        if 0 <= row < len(self._records):
            path, _ = QFileDialog.getSaveFileName(
                self, "Exportar PGN", f"{self._records[row].id}.pgn", "PGN (*.pgn)"
            )
            if path:
                Path(path).write_text(self._records[row].pgn + "\n", encoding="utf-8")

    def _clear(self) -> None:
        if self.store:
            self.store.clear()
        self.refresh()
        self.pgn.clear()


# ============================================================== Benchmarks
class BenchmarkPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.addWidget(
            _title("Benchmarks", "Medições reais nesta máquina (CPU). Resultados exportados em JSON/CSV.")
        )
        row = QHBoxLayout()
        self.boards = QSpinBox()
        self.boards.setRange(4, 1000)
        self.boards.setValue(20)
        row.addWidget(QLabel("Tabuleiros por caso"))
        row.addWidget(self.boards)
        self.run_rec = QPushButton("Reconhecimento (CNN vs templates)")
        self.run_rec.clicked.connect(lambda: self._run("recognition"))
        row.addWidget(self.run_rec)
        self.run_eng = QPushButton("Motor")
        self.run_eng.clicked.connect(lambda: self._run("engine"))
        row.addWidget(self.run_eng)
        self.run_cap = QPushButton("Captura")
        self.run_cap.clicked.connect(lambda: self._run("capture"))
        row.addWidget(self.run_cap)
        row.addStretch(1)
        root.addLayout(row)
        self.table = QTableWidget(0, 0)
        root.addWidget(self.table, 1)
        self.status = QLabel("")
        self.status.setObjectName("Muted")
        root.addWidget(self.status)
        self._worker = _Worker()
        self._worker.done.connect(self._done)

    def _run(self, suite: str) -> None:
        self.status.setText(f"Executando {suite}… (a UI continua responsiva)")
        n = self.boards.value()

        def work() -> None:
            from argus.observability import benchmarks as bm

            try:
                if suite == "recognition":
                    rows = [c.row() for c in bm.bench_recognition(n)]
                elif suite == "engine":
                    rows = bm.bench_engine()
                else:
                    rows = [bm.bench_capture("auto", w, w) for w in (320, 640)]
                out = app_data_dir() / "benchmarks" / f"{suite}-{_dt.datetime.now():%Y%m%d-%H%M%S}"
                bm.write_report(
                    out,
                    {
                        "environment": bm.environment_info(),
                        suite: rows,
                        "recognition": rows if suite == "recognition" else [],
                    },
                )
                self._worker.done.emit((rows, str(out)))
            except Exception as exc:
                self._worker.done.emit(([], f"falhou: {type(exc).__name__}: {exc}"))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, payload: object) -> None:
        assert isinstance(payload, tuple)
        rows: list[dict] = payload[0]
        where: str = payload[1]
        self.status.setText(f"Concluído · relatório: {where}")
        if not rows:
            return
        cols = list(rows[0])
        self.table.setColumnCount(len(cols))
        self.table.setHorizontalHeaderLabels(cols)
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            for j, c in enumerate(cols):
                self.table.setItem(i, j, QTableWidgetItem(str(r.get(c, ""))))
        self.table.resizeColumnsToContents()


# =========================================================== Configurações
class SettingsPage(QWidget):
    changed = Signal()

    def __init__(
        self, services: Services, parent: QWidget | None = None, fixed_keys: dict[str, str] | None = None
    ) -> None:
        super().__init__(parent)
        self.services = services
        self.fixed_keys = fixed_keys if fixed_keys is not None else fixed_shortcuts(9)
        s = services.settings
        root = QVBoxLayout(self)
        root.addWidget(_title("Configurações"))
        cap = QGroupBox("Captura")
        f = QFormLayout(cap)
        self.backend = QComboBox()
        self.backend.addItems(["auto", "dxcam", "mss"])
        self.backend.setCurrentText(s.capture_backend)
        f.addRow("Backend", self.backend)
        self.fps = QDoubleSpinBox()
        self.fps.setRange(1, 60)
        self.fps.setValue(s.target_fps)
        f.addRow("FPS alvo", self.fps)
        self.stable = QSpinBox()
        self.stable.setRange(1, 10)
        self.stable.setValue(s.stable_frames)
        f.addRow("Frames estáveis antes de reconhecer", self.stable)
        self.onnx_threads = QSpinBox()
        self.onnx_threads.setRange(1, 16)
        self.onnx_threads.setValue(s.onnx_threads)
        f.addRow("Threads ONNX (CPU)", self.onnx_threads)
        root.addWidget(cap)
        safety = QGroupBox("Segurança e privacidade")
        g = QFormLayout(safety)
        self.hotkey_on = QCheckBox("Habilitar atalho GLOBAL de emergência (somente Windows)")
        self.hotkey_on.setChecked(s.emergency_hotkey_enabled)
        g.addRow(self.hotkey_on)
        self.hotkey = QLineEdit(s.emergency_hotkey)
        g.addRow("Combinação", self.hotkey)
        self.record = QCheckBox("Gravar frames estáveis das sessões (opt-in, local)")
        self.record.setChecked(s.record_frames)
        g.addRow(self.record)
        self.sounds = QCheckBox("Sons de lance, xeque e fim de partida (Windows)")
        self.sounds.setChecked(s.sounds_enabled)
        g.addRow(self.sounds)
        wipe = QPushButton("Apagar gravações agora")
        wipe.clicked.connect(self._wipe)
        g.addRow(wipe)
        self.theme = QComboBox()
        self.theme.addItems(["dark", "light"])
        self.theme.setCurrentText(s.theme)
        g.addRow("Tema", self.theme)
        logs = QLabel(f"Dados locais: {app_data_dir()}")
        logs.setObjectName("Muted")
        logs.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        g.addRow(logs)
        root.addWidget(safety)
        auto = QGroupBox("Vigia e salvamento automático")
        af = QFormLayout(auto)
        self.watch_interval = QDoubleSpinBox()
        self.watch_interval.setRange(1.0, 60.0)
        self.watch_interval.setSuffix(" s")
        self.watch_interval.setValue(float(s.extra.get("watch_interval_s", 3.0)))
        self.watch_interval.setToolTip("Modo vigia (Monitor): intervalo entre varreduras da tela")
        af.addRow("Intervalo do modo vigia", self.watch_interval)
        self.autosave = QCheckBox("Salvar o PGN do Monitor automaticamente (fim de partida ou ao parar)")
        self.autosave.setChecked(bool(s.extra.get("autosave_pgn", True)))
        af.addRow(self.autosave)
        pgn_dir = QLabel(f"Pasta: {app_data_dir() / 'pgn'}")
        pgn_dir.setObjectName("Muted")
        pgn_dir.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        af.addRow(pgn_dir)
        root.addWidget(auto)
        root.addWidget(self._build_keys())
        save = QPushButton("Salvar")
        save.setObjectName("Primary")
        save.clicked.connect(self._save)
        root.addWidget(save, 0, Qt.AlignmentFlag.AlignLeft)
        self.msg = QLabel("")
        root.addWidget(self.msg)
        root.addStretch(1)

    # ------------------------------------------------------------ atalhos
    def _build_keys(self) -> QGroupBox:
        box = QGroupBox("Atalhos")
        lay = QVBoxLayout(box)
        hint = QLabel(
            "Clique no campo e pressione a combinação (Ctrl/Alt + tecla; F1–F12 valem sozinhas). Fixos: "
            "PARAR (F12, Ctrl+Shift+X, Ctrl+.) e Ctrl+1…9 (páginas). “Global” funciona com o ARGUS em "
            "segundo plano — só no Windows — e só dispara ações do próprio ARGUS."
        )
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.keys_table = QTableWidget(len(ACTIONS), 3)
        self.keys_table.setHorizontalHeaderLabels(["Ação", "Atalho", "Global (Windows)"])
        self.keys_table.verticalHeader().setVisible(False)
        self.keys_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.keys_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.keys_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.key_edits: dict[str, QKeySequenceEdit] = {}
        self.key_globals: dict[str, QCheckBox] = {}
        for row, a in enumerate(ACTIONS):
            self.keys_table.setItem(row, 0, QTableWidgetItem(a.label))
            edit = QKeySequenceEdit()
            edit.setMaximumSequenceLength(1)
            edit.setClearButtonEnabled(True)
            edit.setMinimumWidth(170)
            edit.keySequenceChanged.connect(lambda _ks: self._check_keys())
            self.keys_table.setCellWidget(row, 1, edit)
            cb = QCheckBox("global")
            cb.setEnabled(a.can_be_global)
            cb.setToolTip(
                "Funciona mesmo com outra janela em foco (RegisterHotKey, só Windows)"
                if a.can_be_global
                else "Esta ação só faz sentido com o ARGUS em foco"
            )
            cb.toggled.connect(lambda _on: self._check_keys())
            self.keys_table.setCellWidget(row, 2, cb)
            self.key_edits[a.id] = edit
            self.key_globals[a.id] = cb
        self.keys_table.setMinimumHeight(36 + 32 * len(ACTIONS))
        lay.addWidget(self.keys_table)
        self.keys_warn = QLabel("")
        self.keys_warn.setWordWrap(True)
        self.keys_warn.setStyleSheet("color: #f0883e;")
        lay.addWidget(self.keys_warn)
        row_btns = QHBoxLayout()
        apply_btn = QPushButton(icon("keyboard"), "Aplicar atalhos")
        apply_btn.clicked.connect(self.apply_keys)
        row_btns.addWidget(apply_btn)
        self.restore_keys_btn = QPushButton("Restaurar padrões")
        self.restore_keys_btn.clicked.connect(self.restore_default_keys)
        row_btns.addWidget(self.restore_keys_btn)
        row_btns.addStretch(1)
        lay.addLayout(row_btns)
        self.load_keys()
        return box

    def load_keys(self) -> None:
        self._set_key_widgets(effective_bindings(self.services.settings.extra))

    def _set_key_widgets(self, bindings: dict[str, Binding]) -> None:
        for a in ACTIONS:
            b = bindings.get(a.id, Binding(a.default))
            edit, cb = self.key_edits[a.id], self.key_globals[a.id]
            edit.blockSignals(True)
            edit.setKeySequence(QKeySequence.fromString(b.seq, QKeySequence.SequenceFormat.PortableText))
            edit.blockSignals(False)
            cb.blockSignals(True)
            cb.setChecked(b.is_global and a.can_be_global)
            cb.blockSignals(False)
        self._check_keys()

    def key_bindings(self) -> dict[str, Binding]:
        out: dict[str, Binding] = {}
        for a in ACTIONS:
            raw = self.key_edits[a.id].keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            norm = normalize(raw)
            out[a.id] = Binding(norm if norm is not None else raw, self.key_globals[a.id].isChecked())
        return out

    def _check_keys(self) -> list[str]:
        """Valida a tabela ao vivo: inválidos, conflitos (entre ações e com os fixos), global impossível."""
        bindings = self.key_bindings()
        found = problems(bindings, self.fixed_keys)
        msgs = [p.message for p in found]
        bad = {p.action_id for p in found}
        for a in ACTIONS:
            b = bindings[a.id]
            if b.is_global and b.seq and not global_supported(b.seq):
                msgs.append(f"“{a.label}”: {b.seq} não pode ser atalho global")
                bad.add(a.id)
        for a in ACTIONS:
            self.key_edits[a.id].setStyleSheet("border: 1px solid #f0564f;" if a.id in bad else "")
        self.keys_warn.setText("⚠ " + " · ".join(msgs) if msgs else "")
        return msgs

    def _store_keys(self) -> None:
        self.services.settings.extra[SETTINGS_KEY] = to_settings(self.key_bindings())

    def apply_keys(self) -> None:
        """Salva os atalhos e os aplica na hora (um atalho em conflito fica desativado, com aviso)."""
        msgs = self._check_keys()
        self._store_keys()
        self.services.save()
        self.msg.setText("Atalhos aplicados." + (f" {len(msgs)} aviso(s) acima." if msgs else ""))
        self.changed.emit()

    def restore_default_keys(self) -> None:
        self._set_key_widgets({a.id: Binding(a.default) for a in ACTIONS})
        self.apply_keys()

    def _wipe(self) -> None:
        folder = app_data_dir() / "recordings"
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)
        self.msg.setText("Gravações apagadas.")

    def _save(self) -> None:
        s = self.services.settings
        s.capture_backend = self.backend.currentText()
        s.target_fps = self.fps.value()
        s.stable_frames = self.stable.value()
        s.onnx_threads = self.onnx_threads.value()
        s.emergency_hotkey_enabled = self.hotkey_on.isChecked()
        s.emergency_hotkey = self.hotkey.text().strip() or "Ctrl+Alt+F12"
        s.record_frames = self.record.isChecked()
        s.sounds_enabled = self.sounds.isChecked()
        s.theme = self.theme.currentText()
        s.extra["watch_interval_s"] = self.watch_interval.value()
        s.extra["autosave_pgn"] = self.autosave.isChecked()
        self._check_keys()
        self._store_keys()
        self.services.save()
        self.msg.setText("Salvo. Algumas opções valem a partir da próxima sessão.")
        self.changed.emit()
