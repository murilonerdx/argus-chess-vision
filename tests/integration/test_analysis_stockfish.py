"""Análise de partidas com o Stockfish real: mate do pastor perdido e peça pendurada; plano de treino,
cancelamento e (se instalada) a dificuldade estimada pela rede Maia."""

from __future__ import annotations

import threading
import time

import chess
import pytest

from argus.analysis.batch import analyze_pgn_text
from argus.analysis.game_report import AnalysisCache, ErrorCategory
from argus.analysis.training import estimate_rating, training_plan
from argus.chess.coach import MATE_CP, MoveQuality
from argus.chess.openings import default_book
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.storage.progress import ProgressStore

pytestmark = pytest.mark.stockfish

KNOWN = """[Event "Mate do pastor perdido"]
[White "Aluno"]
[Black "Bot"]
[Result "*"]

1. e4 e5 2. Bc4 Nc6 3. Qh5 Nf6 4. Qf3 *

[Event "Cavalo pendurado"]
[White "Bot"]
[Black "Aluno"]
[Result "1-0"]

1. e4 Nf6 2. e5 Ng4 3. Qxg4 d6 1-0
"""
SHEPHERD = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"
ALEKHINE = "rnbqkb1r/pppppppp/5n2/4P3/8/8/PPPP1PPP/RNBQKBNR b KQkq - 0 2"


@pytest.fixture(scope="module")
def sf():
    with StockfishClient(options=EngineOptions(threads=1, hash_mb=32)) as client:
        yield client


def test_known_short_games_get_the_right_categories(sf, tmp_path):
    rep = analyze_pgn_text(KNOWN, sf, player_name="Aluno", time_s=0.2, multipv=2, cache=AnalysisCache())
    assert len(rep.games) == 2 and not rep.cancelled and rep.skipped == 0
    g1, g2 = rep.games
    assert (g1.player_color, g2.player_color) == (chess.WHITE, chess.BLACK)
    qf3 = g1.moves[6]
    assert qf3.san == "Qf3" and qf3.best_san == "Qxf7#" and qf3.eval_before == MATE_CP - 10
    assert qf3.category == ErrorCategory.MISSED_MATE and qf3.quality == MoveQuality.BLUNDER
    ng4 = g2.moves[3]
    assert ng4.san == "Ng4" and ng4.category == ErrorCategory.HANGING_PIECE
    assert (
        ng4.loss_cp is not None
        and ng4.loss_cp >= 250
        and ng4.quality in (MoveQuality.MISTAKE, MoveQuality.BLUNDER)
    )
    assert g2.moves[4].san == "Qxg4" and g2.moves[4].category is None  # lance do Bot: não entra
    counts = rep.category_counts()
    assert counts[ErrorCategory.MISSED_MATE] == 1 and counts[ErrorCategory.HANGING_PIECE] == 1
    assert g1.opening_family == "Bishop's Opening" and g2.opening_family == "Alekhine Defense"
    assert g1.accuracy is not None and g2.accuracy is not None

    store = ProgressStore(tmp_path / "p.sqlite3")
    plan = training_plan(rep, store)
    puzzles = {p.theme: p for p in store.puzzles(source="análise")}
    assert {"mate perdido", "peça pendurada"} <= set(puzzles)
    mate = puzzles["mate perdido"]
    assert mate.fen == SHEPHERD and mate.best_uci == "h5f7" and mate.solution == ("h5f7",)
    assert mate.accepted == ("h5f7",)  # nenhuma alternativa chega perto de um mate
    hang = puzzles["peça pendurada"]
    assert hang.fen == ALEKHINE and hang.played_san == "Ng4"
    assert any("mate perdido" in r for r in plan.recommendations)


def test_cancel_interrupts_a_long_analysis(sf):
    book = default_book()  # carrega o livro antes de medir o tempo
    stop = threading.Event()

    def later() -> None:
        time.sleep(0.4)
        stop.set()
        sf.cancel()

    threading.Thread(target=later, daemon=True).start()
    t0 = time.perf_counter()
    rep = analyze_pgn_text(KNOWN, sf, time_s=3.0, cancel=stop, cache=AnalysisCache(), book=book)
    assert time.perf_counter() - t0 < 6.0  # sem cancelar seriam ~15 posições × 3 s
    assert rep.cancelled and sum(len(g.moves) for g in rep.games) < 13


def test_maia_estimates_puzzle_difficulty():
    from argus.chess.human_model import MaiaModel
    from argus.chess.maia import available_ratings

    wanted = (1100, 1500, 1900)
    if not set(wanted) <= set(available_ratings()):
        pytest.skip("Maia (lc0 + pesos 1100/1500/1900) não instalado")
    models = {r: MaiaModel(r) for r in wanted}
    try:
        mate = estimate_rating(1200, chess.Board(SHEPHERD), ("h5f7",), models)
        knight = estimate_rating(350, chess.Board(ALEKHINE), ("f6d5",), models)
    finally:
        for m in models.values():
            m.close()
    assert 400 <= mate <= 2800 and 400 <= knight <= 2800
    # medido nesta máquina: 1377 (Qxf7#) e 1482 (Nd5) — a rede acha o mate com mais frequência
    assert mate < knight
