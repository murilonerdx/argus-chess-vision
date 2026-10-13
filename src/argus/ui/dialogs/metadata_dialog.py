"""Diálogo de metadados para início no meio da partida.

Uma imagem NÃO informa lado da vez, roque nem en passant. O usuário escolhe; o app só
sugere direitos de roque POSSÍVEIS (rei/torres nas casas iniciais) e marca o estado como
não verificado se o usuário não confirmar explicitamente.
"""

from __future__ import annotations

import chess
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from argus.chess.fen import FenMetadata, plausible_castling


class MetadataDialog(QDialog):
    def __init__(self, placement: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Metadados da posição")
        self.placement = placement
        lay = QVBoxLayout(self)
        info = QLabel(
            "A imagem mostra apenas onde estão as peças. Informe o que não pode ser inferido com "
            "segurança. Nada será assumido sem sua confirmação."
        )
        info.setWordWrap(True)
        lay.addWidget(info)
        fen_lbl = QLabel(placement)
        fen_lbl.setObjectName("Mono")
        lay.addWidget(fen_lbl)
        form = QFormLayout()
        self.white = QRadioButton("Brancas")
        self.black = QRadioButton("Pretas")
        grp = QButtonGroup(self)
        grp.addButton(self.white)
        grp.addButton(self.black)
        row = QHBoxLayout()
        row.addWidget(self.white)
        row.addWidget(self.black)
        form.addRow("Lado a jogar*", row)
        possible = plausible_castling(placement)
        self.castle: dict[str, QCheckBox] = {}
        crow = QHBoxLayout()
        for flag, label in (
            ("K", "O-O brancas"),
            ("Q", "O-O-O brancas"),
            ("k", "O-O pretas"),
            ("q", "O-O-O pretas"),
        ):
            cb = QCheckBox(label)
            cb.setEnabled(flag in possible)
            self.castle[flag] = cb
            crow.addWidget(cb)
        form.addRow("Roques ainda permitidos", crow)
        self.ep = QLineEdit()
        self.ep.setPlaceholderText("ex.: e3 (vazio = nenhum)")
        form.addRow("En passant", self.ep)
        self.confirm = QCheckBox("Confirmo que estes metadados estão corretos")
        form.addRow("", self.confirm)
        lay.addLayout(form)
        self.error = QLabel("")
        self.error.setStyleSheet("color: #f0564f")
        lay.addWidget(self.error)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.result_meta: FenMetadata | None = None

    def _accept(self) -> None:
        if not (self.white.isChecked() or self.black.isChecked()):
            self.error.setText("Escolha o lado a jogar.")
            return
        castling = "".join(f for f, cb in self.castle.items() if cb.isChecked() and cb.isEnabled()) or "-"
        ep = self.ep.text().strip().lower() or "-"
        if ep != "-" and ep not in chess.SQUARE_NAMES:
            self.error.setText("Casa de en passant inválida.")
            return
        meta = FenMetadata(
            turn=chess.WHITE if self.white.isChecked() else chess.BLACK,
            castling=castling,
            en_passant=ep,
            verified=self.confirm.isChecked(),
        )
        try:
            board = chess.Board(f"{self.placement} {'w' if meta.turn else 'b'} {castling} {ep} 0 1")
        except ValueError as exc:
            self.error.setText(f"FEN inválido: {exc}")
            return
        if not board.is_valid():
            self.error.setText(f"Posição inválida para o motor: {board.status()!r}")
            return
        self.result_meta = meta
        self.accept()
