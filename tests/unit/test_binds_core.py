"""Atalhos configuráveis, busca da paleta, lógica do vigia e PGN automático (sem janela principal)."""

from __future__ import annotations

import re
import sys
from types import SimpleNamespace
from typing import ClassVar

import chess
import pytest

from argus.capture.board_finder import ScreenBoard
from argus.domain.types import Region
from argus.ui.board_scan import WatchLogic, drop_covered, same_place
from argus.ui.components.command_palette import Command, fold, fuzzy_match, rank
from argus.ui.hotkeys import MOD, parse_hotkey

# ------------------------------------------------------------------ paleta


def test_fold_removes_accents_and_case():
    assert fold("Configurações") == "configuracoes"
    assert len(fold("Ação Ç")) == len("Ação Ç")


def test_fuzzy_requires_subsequence_and_marks_positions():
    assert fuzzy_match("xyz", "Exportar PGN") is None
    m = fuzzy_match("epgn", "Exportar PGN")
    assert m is not None and [("Exportar PGN")[i] for i in m.positions] == list("EPGN")
    assert fuzzy_match("", "qualquer").score == 0.0
    assert fuzzy_match("conf", "Ir para Configurações") is not None  # sem acento acha com acento


def test_fuzzy_scoring_prefers_prefix_word_start_and_contiguous():
    prefix = fuzzy_match("par", "Parar tudo (emergência)")
    word = fuzzy_match("par", "Iniciar/parar análise")
    middle = fuzzy_match("par", "Comparar posições")
    assert prefix and word and middle
    assert prefix.score > word.score > middle.score
    contig = fuzzy_match("lab", "Laboratório")
    spread = fuzzy_match("lab", "Lance a bispo")
    assert contig and spread and contig.score > spread.score
    # o melhor alinhamento (não o guloso): "pgn" casa no fim em bloco, não espalhado
    m = fuzzy_match("pgn", "Exportar PGN")
    assert m is not None and m.positions == (9, 10, 11)


def _cmds() -> list[Command]:
    labels = [
        ("select_region", "Selecionar região", ""),
        ("find_board", "Achar tabuleiro automaticamente", "detectar procurar"),
        ("export_pgn", "Exportar PGN", "salvar partida"),
        ("new_lab_game", "Nova partida no Laboratório", ""),
        ("page:settings", "Ir para Configurações", "settings"),
        ("page:sandbox", "Ir para Laboratório", "sandbox"),
    ]
    return [Command(i, label, lambda: None, keywords=k) for i, label, k in labels]


def test_rank_orders_by_score_and_keeps_order_for_empty_query():
    cmds = _cmds()
    assert [c.id for c, _ in rank("", cmds)] == [c.id for c in cmds]
    assert next(c.id for c, _ in rank("exp", cmds)) == "export_pgn"
    assert [c.id for c, _ in rank("configuracoes", cmds)] == ["page:settings"]
    assert [c.id for c, _ in rank("lab", cmds)][:2] == ["page:sandbox", "new_lab_game"]
    assert rank("zzz", cmds) == []
    # palavras-chave também acham, abaixo de quem casa pelo rótulo
    found = [c.id for c, _ in rank("salvar", cmds)]
    assert found == ["export_pgn"]


# ----------------------------------------------------------------- atalhos


def test_parse_hotkey_new_keys():
    assert parse_hotkey("Ctrl+Return") == (MOD["CTRL"], 0x0D)
    assert parse_hotkey("Ctrl+Shift+F") == (MOD["CTRL"] | MOD["SHIFT"], ord("F"))
    assert parse_hotkey("Ctrl+.") == (MOD["CTRL"], 0xBE)
    assert parse_hotkey("Ctrl++") == (MOD["CTRL"], 0xBB)
    assert parse_hotkey("Meta+PgDown") == (MOD["WIN"], 0x22)
    with pytest.raises(ValueError):
        parse_hotkey("Ctrl+Bogus")
    with pytest.raises(ValueError):
        parse_hotkey("Ctrl+Shift")


def test_normalize_and_problems(qgui):
    from argus.ui.bindings import ACTIONS, Binding, fixed_shortcuts, normalize, problems

    assert normalize("ctrl+shift+f") == "Ctrl+Shift+F"
    assert normalize("") == ""
    for bad in ("A", "Shift+A", "Return", "Ctrl+K, Ctrl+S", "Bogus+Z", "Ctrl"):
        assert normalize(bad) is None, bad
    assert normalize("F5") == "F5" and normalize("Alt+Return") == "Alt+Return"
    defaults = {a.id: Binding(a.default) for a in ACTIONS}
    fixed = fixed_shortcuts(10)
    assert problems(defaults, fixed) == []  # os padrões não colidem com PARAR nem Ctrl+1..9
    assert "Ctrl+9" in fixed and "Ctrl+10" not in fixed
    clash = dict(
        defaults, export_pgn=Binding("Ctrl+R"), pause_resume=Binding("F12"), flip_orientation=Binding("Q")
    )
    kinds = {p.action_id: p.kind for p in problems(clash, fixed)}
    assert kinds == {"export_pgn": "conflict", "pause_resume": "reserved", "flip_orientation": "invalid"}


