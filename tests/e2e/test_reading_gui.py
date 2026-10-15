"""Painel "Leitura da partida" (offscreen): seções recolhíveis, limite de ~4 leituras/s com
análises parciais, início do acompanhamento no meio da partida, e o painel no Monitor (partida
acompanhada) e no Planejador (linha planejada)."""

from __future__ import annotations

import time
from types import SimpleNamespace

import chess

from argus.chess.game_reading import Section, read_game
from argus.domain.types import ChessPosition, EngineAnalysis, EngineLine, Orientation

CARLSBAD = (
    "d4 d5 c4 e6 Nc3 Nf6 cxd5 exd5 Bg5 c6 e3 Be7 Bd3 Nbd7 Qc2 O-O Nge2 Re8 O-O Nf8 Rab1 Ng6 "
    "b4 a6 a4 Bd6 b5 axb5 axb5"
)


def _wait(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def _game(pgn: str) -> chess.Board:
    b = chess.Board()
    for san in pgn.split():
        b.push_san(san)
    return b


def _positions(board: chess.Board) -> list[chess.Board]:
    b = board.root()
    out = [b.copy(stack=False)]
    for mv in board.move_stack:
        b.push(mv)
        out.append(b.copy(stack=False))
    return out


def _final(board: chess.Board, cp: int, pid: str = "h") -> EngineAnalysis:
    return EngineAnalysis(pid, board.fen(), (EngineLine(1, (), (), cp, None, 18),), 18, 1, 1, 1.0, None, True)


def _line(
    board: chess.Board, sans: str, cp: int, pid: str, complete: bool, depth: int = 20
) -> EngineAnalysis:
    b = board.copy(stack=False)
    ucis = []
    for s in sans.split():
        mv = b.parse_san(s)
        ucis.append(mv.uci())
        b.push(mv)
    line = EngineLine(1, tuple(ucis), tuple(sans.split()), cp, None, depth)
    return EngineAnalysis(pid, board.fen(), (line,), depth, 1, 1, 1.0, ucis[0], complete)


def test_reading_panel_sections_collapse_and_throttle(qgui):
    from argus.ui.components.reading_panel import MIN_INTERVAL_S, ReadingPanel, item_html

    panel = ReadingPanel()
    panel.resize(420, 600)
    panel.show()
    reading = read_game(_game(CARLSBAD), my_color=chess.WHITE)
    panel.request(lambda: reading, urgent=True)
    assert panel.runs == 1 and panel.reading is reading
    assert any(t.startswith("Estrutura: Carlsbad") for t in panel.texts(Section.ESTRUTURA))
    assert panel.texts() == [it.text for sec in Section for it in reading.by_section()[sec]]
    head = panel.sections[Section.ESTRUTURA].header.text()
    assert head == f"Estrutura e planos ({len(reading.by_section()[Section.ESTRUTURA])})"
    # "Lances usados" começa recolhida; clicar no cabeçalho expande
    lances = panel.sections[Section.LANCES]
    assert lances.collapsed and not lances.body.isVisible()
    lances.header.click()
    assert not lances.collapsed and lances.body.isVisible()
    assert any(t.startswith("Você (Brancas): 15 lances") for t in panel.texts(Section.LANCES))
    # ícone/cor discretos por tom
    good = next(it for it in reading.items if it.tone.value == "bom")
    assert "#3fb950" in item_html(good) and "▲" in item_html(good)
    # parciais em rajada: nada recalcula antes de MIN_INTERVAL_S; depois, uma única leitura
    calls = []

    def compute():
        calls.append(time.monotonic())
        return reading

    panel.request(compute, urgent=True)  # urgente: na hora
    assert panel.runs == 2 and len(calls) == 1
    for _ in range(10):
        panel.request(compute)
    assert panel.runs == 2 and len(calls) == 1
    assert _wait(qgui, lambda: panel.runs == 3, 2)
    qgui.processEvents()
    assert len(calls) == 2
    assert MIN_INTERVAL_S <= 0.25
    panel.set_reading(None)
    assert panel.reading is None and panel.texts() == []


def test_reading_panel_says_when_tracking_started_mid_game(qgui):
    from argus.ui.components.reading_panel import ReadingPanel

    panel = ReadingPanel()
    panel.resize(420, 600)
    panel.show()
    # Monitor ligado no lance 10 (raiz sem pilha), depois dois lances de cada lado
    board = chess.Board("r1bq1rk1/pp2bppp/2n1pn2/3p4/2PP4/2N2N2/PP2BPPP/R1BQ1RK1 w - - 0 10")
    for san in ["Bf4", "dxc4", "Bxc4", "b6"]:
        board.push_san(san)
    panel.request(lambda: read_game(board, my_color=chess.WHITE), urgent=True)
    assert "desde o lance 10" in panel.status.text()
    assert "começou no lance 10" in panel.status.toolTip()
    lances = panel.texts(Section.LANCES)
    assert lances and all("desde o início do acompanhamento (lance 10)" in t for t in lances)
    assert not any("sem roque" in t for t in panel.texts())
    # partida desde a posição inicial: sem o aviso
    panel.request(lambda: read_game(_game(CARLSBAD), my_color=chess.WHITE), urgent=True)
    assert "desde o lance" not in panel.status.text()


def test_monitor_shows_reading_of_tracked_game(qgui):
    from argus.bootstrap import Services
    from argus.chess.openings import default_book
    from argus.ui.main_window import MainWindow

    default_book()
    win = MainWindow(Services())
    mon = win.monitor
    try:
        mon.my_color_cb.setCurrentIndex(0)  # Brancas
        board = _game(CARLSBAD)
        n = len(board.move_stack)
        pos = _positions(board)
        history = {p: _final(pos[p], cp) for p, cp in ((n - 6, 10), (n - 4, 30), (n - 2, 60), (n - 1, 80))}
        position = ChessPosition("p-atual", board.fen(), True, n, last_move_uci=board.peek().uci())
        win.sessions.controller = SimpleNamespace(
            tracker=SimpleNamespace(board=board, position=lambda: position),
            analysis_history=history,
            my_color=chess.WHITE,
            orientation=Orientation.WHITE_BOTTOM,
            running=False,
            reviews={},
        )
        mon._on_position(position)
        texts = mon.reading.texts()
        assert any(
            t.startswith("Estrutura: Carlsbad") and "você: seguindo (12.b4, 14.b5)" in t for t in texts
        )
        assert "Sua vantagem cresce: +0,1 → +0,8" in mon.reading.texts(Section.RUMO)
        assert any("saiu da teoria" in t for t in texts)
        assert not any(t.startswith("A linha do motor") for t in texts)  # ainda sem análise
        mon.reading.request(mon._compute_reading, urgent=True)
        runs = mon.reading.runs
        # parcial logo após uma leitura: limitada (não recalcula na hora), mas chega em ~250 ms
        mon._on_analysis(_line(board, "Ne4 Bxe4 dxe4", 70, "p-atual", complete=False, depth=14))
        assert mon.reading.runs == runs
        assert _wait(qgui, lambda: mon.reading.runs == runs + 1, 2)
        assert any(t.startswith("A linha do motor (+0,7)") for t in mon.reading.texts(Section.RUMO))
        # final: na hora, entra também na tendência
        mon._on_analysis(_line(board, "Ne4 Bxe4 dxe4", 90, "p-atual", complete=True))
        assert mon.reading.runs == runs + 2
        rumo = mon.reading.texts(Section.RUMO)
        assert "Sua vantagem cresce: +0,1 → +0,9" in rumo and any(
            t.startswith("A linha do motor (+0,9)") for t in rumo
        )
        # análise de outra posição é ignorada pela página (não vira projeção)
        mon._on_analysis(_line(board, "Ne4", 500, "outra", complete=True))
        assert any(t.startswith("A linha do motor (+0,9)") for t in mon.reading.texts(Section.RUMO))
        # trocar a sua cor muda a voz na hora
        mon.my_color_cb.setCurrentIndex(1)
        assert any(t.startswith("Adversário (Brancas)") for t in mon.reading.texts())
    finally:
        win.sessions.controller = None
        win.close()


def test_planner_shows_reading_of_planned_line(qgui):
    from argus.bootstrap import Services
    from argus.chess.openings import default_book
    from argus.ui.main_window import MainWindow

    default_book()
    win = MainWindow(Services())  # janela oculta: o Planejador não liga o motor
    p = win.planner
    maia, p._maia = p._maia, False  # sem rede Maia neste teste
    try:
        for san in CARLSBAD.split():
            board, _, _ = p.game.snapshot()
            assert p.game.push(board.parse_san(san), by_agent=False)
        board, _, _ = p.game.snapshot()
        pos = _positions(board)
        n = len(board.move_stack)
        for ply, cp in ((n - 6, 20), (n - 4, 35), (n - 2, 50)):
            p.cache[pos[ply].fen()] = _final(pos[ply], cp)
        p.cache[board.fen()] = _line(board, "Ne4 Bxe4 dxe4 bxc6", 75, board.fen(), complete=True)
        p._refresh()
        texts = p.reading.texts()
        assert any(t.startswith("Estrutura: Carlsbad") for t in texts)
        assert "Sua vantagem cresce: +0,2 → +0,8" in p.reading.texts(Section.RUMO)
        assert any(t.startswith("A linha do motor (+0,8)") for t in texts)
        assert any("o motor prevê 15…Ne4" in d for it in p.reading.reading.items for d in it.detail)
        # Pretas como "minhas jogadas": a mesma linha na outra voz
        p.my_color_cb.setCurrentIndex(1)
        assert "A vantagem do adversário cresce: −0,2 → −0,8" in p.reading.texts(Section.RUMO)
    finally:
        p._maia = maia
        p.shutdown()
        win.close()
