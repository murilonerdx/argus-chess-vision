"""Tema escuro (padrão) e claro com acento ciano discreto. Fonte do sistema."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    bg: str
    surface: str
    surface2: str
    border: str
    text: str
    muted: str
    accent: str
    accent_text: str
    danger: str
    warning: str
    success: str


DARK = Palette(
    bg="#0f1216",
    surface="#161b22",
    surface2="#1d242d",
    border="#2a333e",
    text="#e6edf3",
    muted="#8b97a5",
    accent="#2bd4c4",
    accent_text="#06201d",
    danger="#f0564f",
    warning="#e6b450",
    success="#3fb950",
)

LIGHT = Palette(
    bg="#f4f6f8",
    surface="#ffffff",
    surface2="#eef1f4",
    border="#d4dae1",
    text="#1b232c",
    muted="#5b6875",
    accent="#0f9d90",
    accent_text="#ffffff",
    danger="#d1352e",
    warning="#a87200",
    success="#1f8a3a",
)

STATE_COLORS = {
    "idle": "muted",
    "calibrating": "warning",
    "watching": "accent",
    "recognizing": "accent",
    "syncing": "accent",
    "thinking": "accent",
    "proposing": "success",
    "executing-local": "warning",
    "verifying": "warning",
    "paused": "warning",
    "error": "danger",
    "stopped": "muted",
}


def palette(name: str) -> Palette:
    return LIGHT if name == "light" else DARK


def stylesheet(p: Palette) -> str:
    return f"""
* {{ outline: none; }}
QWidget {{ background: {p.bg}; color: {p.text}; font-size: 10pt; }}
QFrame#Card, QGroupBox {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 10px; }}
QGroupBox {{ margin-top: 14px; padding: 10px 8px 8px 8px; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; color: {p.muted}; }}
QLabel {{ background: transparent; }}
QLabel#Title {{ font-size: 16pt; font-weight: 700; }}
QLabel#Subtitle, QLabel#Muted {{ color: {p.muted}; }}
QLabel#Mono, QLineEdit#Mono, QPlainTextEdit#Mono {{ font-family: "Cascadia Mono", "Consolas", "DejaVu Sans Mono", monospace; }}
QLabel#BigScore {{ font-size: 22pt; font-weight: 700; }}
QListWidget#Sidebar {{ background: {p.surface}; border: none; border-right: 1px solid {p.border}; padding: 8px 6px; }}
QListWidget#Sidebar::item {{ padding: 9px 10px; border-radius: 8px; margin: 2px 0; color: {p.muted}; }}
QListWidget#Sidebar::item:selected {{ background: {p.surface2}; color: {p.text}; border-left: 3px solid {p.accent}; }}
QListWidget#Sidebar::item:hover {{ background: {p.surface2}; }}
QPushButton {{ background: {p.surface2}; border: 1px solid {p.border}; border-radius: 8px; padding: 7px 14px; }}
QPushButton:hover {{ border-color: {p.accent}; }}
QPushButton:focus {{ border: 2px solid {p.accent}; }}
QPushButton:disabled {{ color: {p.muted}; background: {p.surface}; }}
QPushButton#Primary {{ background: {p.accent}; color: {p.accent_text}; border: none; font-weight: 600; }}
QPushButton#Primary:disabled {{ background: {p.border}; color: {p.muted}; }}
QPushButton#Danger {{ background: {p.danger}; color: white; border: none; font-weight: 700; }}
QPushButton#Danger:disabled {{ background: {p.surface2}; color: {p.muted}; border: 1px solid {p.border}; }}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit, QTextEdit {{
  background: {p.surface2}; border: 1px solid {p.border}; border-radius: 6px; padding: 4px 6px; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {p.accent}; }}
QTableWidget, QTreeWidget, QListWidget {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 6px;
  gridline-color: {p.border}; }}
QHeaderView::section {{ background: {p.surface2}; color: {p.muted}; border: none; padding: 4px; }}
QProgressBar {{ background: {p.surface2}; border: 1px solid {p.border}; border-radius: 4px; text-align: center; }}
QProgressBar::chunk {{ background: {p.accent}; border-radius: 4px; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px; }}
QScrollArea {{ border: none; }}
QToolTip {{ background: {p.surface2}; color: {p.text}; border: 1px solid {p.border}; }}
QTabWidget::pane {{ border: 1px solid {p.border}; border-radius: 6px; }}
QTabBar::tab {{ background: {p.surface}; padding: 6px 12px; border-top-left-radius: 6px; border-top-right-radius: 6px; }}
QTabBar::tab:selected {{ background: {p.surface2}; color: {p.accent}; }}
"""
