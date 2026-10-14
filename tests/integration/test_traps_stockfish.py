"""Armadilhas práticas com o Stockfish real: armadilhas conhecidas e o bot Armadilheiro.

Modelos humanos FIXOS deixam as contas reproduzíveis; o teste com a rede Maia pula se ela não
estiver instalada (lc0 + pesos).
"""

from __future__ import annotations

import time

import chess
import pytest

from argus.chess.maia import available_ratings
from argus.chess.traps import TRAP_MAX_OWN_LOSS_CP, practical_chances

pytestmark = pytest.mark.stockfish

# 1.d4 d5 2.c4 e6 3.Nc3 Nf6 4.Bg5 Nbd7 5.cxd5 — vez das Pretas; depois de 5...exd5, 6.Nxd5?? perde
# uma peça (Armadilha do Elefante: 6...Nxd5! 7.Bxd8 Bb4+ 8.Qd2 Bxd2+ 9.Kxd2 Kxd8).
ELEPHANT = "d4 d5 c4 e6 Nc3 Nf6 Bg5 Nbd7 cxd5"
# 1.e4 e5 2.Nf3 Nc6 3.Bc4 — vez das Pretas; 3...Nd4 (Blackburne Shilling) e 4.Nxe5? Qg5!
SHILLING = "e4 e5 Nf3 Nc6 Bc4"


def board_after(moves: str) -> chess.Board:
    b = chess.Board()
    for s in moves.split():
        b.push_san(s)
    return b


class FixedModel:
    """Respostas fixas por posição (FEN); {} nas outras (a busca usa o fallback do motor)."""

    name = "fixo"

    def __init__(self, table: dict[str, dict[str, float]]) -> None:
        self.table = table

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        return dict(self.table.get(board.fen(), {}))


@pytest.fixture(scope="module")
def client():
    from argus.chess.stockfish_client import EngineOptions, StockfishClient

    c = StockfishClient(options=EngineOptions(threads=1, hash_mb=32))
    c.start()
    yield c
    c.close()


def _san_moves(board: chess.Board, *sans: str) -> dict[str, str]:
    b = board.copy()
    out = {}
    for s in sans:
        out[s] = b.parse_san(s).uci()
    return out


def test_elephant_trap_is_found_with_a_fixed_model(client):
    board = board_after(ELEPHANT)
    after = board.copy()
    after.push_san("exd5")
    u = _san_moves(after, "Nxd5", "e3", "Nf3")
    model = FixedModel({after.fen(): {u["Nxd5"]: 0.35, u["e3"]: 0.4, u["Nf3"]: 0.25}})
    only = practical_chances(board, client, model, k=4, max_replies=6, time_s=0.1)
    # teto padrão: só ficam lances a ≤ 0,8 peão do melhor na raiz (as alternativas a exd5 ficam
    # ~0,9–1,5 atrás — perto do limite, por isso não se fixa quantas sobram)
    assert only[0].san == "exd5" and only[0].is_trap
    assert all(i.root_cp is not None and i.root_cp >= only[0].root_cp - 80 for i in only)
    infos = practical_chances(board, client, model, k=4, max_replies=6, time_s=0.1, max_own_loss_cp=250)
    best = infos[0]
    assert best.san == "exd5" and best.is_trap and not best.fallback
    assert best.own_loss_cp <= TRAP_MAX_OWN_LOSS_CP and best.p_error == pytest.approx(0.35)
    lm = best.likely_mistake
    assert lm is not None and lm.reply_san == "Nxd5" and lm.punish_san == "Nxd5"
    assert lm.value_cp >= 200 and best.gain_cp >= 80  # ganha uma peça contra quem cai
    assert best.explanation.startswith("Se ele jogar Nxd5 (35%), você ganha com Nxd5")
    others = [i for i in infos if i.san != "exd5"]
    assert others and all(i.fallback for i in others)  # o modelo só conhece a posição depois de exd5


def test_blackburne_shilling_is_a_practical_bet_not_a_sound_trap(client):
    board = board_after(SHILLING)
    after = board.copy()
    after.push_san("Nd4")
    u = _san_moves(after, "Nxe5", "Nxd4", "c3")
    model = FixedModel({after.fen(): {u["Nxe5"]: 0.5, u["Nxd4"]: 0.3, u["c3"]: 0.2}})
    infos = practical_chances(board, client, model, k=3, max_replies=6, time_s=0.15, include=("c6d4",))
    nd4 = next(i for i in infos if i.san == "Nd4")
    lm = nd4.likely_mistake
    assert lm is not None and lm.reply_san == "Nxe5" and lm.punish_san == "Qg5"
    assert nd4.p_error >= 0.5 and nd4.gain_cp > 60
    assert "Se ele jogar Nxe5 (50%), você" in nd4.explanation and "Qg5" in nd4.explanation
    # contra a melhor defesa (4.Nxd4) o lance perde ~1 peão: aposta prática, não armadilha "limpa"
    assert nd4.own_loss_cp > TRAP_MAX_OWN_LOSS_CP and not nd4.is_trap


