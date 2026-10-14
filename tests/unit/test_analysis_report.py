"""Relatório agregado, plano de treino (exercícios no ProgressStore) e exportação Markdown/HTML."""

from __future__ import annotations

from collections import Counter
from html.parser import HTMLParser

import chess
import pytest

from argus.analysis.batch import BatchReport, slope
from argus.analysis.export import export_report, report_html, report_markdown
from argus.analysis.game_report import ErrorCategory, GameReport, MoveAnalysis, Phase
from argus.analysis.training import estimate_rating, loss_rating, training_plan
from argus.chess.coach import MoveQuality, classify_loss
from argus.chess.openings import Opening
from argus.chess.summary import GameSummary
from argus.storage.progress import ProgressStore

SEQ = ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Ba4", "Nf6", "O-O", "Be7", "Re1", "b5", "Bb3", "d6"]


def _positions() -> list[chess.Board]:
    b = chess.Board()
    out = [b.copy()]
    for s in SEQ:
        b.push_san(s)
        out.append(b.copy())
    return out


POSITIONS = _positions()
_used = [0]  # próxima posição livre (zerada a cada relatório montado)


def _take() -> int:
    _used[0] = _used[0] % (len(POSITIONS) - 1) + 1
    return _used[0]


def _ma(
    phase: Phase,
    loss: int,
    category: ErrorCategory | None = None,
    color: chess.Color | None = None,
    drop: float | None = None,
) -> MoveAnalysis:
    """Lance sintético numa posição distinta (exercícios precisam de FENs diferentes)."""
    k = _take() if loss >= 150 else 0
    board = POSITIONS[k]
    legal = sorted(m.uci() for m in board.legal_moves)
    best, alt, played = legal[0], legal[1], legal[2]
    color = board.turn if color is None else color
    return MoveAnalysis(
        ply=k + 1,
        move_uci=played,
        san=board.san(chess.Move.from_uci(played)),
        color=color,
        fen_before=board.fen(),
        fullmove=board.fullmove_number,
        phase=phase,
        eval_before=0,
        eval_after=-loss,
        best_uci=best,
        best_san=board.san(chess.Move.from_uci(best)),
        best_pv_san=(board.san(chess.Move.from_uci(best)),),
        best_pv_uci=(best,),
        candidates=((best, 0), (alt, -30)),
        loss_cp=loss,
        raw_loss_cp=loss,
        quality=MoveQuality.BEST if loss == 0 else classify_loss(loss),
        tags=(),
        category=category,
        accuracy=100.0 - loss / 10,
        win_drop=drop if drop is not None else loss / 20,
        in_book=False,
    )


def _game(moves, color, result, acc, opening=None, date=None, white="Aluno", black="Bot") -> GameReport:
    headers = {"White": white, "Black": black, "Result": result}
    if date:
        headers["Date"] = date
    accs = {chess.WHITE: 50.0, chess.BLACK: 50.0}
    accs[color] = acc
    nobody: dict[chess.Color, None] = {chess.WHITE: None, chess.BLACK: None}
    summary = GameSummary(
        accs, {chess.WHITE: Counter(), chess.BLACK: Counter()}, None, dict(nobody), dict(nobody)
    )
    return GameReport(
        0, headers, color, chess.STARTING_FEN, moves, [(0, 0), (1, -30)], summary, opening, True, len(moves)
    )


SICILIAN_A = Opening("B90", "Sicilian Defense: Najdorf Variation", ("e2e4", "c7c5"))
SICILIAN_B = Opening("B21", "Sicilian Defense: Smith-Morra Gambit", ("e2e4", "c7c5", "d2d4"))
ITALIAN = Opening("C50", "Italian Game", ("e2e4", "e7e5", "g1f3", "b8c6", "f1c4"))


