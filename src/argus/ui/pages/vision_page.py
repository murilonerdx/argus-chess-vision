"""Estúdio de visão: imagem e grade lado a lado, predições/confiança/top-2 por casa, patches de
baixa confiança, correção manual, comparação de backends e salvamento voluntário de exemplos."""

from __future__ import annotations

import json
import time

import chess
import cv2
import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from argus.bootstrap import Services
from argus.chess.fen import labels_to_placement, placement_problems
from argus.domain.types import PIECE_LABELS, SQUARE_NAMES, BoardObservation, Orientation
from argus.storage.settings import app_data_dir
from argus.ui.components.chess_board_widget import ChessBoardWidget
from argus.ui.components.common import RegionPreview
from argus.ui.icons import icon
from argus.vision.grid import TILE_PX, extract_tiles, reorder_image_to_canonical, rgb_to_gray
from argus.vision.recognizer import BoardRecognizer
from argus.vision.templates import TemplateMatchClassifier

PIECE_NAMES = {
    "1": "vazia", "K": "Rei branco", "Q": "Dama branca", "R": "Torre branca", "B": "Bispo branco",
    "N": "Cavalo branco", "P": "Peão branco", "k": "Rei preto", "q": "Dama preta", "r": "Torre preta",
    "b": "Bispo preto", "n": "Cavalo preto", "p": "Peão preto",
}  # fmt: skip


