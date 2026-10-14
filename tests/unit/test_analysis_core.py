"""Análise de partidas: fases, perda efetiva, SEE, categorias de erro, cache e cancelamento
(motor falso com linhas roteirizadas)."""

from __future__ import annotations

import threading

import chess
import pytest

from argus.analysis.batch import analyze_pgn_text, scan_players
from argus.analysis.game_report import (
    AnalysisCache,
    ErrorCategory,
    Phase,
    analyze_game,
    classify_phase,
    effective_loss,
    match_player,
    resolve_player,
)
from argus.analysis.tactics import line_material_gain, material, see
from argus.chess.coach import MATE_CP, MoveQuality
from argus.chess.move_tags import Tag
from argus.chess.openings import OpeningBook
from tests.unit.analysis_fakes import ScriptedEngine, empty_book, game_from

SHEPHERD = "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4"
FORK = "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 30"
TRADE = "rnbqkb1r/pppp1ppp/4pn2/6B1/3P4/8/PPP1PPPP/RN1QKBNR w KQkq - 0 3"
MIDDLE = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 15"


def _after(fen: str | None, *sans: str) -> chess.Board:
    b = chess.Board(fen) if fen else chess.Board()
    for s in sans:
        b.push_san(s)
    return b


# ------------------------------------------------------------------ regras
def test_phase_rules():
    assert classify_phase(chess.Board()) == Phase.OPENING  # 1º meio-lance
    full_late = chess.Board(MIDDLE)
    assert classify_phase(full_late) == Phase.MIDDLEGAME  # meio-lance 29, material completo
    assert classify_phase(full_late, in_book=True) == Phase.OPENING  # ainda no livro
    assert classify_phase(chess.Board("8/5pk1/6p1/8/8/6P1/5PK1/3R4 w - - 0 40")) == Phase.ENDGAME  # 5 pontos
    # dama + torre por lado: 28 pontos, mas ≤ 2 peças de cada lado
    assert classify_phase(chess.Board("r2q2k1/5ppp/8/8/8/8/5PPP/R2Q2K1 w - - 0 30")) == Phase.ENDGAME
    # T+B+C contra T: 16 pontos e um lado com 3 peças -> ainda meio-jogo pela regra
    assert classify_phase(chess.Board("r5k1/5ppp/8/8/8/2N1B3/5PPP/R5K1 w - - 0 30")) == Phase.MIDDLEGAME
    # material de final vale mesmo antes do 20º meio-lance
    assert classify_phase(chess.Board("4k3/8/8/8/8/8/4P3/4K3 w - - 0 5")) == Phase.ENDGAME


def test_effective_loss_caps_and_mate_rules():
    near_mate = MATE_CP - 30
    assert effective_loss(2500, 1200) == 0  # +25 -> +12 não é erro
    assert effective_loss(300, -200) == 500
    assert effective_loss(near_mate, 1500) == 100  # perdeu o mate, ainda +15: imprecisão
    assert effective_loss(near_mate, 900) == 200  # ainda +9: erro
    assert effective_loss(near_mate, 300) == 700
    assert effective_loss(MATE_CP - 20, MATE_CP - 50) == 0  # mate mais demorado
    assert effective_loss(-1200, -(MATE_CP - 40)) == 100  # já perdido, permitiu mate
    assert effective_loss(-800, -(MATE_CP - 40)) == 200
    assert effective_loss(100, -(MATE_CP - 40)) == 1100
    assert effective_loss(-(MATE_CP - 50), -(MATE_CP - 20)) == 0  # levando mate de qualquer jeito