def test_effective_bindings_and_to_settings(qgui):
    from argus.ui.bindings import Binding, effective_bindings, to_settings

    extra = {
        "bindings": {
            "command_palette": {"seq": "ctrl+j", "global": True},  # não pode ser global: ignorado
            "find_board": {"seq": "Ctrl+Alt+B", "global": True},
            "export_pgn": {"seq": ""},  # sem atalho
            "inexistente": {"seq": "Ctrl+Q"},
        }
    }
    b = effective_bindings(extra)
    assert b["command_palette"] == Binding("Ctrl+J", False)
    assert b["find_board"] == Binding("Ctrl+Alt+B", True)
    assert b["export_pgn"].seq == "" and b["select_region"].seq == "Ctrl+R"
    out = to_settings(b)
    assert set(out) == {"command_palette", "find_board", "export_pgn"}
    assert effective_bindings({"bindings": out}) == b
    assert effective_bindings({"bindings": "lixo"})["select_region"].seq == "Ctrl+R"


class _FakeHotkey:
    started: ClassVar[list[str]] = []

    def __init__(self, combo, callback):
        self.combo, self.callback, self.error = combo, callback, ""

    def start(self) -> bool:
        _FakeHotkey.started.append(self.combo)
        return True

    def stop(self) -> None:
        pass


def test_shortcut_manager_live_rebind_conflicts_and_globals(qgui):
    from PySide6.QtWidgets import QWidget

    from argus.ui.bindings import ShortcutManager, fixed_shortcuts

    calls: list[str] = []
    host = QWidget()
    handlers = {
        aid: (lambda aid=aid: calls.append(aid)) for aid in ("select_region", "export_pgn", "find_board")
    }
    mgr = ShortcutManager(host, handlers, fixed_shortcuts(10), hotkey_factory=_FakeHotkey)
    warnings: list[str] = []
    mgr.warning.connect(warnings.append)
    assert mgr.apply({}) == []
    assert mgr.sequence("select_region") == "Ctrl+R" and mgr.sequence("find_board") == "Ctrl+Shift+F"
    assert mgr.sequence("toggle_watch") == ""  # sem handler, sem atalho
    # rebind ao vivo + conflito: export_pgn tenta Ctrl+R (de "Selecionar região")
    probs = mgr.apply(
        {"bindings": {"export_pgn": {"seq": "Ctrl+R"}, "find_board": {"seq": "Ctrl+B", "global": True}}}
    )
    assert [p.kind for p in probs] == ["conflict"] and "Selecionar região" in probs[0].message
    assert warnings and "Ctrl+R" in warnings[-1]
    assert mgr.sequence("export_pgn") == "" and mgr.sequence("select_region") == "Ctrl+R"
    assert mgr.sequence("find_board") == "Ctrl+B" and mgr.active_globals == ["find_board"]
    assert _FakeHotkey.started[-1] == "Ctrl+B"
    # disparo de um atalho global chega pela fila do Qt na thread da UI
    mgr._globalFired.emit("find_board")
    qgui.processEvents()
    mgr.trigger("select_region")
    assert calls == ["find_board", "select_region"]
    mgr.clear()
    assert mgr.sequence("select_region") == ""
    host.deleteLater()


@pytest.mark.skipif(sys.platform == "win32", reason="fora do Windows o atalho global avisa")
def test_global_shortcut_outside_windows_warns(qgui):
    from PySide6.QtWidgets import QWidget

    from argus.ui.bindings import ShortcutManager, fixed_shortcuts

    host = QWidget()
    mgr = ShortcutManager(host, {"find_board": lambda: None}, fixed_shortcuts(10))
    probs = mgr.apply({"bindings": {"find_board": {"seq": "Ctrl+Shift+F", "global": True}}})
    assert [p.kind for p in probs] == ["global"] and "Windows" in probs[0].message
    assert mgr.sequence("find_board") == "Ctrl+Shift+F"  # o atalho interno continua valendo
    host.deleteLater()


# -------------------------------------------------------------------- vigia