@pytest.fixture
def batch() -> BatchReport:
    _used[0] = 0
    W, B = chess.WHITE, chess.BLACK
    OP, M, E = Phase.OPENING, Phase.MIDDLEGAME, Phase.ENDGAME
    H, OE, EE = ErrorCategory.HANGING_PIECE, ErrorCategory.OPENING_ERROR, ErrorCategory.ENDGAME_ERROR
    g1 = _game(
        [_ma(OP, 0, color=W), _ma(OP, 100, OE, W), _ma(M, 300, H, W)],
        W,
        "0-1",
        70.0,
        SICILIAN_A,
        "2026.03.01",
    )
    # o lance das Brancas (900 cp) é do adversário e não entra nos agregados
    g2_moves = [_ma(OP, 20, color=B), _ma(M, 40, color=B), _ma(E, 500, H, B, drop=40.0), _ma(OP, 900, H, W)]
    g2 = _game(g2_moves, B, "1-0", 50.0, SICILIAN_B, "2026.01.01")
    g3 = _game(
        [_ma(OP, 0, color=W), _ma(M, 0, color=W), _ma(E, 200, EE, W)],
        W,
        "1/2-1/2",
        60.0,
        ITALIAN,
        "2026.02.01",
    )
    g4 = _game(
        [_ma(M, 20, color=B), _ma(E, 0, color=B), _ma(E, 20, color=B)], B, "0-1", 80.0, None, "2026.04.01"
    )
    return BatchReport([g1, g2, g3, g4], player_name="Aluno", time_s=0.1, multipv=2)


def test_slope():
    assert slope([1.0, 2.0, 3.0]) == pytest.approx(1.0)
    assert slope([70.0, 50.0, 60.0, 80.0]) == pytest.approx(4.0)
    assert slope([5.0]) is None


def test_batch_aggregates(batch):
    assert [round(a) for _g, a in batch.accuracy_by_game()] == [50, 60, 70, 80]  # ordem pelas datas
    assert batch.mean_accuracy == pytest.approx(65.0)
    assert batch.trend == pytest.approx(10.0) and "subindo" in batch.trend_text()
    stats = batch.phase_stats()
    assert (stats[Phase.OPENING].moves, stats[Phase.OPENING].mean_loss) == (4, pytest.approx(30.0))
    assert (stats[Phase.MIDDLEGAME].moves, stats[Phase.MIDDLEGAME].mean_loss) == (4, pytest.approx(90.0))
    assert (stats[Phase.ENDGAME].moves, stats[Phase.ENDGAME].mean_loss) == (4, pytest.approx(180.0))
    assert stats[Phase.ENDGAME].errors == 2 and stats[Phase.OPENING].errors == 1
    counts = batch.category_counts()  # o lance de 900 cp do adversário não conta
    assert counts == Counter(
        {ErrorCategory.HANGING_PIECE: 2, ErrorCategory.OPENING_ERROR: 1, ErrorCategory.ENDGAME_ERROR: 1}
    )
    assert batch.category_mean_loss()[ErrorCategory.HANGING_PIECE] == pytest.approx(400.0)
    assert batch.blunders == 1 and batch.quality_counts()[MoveQuality.MISTAKE] == 2  # 300 e 200 cp
    ops = {o.name: o for o in batch.opening_stats()}
    sic = ops["Sicilian Defense"]
    assert (sic.games, sic.points, sic.scored_games, sic.accuracy) == (2, 0.0, 2, pytest.approx(60.0))
    assert len(sic.variations) == 2 and ops["Italian Game"].points == 0.5
    assert ops["Sicilian Defense"].score_pct == 0.0 and ops["Sem abertura identificada"].points == 1.0
    worst = batch.worst_moments(3)
    assert [w.move.loss_cp for w in worst] == [500, 300, 200] and worst[0].game_index == 1
    # sem datas completas: ordem do arquivo
    batch.games[3].headers["Date"] = "2026.??.??"
    assert [round(a) for _g, a in batch.accuracy_by_game()] == [70, 50, 60, 80]
    assert batch.trend == pytest.approx(4.0)