def test_see_and_line_material_gain():
    b = chess.Board("4k3/8/4p3/3n4/4P3/8/8/4K3 w - - 0 1")
    assert see(b, chess.Move.from_uci("e4d5")) == 200  # PxC, PxP: +3 −1
    with_queen = chess.Board("4k3/8/4p3/3n4/4P3/8/8/3QK3 w - - 0 1")
    assert see(with_queen, chess.Move.from_uci("e4d5")) == 300  # recapturar perderia outro peão
    b2 = chess.Board("4k3/8/4p3/3p4/8/8/8/3QK3 w - - 0 1")
    assert see(b2, chess.Move.from_uci("d1d5")) == -800  # dama toma peão defendido
    b3 = chess.Board("4k3/8/8/3n4/8/8/8/3QK3 w - - 0 1")
    assert see(b3, chess.Move.from_uci("d1d5")) == 300  # peça indefesa
    # cravada: o bispo cravado no rei não pode recapturar
    pinned = chess.Board("4k3/4b3/3p4/8/8/8/8/3QR1K1 w - - 0 1")
    assert see(pinned, chess.Move.from_uci("d1d6")) == 100
    free = chess.Board("4k3/4b3/3p4/8/8/8/8/3Q2K1 w - - 0 1")
    assert see(free, chess.Move.from_uci("d1d6")) == -800
    fork = chess.Board(FORK)
    assert line_material_gain(fork, ["b5c7", "e8d7", "c7a8"], chess.WHITE) == 500
    assert material(fork, chess.WHITE) == -200


def test_player_matching():
    h = {"White": "Carlsen, Magnus", "Black": "Nakamura, Hikaru"}
    assert match_player(h, "magnus carlsen") == chess.WHITE
    assert match_player(h, "Nakamura") == chess.BLACK
    assert match_player(h, "Fulano") is None
    assert match_player({"White": "José Silva", "Black": "Ana"}, "jose silva") == chess.WHITE
    assert resolve_player(h, chess.BLACK, "Carlsen") == chess.BLACK  # cor explícita vence
    with pytest.raises(ValueError):
        resolve_player(h, None, "Fulano")


# -------------------------------------------------------------- categorias
def test_missed_mate(tmp_path):
    eng = ScriptedEngine()
    eng.set(chess.Board(SHEPHERD), [(("h5f7",), None, 1), (("h5f3",), -20, None)])
    eng.set(_after(SHEPHERD, "Qf3"), [(("c6d4",), -200, None)])
    rep = analyze_game(game_from(SHEPHERD, ["Qf3"]), eng, player_name="Aluno", book=empty_book(tmp_path))
    m = rep.moves[0]
    assert rep.player_color == chess.WHITE and rep.complete
    assert m.category == ErrorCategory.MISSED_MATE and m.quality == MoveQuality.BLUNDER
    assert m.loss_cp == 1200 and m.raw_loss_cp == MATE_CP - 10 + 200
    assert m.best_san == "Qxf7#" and m.phase == Phase.OPENING
    assert m.eval_before == MATE_CP - 10 and m.eval_after == -200
    assert m.accepted_moves() == ["h5f7"]  # a 2ª linha está muito longe


def test_missed_fork_and_threshold(tmp_path):
    book = empty_book(tmp_path)
    eng = ScriptedEngine()
    eng.set(chess.Board(FORK), [(("b5c7", "e8d7", "c7a8"), 450, None)])
    eng.set(_after(FORK, "Ke2"), [(("a8a1",), -150, None)])
    m = analyze_game(game_from(FORK, ["Ke2"]), eng, player_color=chess.WHITE, book=book).moves[0]
    assert m.loss_cp == 600 and m.category == ErrorCategory.MISSED_TACTIC
    assert m.phase == Phase.ENDGAME  # 8 pontos de peças
    # mesma posição, perda de 1,2 peão: abaixo do limite de tática -> erro de final
    eng.set(_after(FORK, "Ke2"), [(("a8a1",), 330, None)])
    m2 = analyze_game(game_from(FORK, ["Ke2"]), eng, player_color=chess.WHITE, book=book).moves[0]
    assert m2.loss_cp == 120 and m2.quality == MoveQuality.INACCURACY
    assert m2.category == ErrorCategory.ENDGAME_ERROR