class VisionPage(QWidget):
    useAsInitial = Signal(str, object)  # placement, orientation

    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.services = services
        self.templates = TemplateMatchClassifier()
        self.image: np.ndarray | None = None
        self.obs: BoardObservation | None = None
        self.labels: list[str] = ["1"] * 64  # rótulos atuais (com correções), ordem a1..h8
        root = QVBoxLayout(self)
        head = QHBoxLayout()
        title = QLabel("Estúdio de visão")
        title.setObjectName("Title")
        head.addWidget(title)
        head.addStretch(1)
        open_btn = QPushButton(icon("image"), "Abrir imagem…")
        open_btn.clicked.connect(self.open_image_dialog)
        head.addWidget(open_btn)
        self.backend = QComboBox()
        self.backend.addItems(["CNN ONNX (fenshot v2)", "Templates (calibrados)"])
        self.backend.currentIndexChanged.connect(lambda _i: self.recognize())
        head.addWidget(self.backend)
        self.orient = QComboBox()
        self.orient.addItems(["Orientação automática", "Brancas embaixo", "Pretas embaixo"])
        self.orient.currentIndexChanged.connect(lambda _i: self.recognize())
        head.addWidget(self.orient)
        root.addLayout(head)

        grid = QGridLayout()
        root.addLayout(grid, 1)
        img_box = QGroupBox("Imagem + grade detectada")
        il = QVBoxLayout(img_box)
        self.preview = RegionPreview()
        il.addWidget(self.preview, 1)
        il.addWidget(QLabel("Casas de menor confiança"))
        self.patches = QHBoxLayout()
        il.addLayout(self.patches)
        grid.addWidget(img_box, 0, 0)

        board_box = QGroupBox("Predição (clique numa casa para corrigir)")
        bl = QVBoxLayout(board_box)
        self.board = ChessBoardWidget()
        self.board.show_confidence = True
        self.board.squareClicked.connect(self._edit_square)
        bl.addWidget(self.board, 1)
        self.summary = QLabel("Abra uma imagem ou use um frame capturado.")
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bl.addWidget(self.summary)
        row = QHBoxLayout()
        cal = QPushButton("Calibrar templates com esta posição")
        cal.setToolTip("Usa os rótulos atuais (corrigidos) como verdade para o backend de templates")
        cal.clicked.connect(self._calibrate_templates)
        row.addWidget(cal)
        cmp_btn = QPushButton("Comparar backends")
        cmp_btn.clicked.connect(self._compare)
        row.addWidget(cmp_btn)
        bl.addLayout(row)
        row2 = QHBoxLayout()
        save = QPushButton("Salvar exemplo (opt-in)")
        save.setToolTip("Grava imagem + rótulos corrigidos localmente em dataset/ (nada é enviado)")
        save.clicked.connect(self._save_example)
        row2.addWidget(save)
        use = QPushButton("Usar como estado inicial da sessão")
        use.clicked.connect(self._use_initial)
        row2.addWidget(use)
        bl.addLayout(row2)
        grid.addWidget(board_box, 0, 1)

        table_box = QGroupBox("64 casas · top-2")
        tl = QVBoxLayout(table_box)
        self.table = QTableWidget(64, 5)
        self.table.setHorizontalHeaderLabels(["Casa", "Top-1", "p1", "Top-2", "p2"])
        self.table.verticalHeader().setVisible(False)
        tl.addWidget(self.table)
        grid.addWidget(table_box, 0, 2)
        grid.setColumnStretch(0, 3)
        grid.setColumnStretch(1, 3)
        grid.setColumnStretch(2, 2)

    # -------------------------------------------------------------- entrada
    def open_image_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Abrir imagem", "", "Imagens (*.png *.jpg *.jpeg *.bmp *.webp)"
        )
        if path:
            self.open_image(path)

    def open_image(self, path: str) -> None:
        bgr = cv2.imread(path, cv2.IMREAD_COLOR)
        if bgr is None:
            self.summary.setText(f"Não foi possível ler {path}")
            return
        self.set_image(np.ascontiguousarray(bgr[:, :, ::-1]))

    def set_image(self, rgb: np.ndarray) -> None:
        self.image = rgb
        self.obs = None
        self.recognize()

    def _orientation(self) -> Orientation | None:
        return [None, Orientation.WHITE_BOTTOM, Orientation.BLACK_BOTTOM][self.orient.currentIndex()]

    def _recognizer(self) -> BoardRecognizer | None:
        if self.backend.currentIndex() == 1:
            if not self.templates.calibrated:
                self.summary.setText(
                    "Templates não calibrados: reconheça com a CNN, corrija e clique em Calibrar."
                )
                return None
            return BoardRecognizer(self.templates)
        return self.services.recognizer

    def recognize(self) -> None:
        if self.image is None:
            return
        rec = self._recognizer()
        if rec is None:
            return
        corners = self.obs.corners if self.obs is not None else None
        t0 = time.perf_counter()
        obs = rec.observe(self.image, 0, corners, self._orientation())
        if obs is None:
            self.summary.setText("Nenhum tabuleiro encontrado nesta imagem.")
            self.preview.set_frame(self.image, "sem tabuleiro")
            return
        self.obs = obs
        self.labels = (
            [PIECE_LABELS[i] for i in obs.probs.argmax(axis=1)] if obs.probs is not None else self.labels
        )
        self._render((time.perf_counter() - t0) * 1000)

    # ------------------------------------------------------------- exibição
    def _render(self, ms: float = 0.0) -> None:
        assert self.obs is not None and self.image is not None
        obs = self.obs
        self.preview.corners = obs.corners
        self.preview.set_frame(self.image, f"{obs.backend} · {ms:.0f} ms")
        board = chess.Board(None)
        placement = labels_to_placement(self.labels)
        board.set_board_fen(placement)
        self.board.set_position(board, obs.orientation, [s.confidence for s in obs.squares])
        problems = placement_problems(placement)
        corrected = placement != obs.raw_piece_placement
        self.summary.setText(
            f"<b>{placement}</b>{' (corrigido)' if corrected else ''}<br>"
            f"orientação: {'Brancas' if obs.orientation == Orientation.WHITE_BOTTOM else 'Pretas'} embaixo "
            f"(conf. {obs.orientation_confidence:.2f}) · confiança mín. {obs.confidence:.2f} · média "
            f"{obs.mean_confidence:.2f} · {'CONFIÁVEL' if obs.reliable else 'NÃO confiável — revise'}<br>"
            f"restrições: {', '.join(problems) if problems else 'ok'}"
        )
        order = sorted(range(64), key=lambda i: obs.squares[i].confidence)
        for row, i in enumerate(order):
            sq = obs.squares[i]
            vals = [SQUARE_NAMES[i]]
            for piece, p in sq.top_k[:2]:
                vals += [PIECE_NAMES[piece or "1"], f"{p:.3f}"]
            for col, v in enumerate(vals):
                self.table.setItem(row, col, QTableWidgetItem(v))
        self.table.resizeColumnsToContents()
        self._render_patches(order[:6])

    def _render_patches(self, squares: list[int]) -> None:
        while self.patches.count():
            item = self.patches.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.deleteLater()
        if self.obs is None or self.image is None or self.obs.corners is None:
            return
        tiles = extract_tiles(rgb_to_gray(self.image), self.obs.corners)
        tiles = reorder_image_to_canonical(tiles, self.obs.orientation)
        for i in squares:
            t = (tiles[i].reshape(TILE_PX, TILE_PX) * 255).astype(np.uint8)
            img = QImage(t.data, TILE_PX, TILE_PX, TILE_PX, QImage.Format.Format_Grayscale8).copy()
            lbl = QLabel()
            lbl.setPixmap(QPixmap.fromImage(img).scaled(64, 64))
            lbl.setToolTip(f"{SQUARE_NAMES[i]}: {self.obs.squares[i].confidence:.2f}")
            self.patches.addWidget(lbl)
        self.patches.addStretch(1)

    # --------------------------------------------------------------- edição
    def _edit_square(self, square: int) -> None:
        if self.obs is None:
            return
        menu = QMenu(self)
        for label in PIECE_LABELS:
            act = menu.addAction(PIECE_NAMES[label])
            act.setData(label)
        chosen = menu.exec(self.cursor().pos())
        if chosen is not None:
            self.labels[square] = chosen.data()
            self._render()

    def _calibrate_templates(self) -> None:
        if self.obs is None or self.image is None or self.obs.corners is None:
            return
        canonical = list(self.labels)
        image_order = canonical if self.obs.orientation == Orientation.WHITE_BOTTOM else canonical[::-1]
        try:
            self.templates.calibrate(rgb_to_gray(self.image), self.obs.corners, "".join(image_order))
        except ValueError as exc:
            self.summary.setText(f"Calibração falhou: {exc}")
            return
        self.summary.setText(self.summary.text() + "<br>Templates calibrados com esta posição.")

    def _compare(self) -> None:
        if self.image is None or self.obs is None or self.services.recognizer is None:
            return
        rows = []
        truth = list(self.labels)
        backends = [("CNN ONNX", self.services.recognizer)]
        if self.templates.calibrated:
            backends.append(("Templates", BoardRecognizer(self.templates)))
        for name, rec in backends:
            t0 = time.perf_counter()
            o = rec.observe(self.image, 0, self.obs.corners, self.obs.orientation)
            ms = (time.perf_counter() - t0) * 1000
            if o is None or o.probs is None:
                rows.append(f"{name}: falhou")
                continue
            got = [PIECE_LABELS[i] for i in o.probs.argmax(axis=1)]
            wrong = [SQUARE_NAMES[i] for i in range(64) if got[i] != truth[i]]
            rows.append(f"{name}: {ms:.1f} ms · erros vs. rótulos atuais: {len(wrong)} {wrong[:8]}")
        self.summary.setText(self.summary.text() + "<br>" + "<br>".join(rows))

    def _save_example(self) -> None:
        if self.image is None or self.obs is None:
            return
        folder = app_data_dir() / "dataset"
        folder.mkdir(parents=True, exist_ok=True)
        stem = time.strftime("%Y%m%d-%H%M%S")
        cv2.imwrite(str(folder / f"{stem}.png"), self.image[:, :, ::-1])
        meta = {
            "placement": labels_to_placement(self.labels),
            "orientation": str(self.obs.orientation),
            "corners": list(self.obs.corners.as_tuple()) if self.obs.corners else None,
            "predicted": self.obs.raw_piece_placement,
            "backend": self.obs.backend,
        }
        (folder / f"{stem}.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        self.summary.setText(self.summary.text() + f"<br>Exemplo salvo em {folder}")

    def _use_initial(self) -> None:
        if self.obs is not None:
            self.useAsInitial.emit(labels_to_placement(self.labels), self.obs.orientation)