def _sb(x: int, y: int, side: int = 400, mon: str = "m1") -> ScreenBoard:
    board = Region(mon, x, y, side, side)
    return ScreenBoard(Region(mon, x - 16, y - 16, side + 32, side + 32), board, 0.9)


def test_watch_needs_two_consecutive_sightings_in_the_same_place():
    w = WatchLogic()
    assert w.feed([_sb(100, 100)]) is None and w.pending
    assert w.feed([_sb(400, 100)]) is None  # mudou de lugar: recomeça a contagem
    pick = w.feed([_sb(402, 101)])
    assert pick is not None and pick.board.left == 402
    assert not w.pending
    assert w.feed([]) is None and w.feed([_sb(100, 100)]) is None  # buraco: recomeça


def test_watch_ignores_where_user_stopped_until_board_leaves():
    w = WatchLogic()
    stopped_at = _sb(100, 100).region  # região com folga, como a do Monitor
    w.ignore(stopped_at)
    for _ in range(3):
        assert w.feed([_sb(100, 100)]) is None
    other = _sb(900, 100)
    assert w.feed([_sb(100, 100), other]) is None
    assert w.feed([_sb(100, 100), other]) is other  # outro tabuleiro continua valendo
    assert w.feed([]) is None  # o tabuleiro saiu do lugar: deixa de ser ignorado
    assert w.feed([_sb(100, 100)]) is None and w.feed([_sb(100, 100)]) is not None


def test_same_place_and_drop_covered():
    board = Region("m", 100, 100, 400, 400)
    assert same_place(board, Region("m", 84, 84, 432, 432))  # região com 4% de margem
    assert not same_place(board, Region("m2", 84, 84, 432, 432))
    assert not same_place(board, Region("m", 0, 0, 1920, 1080))  # tela inteira não é "o lugar"
    own = [Region("x", 0, 0, 520, 520)]  # janela do ARGUS (coordenadas físicas)
    kept = drop_covered([_sb(100, 100), _sb(1000, 100)], own)
    assert [k.board.left for k in kept] == [1000]


# ------------------------------------------------------------ PGN automático


def _fake_ctrl(board: chess.Board, mode):
    metrics = SimpleNamespace(recognition_ms_p50=1.0, decision_ms_p50=1.0)
    tracker = SimpleNamespace(board=board, position=lambda: None)
    return SimpleNamespace(
        mode=mode,
        tracker=tracker,
        analysis_history={},
        reviews={},
        incidents={},
        verified_moves=len(board.move_stack),
        my_color=None,
        running=False,
        stop=lambda timeout=1.0: None,
        metrics=lambda: metrics,
    )


def test_autosave_pgn_on_stop_and_game_end(qgui):
    from argus.bootstrap import Services
    from argus.orchestrator.controller import SessionMode
    from argus.storage.settings import app_data_dir
    from argus.ui.session_manager import SessionManager

    sm = SessionManager(Services())
    msgs: list[str] = []
    sm.bridge.message.connect(lambda _lvl, text: msgs.append(text))
    board = chess.Board()
    for san in ("e4", "e5", "Nf3"):
        board.push_san(san)
    sm.controller = _fake_ctrl(board, SessionMode.OBSERVE)  # type: ignore[assignment]
    sm.session_id = "teste-autosave"
    path = sm.autosave_pgn()
    assert path is not None and path.parent == app_data_dir() / "pgn"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{6}(-\d+)?\.pgn", path.name)
    text = path.read_text(encoding="utf-8")
    assert "1. e4 e5 2. Nf3" in text
    assert any("PGN salvo automaticamente" in m for m in msgs)
    assert sm.autosave_pgn() is None  # mesmo conteúdo: não repete
    sm.stop()  # parar sem lances novos também não duplica
    assert sm.last_autosave == path
    board.push_san("Nc6")
    sm.stop()  # parar com lances novos salva outra vez
    assert sm.last_autosave is not None and sm.last_autosave != path
    assert "2. Nf3 Nc6" in sm.last_autosave.read_text(encoding="utf-8")
    # desligado nas preferências, ou sessão que não é do Monitor: nada é salvo
    board.push_san("Bb5")
    sm.services.settings.extra["autosave_pgn"] = False
    assert sm.autosave_pgn() is None
    sm.services.settings.extra["autosave_pgn"] = True
    sm.controller = _fake_ctrl(board, SessionMode.SANDBOX_AUTOPLAY)  # type: ignore[assignment]
    assert sm.autosave_pgn() is None
    sm.controller = _fake_ctrl(chess.Board(), SessionMode.OBSERVE)  # type: ignore[assignment]
    assert sm.autosave_pgn() is None  # sem lances