def test_hanging_piece_and_plain_trade(tmp_path):
    book = empty_book(tmp_path)
    eng = ScriptedEngine()
    eng.set(_after(None, "e4", "Nf6", "e5"), [(("f6d5",), 50, None)])
    eng.set(_after(None, "e4", "Nf6", "e5", "Ng4"), [(("d1g4", "d7d6"), 400, None)])
    rep = analyze_game(
        game_from(None, ["e4", "Nf6", "e5", "Ng4"], white="Bot", black="Aluno"),
        eng,
        player_name="aluno",
        book=book,
    )
    assert rep.player_color == chess.BLACK
    ng4 = rep.moves[3]
    assert ng4.san == "Ng4" and ng4.loss_cp == 350 and ng4.quality == MoveQuality.BLUNDER
    assert ng4.category == ErrorCategory.HANGING_PIECE and Tag.HANGS in ng4.tags
    assert [m.san for m in rep.player_moves()] == ["Nf6", "Ng4"]
    # BxC recapturado é troca, não peça pendurada (perda pequena -> erro de abertura)
    eng.set(chess.Board(TRADE), [(("b1d2",), 60, None)])
    eng.set(_after(TRADE, "Bxf6"), [(("d8f6",), -40, None)])
    bxf6 = analyze_game(game_from(TRADE, ["Bxf6"]), eng, player_color=chess.WHITE, book=book).moves[0]
    assert bxf6.loss_cp == 100 and bxf6.category == ErrorCategory.OPENING_ERROR


def test_positional_best_and_small_losses(tmp_path):
    book = empty_book(tmp_path)
    eng = ScriptedEngine()
    eng.set(chess.Board(MIDDLE), [(("e2e4",), 30, None), (("d2d4",), 0, None)])
    eng.set(_after(MIDDLE, "a3"), [(("e7e5",), -70, None)])
    m = analyze_game(game_from(MIDDLE, ["a3"]), eng, player_color=chess.WHITE, book=book).moves[0]
    assert m.phase == Phase.MIDDLEGAME and m.category == ErrorCategory.POSITIONAL
    assert m.accepted_moves() == ["e2e4", "d2d4"]  # 2ª linha a 30 cp: aceita
    eng.set(_after(MIDDLE, "a3"), [(("e7e5",), -20, None)])
    small = analyze_game(game_from(MIDDLE, ["a3"]), eng, player_color=chess.WHITE, book=book).moves[0]
    assert small.loss_cp == 50 and small.category is None and small.quality == MoveQuality.GOOD
    best = analyze_game(game_from(MIDDLE, ["e4"]), eng, player_color=chess.WHITE, book=book).moves[0]
    assert (
        best.quality == MoveQuality.BEST
        and best.loss_cp == 0
        and best.accuracy == pytest.approx(100.0, abs=0.01)
    )


def test_book_tag_opening_and_eval_series(tmp_path):
    folder = tmp_path / "livro"
    folder.mkdir()
    (folder / "a.tsv").write_text("eco\tname\tpgn\nC20\tKing's Pawn Game\t1. e4 e5\n", encoding="utf-8")
    book = OpeningBook(folder)
    eng = ScriptedEngine()
    rep = analyze_game(game_from(None, ["e4", "e5", "Nf3"]), eng, book=book)
    assert rep.player_color is None and len(rep.player_moves()) == 3  # os dois lados
    assert Tag.BOOK in rep.moves[0].tags and rep.moves[0].in_book
    assert rep.opening is not None and rep.opening.name == "King's Pawn Game"
    assert rep.opening_family == "King's Pawn Game"
    assert [p for p, _ in rep.evals_white] == [0, 1, 2, 3]
    assert rep.chart_points(chess.BLACK)[0] == (0, 0)


def test_checkmate_final_position_and_summary(tmp_path):
    eng = ScriptedEngine()
    eng.set(chess.Board(SHEPHERD), [(("h5f7",), None, 1)])
    rep = analyze_game(
        game_from(SHEPHERD, ["Qxf7#"], result="1-0"), eng, player_color=chess.WHITE, book=empty_book(tmp_path)
    )
    assert eng.calls == 1  # posição final (mate) não vai ao motor
    assert rep.moves[0].quality == MoveQuality.BEST and rep.evals_white[-1] == (1, MATE_CP)
    assert rep.score == 1.0 and rep.accuracy == pytest.approx(100.0, abs=0.01)
    assert rep.summary.lines[0] == "Resultado: 1-0"