def test_training_plan_creates_exercises_once(batch, tmp_path):
    store = ProgressStore(tmp_path / "p.sqlite3")
    plan = training_plan(batch, store)
    assert plan.saved and plan.focus_phase == Phase.ENDGAME
    assert plan.focus_category == ErrorCategory.HANGING_PIECE
    text = "\n".join(plan.recommendations)
    assert "Fase mais fraca: final — perda média de 180 cp por lance em 4 lances, com 2 erros" in text
    assert "abertura 30 cp" in text and "meio-jogo 90 cp" in text
    assert "Erro mais frequente: peça pendurada — 2 de 4 erros (50%), perda média de 400 cp" in text
    assert (
        "Abertura a revisar: Sicilian Defense — 0 de 2 pontos em 2 partidas (0%, precisão média 60%)" in text
    )
    assert "3 exercícios" in text and "3 novos" in text
    assert [e.loss_cp for e in plan.exercises] == [300, 500, 200] and plan.created == 3
    puzzles = store.puzzles(source="análise")
    assert len(puzzles) == 3
    assert {p.theme for p in puzzles} == {"peça pendurada", "erro de final"}
    assert len(store.puzzles(theme="peça pendurada")) == 2
    for p in puzzles:
        assert p.accepted[0] == p.best_uci and len(p.accepted) == 2  # melhor + linha a 30 cp
        assert 900 <= p.rating <= 1900
    by_loss = {p.loss_cp: p.rating for p in puzzles}
    assert by_loss[500] < by_loss[300] < by_loss[200]  # tropeço maior = solução mais visível
    again = training_plan(batch, store)
    assert again.created == 0 and len(store.puzzles(source="análise")) == 3
    assert "já existia" in again.text()


def test_plan_without_store_and_without_errors(tmp_path):
    clean = BatchReport(
        [_game([_ma(Phase.OPENING, 0, color=chess.WHITE)], chess.WHITE, "1-0", 99.0)], "Aluno"
    )
    plan = training_plan(clean, None)
    assert not plan.exercises and not plan.saved
    assert any("Nenhum erro" in r for r in plan.recommendations)
    empty = training_plan(BatchReport([], "Aluno"), None)
    assert "nada para recomendar" in empty.recommendations[0]


class _FakeHuman:
    name = "teste"

    def __init__(self, p: float) -> None:
        self.p = p

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        return {"e2e4": self.p, "d2d4": 1 - self.p} if self.p >= 0 else {}


def test_estimate_rating_from_human_models_and_fallback():
    board = chess.Board()
    half = {r: _FakeHuman(0.5) for r in (1100, 1500, 1900)}
    assert estimate_rating(300, board, ("e2e4",), half) == 1500  # 50% de acerto = o próprio rating
    easy = {r: _FakeHuman(0.9) for r in (1100, 1500, 1900)}
    assert estimate_rating(300, board, ("e2e4",), easy) == 1118  # r + 400·log10(0,1/0,9)
    assert estimate_rating(300, board, ("e2e4", "d2d4"), easy) == round(
        1500 + 400 * -1.5096
    )  # p limitado a 97%
    unknown = {1500: _FakeHuman(-1)}
    assert estimate_rating(300, board, ("e2e4",), unknown) == loss_rating(300) == 1600
    assert loss_rating(150) == 1900 and loss_rating(5000) == 900


class _Tags(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.open: Counter[str] = Counter()
        self.close: Counter[str] = Counter()

    def handle_starttag(self, tag, attrs):
        self.open[tag] += 1

    def handle_endtag(self, tag):
        self.close[tag] += 1


def test_markdown_and_html_export(batch, tmp_path):
    batch.games[0].headers["White"] = "<script>alert(1)</script>"
    plan = training_plan(batch, None)
    md = report_markdown(batch, plan)
    assert md.startswith("# Relatório de análise")
    assert "| final | 4 | 180 | 82,0% | 2 |" in md
    assert "| peça pendurada | 2 | 50% | 400 |" in md
    assert "| Sicilian Defense | 2 | 0,0/2 | 0% | 60,0% |" in md
    assert "## Plano de treino" in md and "Erro mais frequente" in md
    html = report_html(batch, plan)
    assert "<script>" not in html and "&lt;script&gt;" in html
    parser = _Tags()
    parser.feed(html)
    for tag in ("table", "section", "svg", "ul", "main"):
        assert parser.open[tag] == parser.close[tag], tag
    assert parser.open["svg"] == len(batch.games) and parser.open["section"] == len(batch.games)
    md_text = export_report(batch, tmp_path / "rel.md", plan).read_text(encoding="utf-8")
    assert md_text.splitlines()[4:] == md.splitlines()[4:]  # só a linha "Gerado em" muda
    single = export_report(batch.games[1], tmp_path / "rel.HTML").read_text(encoding="utf-8")
    assert single.startswith("<!doctype html>") and single.count("<svg") == 1
    with pytest.raises(ValueError):
        export_report(batch, tmp_path / "rel.txt")