@pytest.mark.skipif(1500 not in available_ratings(), reason="Maia 1500 não instalado (lc0 + pesos)")
def test_elephant_trap_with_maia_1500(client):
    from argus.chess.human_model import MaiaModel

    model = MaiaModel(1500)
    try:
        t0 = time.perf_counter()
        infos = practical_chances(board_after(ELEPHANT), client, model)  # valores padrão (k=6, 8, 60 ms)
        elapsed = time.perf_counter() - t0
    finally:
        model.close()
    exd5 = next(i for i in infos if i.san == "exd5")
    assert exd5.is_trap and exd5.likely_mistake is not None and exd5.likely_mistake.reply_san == "Nxd5"
    assert exd5.likely_mistake.prob >= 0.25 and infos[0].san == "exd5"
    assert elapsed < 30  # 4 CPUs compartilhadas: folga generosa (medição no ADR 0012)


def test_armadilheiro_plays_legal_moves_within_the_ceiling(client):
    from argus.chess.analysis import AnalysisProfile
    from argus.chess.human_model import BookModel
    from argus.chess.openings import default_book
    from argus.chess.personality import personality
    from argus.chess.strength import MovePolicy, strength_from_value
    from argus.chess.traps import TrapPolicy

    strength = strength_from_value(45)
    trapper = TrapPolicy(
        strength,
        seed=5,
        personality=personality("armadilheiro"),
        natural=True,
        engine=client,
        human_model=BookModel(default_book()),
    )
    other = MovePolicy(strength, seed=6, personality=personality("equilibrado"), natural=True)
    board = chess.Board()
    for _ in range(24):
        if board.is_game_over():
            break
        side = trapper if board.turn == chess.WHITE else other
        analysis = client.analyse(board, "t", AnalysisProfile("t", 0.03, strength.multipv))
        choice = side.choose(board, analysis)
        assert choice is not None and choice.move in board.legal_moves
        assert 0 <= choice.loss_cp <= strength.max_loss_cp  # nunca fura o teto do nível
        assert choice.move.uci() in {ln.moves_uci[0] for ln in analysis.lines}
        board.push(choice.move)
    assert trapper.searches >= 3 and len(board.move_stack) >= 10


def test_lab_opponent_and_tournament_with_armadilheiro():
    from argus.chess.stockfish_client import EngineOptions, StockfishClient
    from argus.chess.traps import TrapPolicy
    from argus.sandbox.bots import make_policy
    from argus.sandbox.game import SandboxGame
    from argus.sandbox.opponent import StockfishOpponent
    from argus.sandbox.tournament import BotSpec, run_tournament

    game = SandboxGame(chess.WHITE)
    policy = make_policy("custom", 40, "armadilheiro", clock=game.remaining)
    assert isinstance(policy, TrapPolicy)
    opp = StockfishOpponent(
        game,
        StockfishClient(options=EngineOptions(threads=1, hash_mb=16)),
        time_s=0.03,
        delay_s=0.0,
        policy=policy,
    )
    assert policy.engine is opp.client  # o adversário conecta o próprio motor
    opp.start()
    try:
        for san in ("e4", "Nf3", "Nc3"):
            board, _, _ = game.snapshot()
            try:
                move = board.parse_san(san)
            except ValueError:  # a resposta do bot bloqueou o lance planejado
                move = next(iter(board.legal_moves))
            assert game.push(move, by_agent=True)
            n = len(board.move_stack) + 2
            t0 = time.monotonic()
            while len(game.snapshot()[0].move_stack) < n and time.monotonic() - t0 < 30:
                time.sleep(0.02)
            assert len(game.snapshot()[0].move_stack) == n, "o Armadilheiro não respondeu"
        assert opp.errors == 0 and policy.searches >= 1
    finally:
        opp.stop()

    client = StockfishClient(options=EngineOptions(threads=1, hash_mb=16))
    try:
        res = run_tournament(
            [BotSpec("armadilheiro", 40), BotSpec("equilibrado", 40)], client, 1, 0.03, max_plies=24
        )
    finally:
        client.close()
    assert not res.cancelled and len(res.games) == 1
    assert {s.name for s in res.standings} == {"Armadilheiro 40", "Equilibrado 40"}