# ------------------------------------------------------- cache e cancelamento
def test_cache_reuses_positions_across_runs(tmp_path):
    book = empty_book(tmp_path)
    eng = ScriptedEngine()
    cache = AnalysisCache()
    game = game_from(None, ["e4", "e5", "Nf3", "Nc6"])
    analyze_game(game, eng, cache=cache, book=book, time_s=0.2)
    first = eng.calls
    assert first == 5 and len(cache) == 5
    analyze_game(game, eng, cache=cache, book=book, time_s=0.1)  # pede menos tempo: serve
    assert eng.calls == first and cache.hits == 5
    analyze_game(game, eng, cache=cache, book=book, time_s=0.5)  # pede mais tempo: reanalisa
    assert eng.calls == 2 * first


def test_cancel_returns_partial_report(tmp_path):
    eng = ScriptedEngine()
    stop = threading.Event()

    def on_call(n: int) -> None:
        if n == 3:
            stop.set()

    eng.on_call = on_call
    seen: list[tuple[int, int]] = []
    game = game_from(None, ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6"])
    rep = analyze_game(
        game, eng, cancel=stop, progress=lambda d, t, _s: seen.append((d, t)), book=empty_book(tmp_path)
    )
    assert not rep.complete and rep.plies == 6 and eng.calls == 3
    assert len(rep.moves) == 3 and seen[-1] == (3, 7)


def test_batch_filters_player_and_reports_progress(tmp_path):
    pgn = "\n\n".join(
        str(g)
        for g in (
            game_from(None, ["e4", "e5"], white="Aluno", black="X", result="1-0"),
            game_from(None, ["d4", "d5"], white="Y", black="Z", result="0-1"),
            game_from(None, ["c4", "e5", "Nc3"], white="W", black="Aluno", result="1/2-1/2"),
        )
    )
    games, names = scan_players(pgn)
    assert games == 3 and names["Aluno"] == 2
    eng = ScriptedEngine()
    seen: list[tuple[int, int, str]] = []
    rep = analyze_pgn_text(
        pgn,
        eng,
        player_name="Aluno",
        progress=lambda d, t, s: seen.append((d, t, s)),
        book=empty_book(tmp_path),
    )
    assert rep.skipped == 1 and len(rep.games) == 2 and not rep.cancelled
    assert [g.player_color for g in rep.games] == [chess.WHITE, chess.BLACK]
    assert [g.score for g in rep.games] == [1.0, 0.5]
    done = [d for d, _t, _s in seen]
    assert done == sorted(done) and seen[-1][:2] == (7, 7) and "Partida 2/2" in seen[-1][2]
    cut = analyze_pgn_text(pgn, eng, player_name="Aluno", max_games=1, book=empty_book(tmp_path))
    assert len(cut.games) == 1


def test_variants_are_skipped_and_repetitions_get_own_cache_key(tmp_path):
    atomic = '[Event "x"]\n[White "Aluno"]\n[Black "B"]\n[Variant "Atomic"]\n[Result "*"]\n\n1. e4 e5 *\n'
    normal = str(game_from(None, ["e4", "e5"], white="Aluno"))
    rep = analyze_pgn_text(
        atomic + "\n" + normal, ScriptedEngine(), player_name="Aluno", book=empty_book(tmp_path)
    )
    assert len(rep.games) == 1 and rep.skipped == 1
    assert any("variante atomic" in e for e in rep.parse_errors)
    b = chess.Board()
    first = AnalysisCache.key(b)
    for s in ("Nf3", "Nf6", "Ng1", "Ng8"):
        b.push_san(s)
    assert AnalysisCache.key(b) == first + " rep"  # mesma posição, mas já repetida
    assert AnalysisCache.key(chess.Board(b.fen())) == first  # FEN sem histórico: sem repetição


def test_played_line_with_proven_mate_is_not_a_missed_mate(tmp_path):
    eng = ScriptedEngine()
    eng.set(chess.Board(FORK), [(("b5c7",), None, 2), (("e1e2",), None, 4)])
    eng.set(_after(FORK, "Ke2"), [(("a8a1",), 1500, None)])  # horizonte: a busca seguinte não viu o mate
    m = analyze_game(
        game_from(FORK, ["Ke2"]), eng, player_color=chess.WHITE, book=empty_book(tmp_path)
    ).moves[0]
    assert m.eval_after == MATE_CP - 40 and m.loss_cp == 0 and m.category is None
    assert m.quality == MoveQuality.GOOD
