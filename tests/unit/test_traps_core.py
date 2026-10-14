"""Armadilhas práticas: contas da busca expectimax com motor e modelo humano FALSOS (determinísticos)."""

from __future__ import annotations

import math
import threading
from dataclasses import replace

import chess
import pytest

from argus.chess.analysis import AnalysisProfile
from argus.chess.coach import MATE_CP
from argus.chess.strength import LEVELS, pick_probabilities, strength_from_value, weigh_candidates
from argus.chess.traps import (
    EXPECT_CAP_CP,
    TrapBudget,
    TrapPolicy,
    TrapRequest,
    TrapService,
    explain,
    pawns,
    planned_evals,
    practical_chances,
    trap_budget,
)
from argus.domain.types import EngineAnalysis, EngineLine

Line = tuple[str, int | None, int | None]  # (uci, cp Brancas, mate Brancas)


def fen(*sans: str, start: str = chess.STARTING_FEN) -> str:
    b = chess.Board(start)
    for s in sans:
        b.push_san(s)
    return b.fen()


class FakeEngine:
    """Lê as linhas de um dict por FEN (valores na perspectiva das Brancas, melhor primeiro)."""

    def __init__(self, table: dict[str, list[Line]]) -> None:
        self.table = table
        self.calls: list[tuple[str, int]] = []
        self.hook = None  # chamado a cada análise (testes de cancelamento)

    def analyse(self, board: chess.Board, position_id: str, profile: AnalysisProfile) -> EngineAnalysis:
        self.calls.append((board.fen(), profile.multipv))
        if self.hook is not None:
            self.hook(len(self.calls))
        rows = self.table[board.fen()][: profile.multipv]
        lines = tuple(
            EngineLine(i + 1, (u,), (board.san(chess.Move.from_uci(u)),), cp, mate, 10)
            for i, (u, cp, mate) in enumerate(rows)
        )
        return EngineAnalysis(position_id, board.fen(), lines, 10, 1000, 1, 1.0, lines[0].moves_uci[0], True)


class FakeModel:
    name = "falso"

    def __init__(self, table: dict[str, dict[str, float]]) -> None:
        self.table = table
        self.closed = False

    def reply_distribution(self, board: chess.Board) -> dict[str, float]:
        return dict(self.table.get(board.fen(), {}))

    def close(self) -> None:
        self.closed = True


def cp(uci: str, value: int) -> Line:
    return (uci, value, None)


# Posição inicial, Brancas (eu) jogam. e4 e d4 têm respostas humanas conhecidas; Cf3 não (fallback);
# a3 perde 1,3 peão e fica fora do teto padrão (80 cp).
ROOT = [cp("e2e4", 30), cp("d2d4", 25), cp("g1f3", 20), cp("a2a3", -100)]
TABLE: dict[str, list[Line]] = {
    chess.STARTING_FEN: ROOT,
    fen("e4"): [cp("c7c5", 20), cp("e7e5", 30)],
    fen("e4", "e5"): [cp("g1f3", 30)],
    fen("e4", "c5"): [cp("g1f3", 20)],
    fen("e4", "f6"): [cp("d2d4", 200)],
    fen("d4"): [cp("d7d5", 25)],
    fen("d4", "d5"): [cp("c2c4", 25)],
    fen("d4", "Nf6"): [cp("c2c4", 30)],
    fen("d4", "e5"): [cp("d4e5", 300)],
    fen("Nf3"): [cp("d7d5", 20), cp("g8f6", 22), cp("c7c5", 35), cp("g7g5", 250)],
    fen("Nf3", "d5"): [cp("d2d4", 20)],
    fen("Nf3", "Nf6"): [cp("d2d4", 22)],
    fen("Nf3", "c5"): [cp("e2e4", 35)],
    fen("Nf3", "g5"): [cp("f3g5", 250)],
    fen("a3"): [cp("e7e5", -100)],
    fen("a3", "e5"): [cp("e2e4", -100)],
    fen("a3", "h5"): [cp("e2e4", 700)],
}
MODEL = {
    fen("e4"): {"e7e5": 0.5, "c7c5": 0.3, "f7f6": 0.2},
    fen("d4"): {"d7d5": 0.4, "g8f6": 0.3, "e7e5": 0.3},
    fen("a3"): {"e7e5": 0.5, "h7h5": 0.5},
}


def run(**kw):
    engine = FakeEngine(TABLE)
    infos = practical_chances(chess.Board(), engine, FakeModel(MODEL), **kw)
    return {i.san: i for i in infos}, infos, engine


def test_expectation_p_error_and_trap_flags():
    by, infos, engine = run()
    assert set(by) == {"e4", "d4", "Nf3"}  # a3 ficou fora do teto de perda própria (80 cp)
    e4, d4 = by["e4"], by["d4"]
    # e4: melhor resposta c5 (+0,20); esperança 0,5·30 + 0,3·20 + 0,2·200 = 61
    assert e4.engine_cp == 20 and e4.best_reply_san == "c5"
    assert e4.expected_cp == pytest.approx(61) and e4.gain_cp == pytest.approx(41)
    assert e4.p_error == pytest.approx(0.2) and not e4.is_trap  # f6 perde 180 cp, mas só 20%
    assert e4.likely_mistake is not None and e4.likely_mistake.reply_san == "f6"
    assert e4.likely_mistake.punish_san == "d4" and e4.likely_mistake.gain_cp == pytest.approx(180)
    # d4: 0,4·25 + 0,3·30 + 0,3·300 = 109 → ganho 84, erro provável e5 (30%) → armadilha
    assert d4.engine_cp == 25 and d4.expected_cp == pytest.approx(109) and d4.gain_cp == pytest.approx(84)
    assert d4.p_error == pytest.approx(0.3) and d4.own_loss_cp == 0 and d4.is_trap
    assert d4.likely_mistake.reply_san == "e5" and d4.likely_mistake.punish_san == "dxe5"
    assert d4.practical_cp == pytest.approx(25 + 0.5 * 84)
    assert e4.own_loss_cp == 5 and by["Nf3"].own_loss_cp == 5
    assert d4.explanation.startswith("Se ele jogar e5 (30%), você ganha com dxe5 (+3,0).")
    assert "Melhor defesa: d5 (+0,2)" in d4.explanation
    # ordenação por practical_cp
    assert infos[0].san == "d4"
    assert [i.practical_cp for i in infos] == sorted((i.practical_cp for i in infos), reverse=True)
    # cada resposta: probabilidade, valor e punição
    reply = {r.san: r for r in d4.replies}
    assert reply["e5"].value_cp == 300 and reply["e5"].loss_cp == 275 and reply["e5"].is_error
    assert reply["Nf6"].punish_san == "c4" and not reply["Nf6"].is_error
    assert sum(r.prob for r in d4.replies) == pytest.approx(1)
    # complexidade: 1 raiz + (1 + respostas) por candidato, dentro do teto documentado
    assert len(engine.calls) == 1 + (1 + 3) + (1 + 3) + (1 + 4) <= planned_evals(3, 8)
    assert engine.calls[0] == (chess.STARTING_FEN, 6)


def test_fallback_uses_engine_softmax_and_is_flagged():
    by, _infos, engine = run(fallback_temperature_cp=100.0)
    nf3 = by["Nf3"]
    assert nf3.fallback and not by["d4"].fallback
    assert (fen("Nf3"), 4) in engine.calls  # MultiPV das respostas do motor
    values = {"d5": 20, "Nf6": 22, "c5": 35, "g5": 250}
    ws = {s: math.exp(-(v - 20) / 100.0) for s, v in values.items()}
    total = sum(ws.values())
    probs = {r.san: r.prob for r in nf3.replies}
    assert probs == pytest.approx({s: w / total for s, w in ws.items()})
    assert nf3.expected_cp == pytest.approx(sum(ws[s] / total * values[s] for s in values))
    assert nf3.p_error == pytest.approx(ws["g5"] / total)
    assert "Respostas estimadas pelo motor" in nf3.explanation
    # temperatura mais alta = humano mais "aleatório" = mais chance do erro
    hot, _, _ = run(fallback_temperature_cp=400.0)
    assert hot["Nf3"].p_error > nf3.p_error


def test_cache_by_fen_avoids_repeated_engine_calls():
    cache: dict[str, EngineAnalysis] = {}
    engine = FakeEngine(TABLE)
    first = practical_chances(chess.Board(), engine, FakeModel(MODEL), cache=cache)
    n = len(engine.calls)
    again = practical_chances(chess.Board(), engine, FakeModel(MODEL), cache=cache)
    assert len(engine.calls) == n  # tudo veio do cache
    assert [(i.move_uci, i.expected_cp) for i in again] == [(i.move_uci, i.expected_cp) for i in first]
    assert fen("d4", "e5") in cache


def test_cancel_stops_engine_calls_and_returns_only_finished_candidates():
    cancel = threading.Event()
    engine = FakeEngine(TABLE)
    engine.hook = lambda n: cancel.set() if n == 7 else None  # cancela durante o 2º candidato
    infos = practical_chances(chess.Board(), engine, FakeModel(MODEL), cancel=cancel)
    assert len(engine.calls) == 7
    assert [i.san for i in infos] == ["e4"] and not infos[0].partial
    cancel.set()
    assert practical_chances(chess.Board(), FakeEngine(TABLE), FakeModel(MODEL), cancel=cancel) == []


def test_eval_budget_marks_partial_candidates():
    engine = FakeEngine(TABLE)
    infos = practical_chances(chess.Board(), engine, FakeModel(MODEL), max_evals=7)
    assert len(engine.calls) == 7
    by = {i.san: i for i in infos}
    assert set(by) == {"e4", "d4"} and by["d4"].partial and not by["e4"].partial
    # só a melhor resposta (d5) foi avaliada: esperança renormalizada sobre ela
    assert [r.san for r in by["d4"].replies] == ["d5"] and by["d4"].gain_cp == 0


def test_include_moves_restrict_and_risk():
    by, _, _ = run(include=("a2a3",))
    a3 = by["a3"]  # fora do teto, mas pedido explicitamente
    assert a3.root_cp == -100 and a3.engine_cp == -100 and a3.own_loss_cp == 125
    assert a3.gain_cp == pytest.approx(400) and a3.p_error == pytest.approx(0.5) and not a3.is_trap
    only, _, _ = run(moves={"e2e4", "g1f3"})
    assert set(only) == {"e4", "Nf3"}
    _, by_engine, _ = run(risk=0.0)
    assert [i.san for i in by_engine] == ["d4", "e4", "Nf3"]  # empate e4/Nf3 → ordem estável por uci
    _, by_expect, _ = run(risk=1.0)
    assert by_expect[0].practical_cp == pytest.approx(by_expect[0].expected_cp)


def test_mates_terminal_positions_and_clipping():
    # 1.f3 e5: g4?? permite Dh4#. O modelo diz que metade dos humanos acha o mate.
    start = fen("f3", "e5")
    table: dict[str, list[Line]] = {
        start: [cp("b1c3", -40), cp("g2g4", -200)],
        fen("Nc3", start=start): [cp("b8c6", -40)],
        fen("Nc3", "Nc6", start=start): [cp("e2e4", -40)],
        fen("g4", start=start): [("d8h4", None, -1)],
        fen("g4", "Nc6", start=start): [cp("e2e4", 900)],
    }
    model = FakeModel({fen("g4", start=start): {"d8h4": 0.5, "b8c6": 0.5}})
    by = {
        i.san: i for i in practical_chances(chess.Board(start), FakeEngine(table), model, max_own_loss_cp=500)
    }
    g4 = by["g4"]
    assert g4.engine_cp == -MATE_CP and g4.best_reply_san == "Qh4#"
    # valores saturam em ±10 peões na esperança: 0,5·(−1000) + 0,5·900
    assert g4.expected_cp == pytest.approx(-MATE_CP + (0.5 * -EXPECT_CAP_CP + 0.5 * 900 + EXPECT_CAP_CP))
    assert g4.gain_cp == pytest.approx(950) and g4.p_error == pytest.approx(0.5)
    assert g4.own_loss_cp == 960 and not g4.is_trap  # perde 9,6 peões (saturado) contra a melhor defesa
    assert pawns(g4.engine_cp) == "leva mate"
    # agora as Pretas: Dh4# termina a partida — candidato terminal, sem respostas
    mate_board = chess.Board(fen("g4", start=start))
    infos = practical_chances(mate_board, FakeEngine(table), FakeModel({}), k=1)
    assert infos[0].san == "Qh4#" and infos[0].engine_cp == MATE_CP and infos[0].replies == ()
    assert "Fim de partida" in infos[0].explanation and pawns(MATE_CP - 30) == "mate em 3"


def test_best_reply_always_evaluated_even_if_model_ignores_it():
    model = FakeModel({fen("e4"): {"e7e5": 0.6, "f7f6": 0.4}})  # o modelo nem considera c5
    by = {i.san: i for i in practical_chances(chess.Board(), FakeEngine(TABLE), model, moves={"e2e4"})}
    e4 = by["e4"]
    probs = {r.san: r.prob for r in e4.replies}
    assert probs["c5"] == 0 and e4.engine_cp == 20
    assert e4.expected_cp == pytest.approx(0.6 * 30 + 0.4 * 200)
    # com max_replies=2 o modelo abre espaço para a melhor resposta: 1 lance do modelo + c5
    small = practical_chances(chess.Board(), FakeEngine(TABLE), model, moves={"e2e4"}, max_replies=2)
    assert {r.san for r in small[0].replies} == {"c5", "e5"}


def test_explain_against_me_and_formats():
    by, _, _ = run()
    text = explain(by["d4"], against_me=True)
    assert text.startswith("Se você jogar e5 (30%), ele ganha com dxe5 (+3,0).")
    assert pawns(240) == "+2,4" and pawns(-36) == "-0,4" and pawns(0) == "+0,0"
    ends = replace(
        by["d4"], likely_mistake=replace(by["d4"].likely_mistake, punish_uci=None, punish_san=None)
    )
    assert explain(ends).startswith("Se ele jogar e5 (30%), a partida termina (+3,0).")
    quiet = FakeModel({fen("e4"): {"e7e5": 1.0}})
    info = practical_chances(chess.Board(), FakeEngine(TABLE), quiet, moves={"e2e4"})[0]
    assert info.likely_mistake is None and "Nenhuma resposta provável perde 1,5 peão" in info.explanation


def test_trap_budget_respects_clock():
    assert trap_budget(None) == TrapBudget()
    assert trap_budget(10.0) is None  # pouco tempo: não arma nada
    short = trap_budget(21.0)
    assert short is not None and short.time_s == 0.02 and short.max_evals == 17
    assert trap_budget(600.0) == TrapBudget()
    b = TrapBudget()
    assert b.max_evals <= b.k * (1 + b.max_replies)


def test_trap_service_latest_request_wins_and_cancels_previous():
    gate, entered = threading.Event(), threading.Event()

    class SlowEngine(FakeEngine):
        def analyse(self, board, position_id, profile):
            entered.set()
            gate.wait(5)
            return super().analyse(board, position_id, profile)

        def cancel(self):
            gate.set()

    engine = SlowEngine(TABLE)
    done: list[tuple[str, int, bool, str]] = []
    finished = threading.Event()

    def on_done(key, infos, cancelled, error):
        done.append((key, len(infos), cancelled, error))
        if key == "b":
            finished.set()

    progress: list[tuple[str, int, int]] = []
    svc = TrapService(engine, on_done, lambda k, d, n: progress.append((k, d, n)))
    svc.start()
    try:
        svc.submit(TrapRequest("a", chess.Board(), FakeModel(MODEL)))
        assert entered.wait(5)
        svc.submit(TrapRequest("b", chess.Board(), FakeModel(MODEL)))  # cancela "a" (libera o motor)
        assert finished.wait(10)
        assert done[0][0] == "a" and done[0][2] is True
        assert done[-1] == ("b", 3, False, "")
        assert progress and progress[-1][0] == "b" and 0 < progress[-1][1] <= progress[-1][2]
        assert not svc.busy
    finally:
        svc.stop()


# ----------------------------------------------------------------- Armadilheiro
def _root(board: chess.Board, rows: list[Line]) -> EngineAnalysis:
    return FakeEngine({board.fen(): rows}).analyse(board, "r", AnalysisProfile("r", 0.1, len(rows)))


def test_trap_policy_prefers_traps_within_the_level_ceiling():
    from argus.chess.personality import PERSONALITIES, personality

    pers = personality("armadilheiro")
    assert pers.trap_weight > 0 and "armadilhas práticas" in pers.description.lower()
    assert "armadilheiro" in PERSONALITIES
    board = chess.Board()
    analysis = _root(board, ROOT)
    strength = strength_from_value(50)
    model = FakeModel(MODEL)
    pol = TrapPolicy(strength, seed=1, personality=pers, engine=FakeEngine(TABLE), human_model=model)
    bonus = pol.move_bonus(board, analysis)
    assert bonus is not None and pol.searches == 1
    assert bonus["d2d4"] == pytest.approx(84) and bonus["a2a3"] == pytest.approx(400)
    plain = pick_probabilities(weigh_candidates(board, analysis, strength, pers=pers))
    traps = pick_probabilities(weigh_candidates(board, analysis, strength, pers=pers, extra_bonus=bonus))
    assert traps["d2d4"] > plain["d2d4"] and traps["d2d4"] > traps["e2e4"]
    # nível forte: a3 (−1,3) está fora do teto; nenhum desconto o traz de volta
    strong = LEVELS["forte"]
    assert strong.max_loss_cp < 130
    huge = weigh_candidates(board, analysis, strong, pers=pers, extra_bonus={"a2a3": 10_000})
    assert "a2a3" not in {c.move_uci for c in huge}
    pol_strong = TrapPolicy(strong, seed=2, personality=pers, engine=FakeEngine(TABLE), human_model=model)
    picks = {pol_strong.choose(board, analysis).move.uci() for _ in range(200)}  # type: ignore[union-attr]
    assert "a2a3" not in picks and picks <= {"e2e4", "d2d4", "g1f3"}
    assert pol_strong.last_traps and all(i.move_uci != "a2a3" for i in pol_strong.last_traps)
    pol.close()
    assert model.closed


def test_trap_policy_without_engine_or_when_winning_is_a_plain_policy():
    from argus.chess.personality import personality

    board = chess.Board()
    pol = TrapPolicy(strength_from_value(50), seed=1, personality=personality("armadilheiro"))
    assert pol.move_bonus(board, _root(board, ROOT)) is None  # agente do laboratório: sem motor
    assert pol.choose(board, _root(board, ROOT)) is not None and pol.last_traps == []
    winning = [cp("e2e4", 900), cp("d2d4", 850)]
    pol.engine = FakeEngine(TABLE)
    assert pol.move_bonus(board, _root(board, winning)) is None  # já ganhando: só converte
    pol.clock = lambda color: 5.0
    assert pol.move_bonus(board, _root(board, ROOT)) is None  # sem tempo no relógio
    super_level = TrapPolicy(strength_from_value(100), engine=FakeEngine(TABLE))
    assert super_level.move_bonus(board, _root(board, ROOT)) is None  # nível sem escolha


def test_make_policy_and_tournament_build_trap_policies():
    from argus.sandbox.bots import close_policy, make_policy
    from argus.sandbox.tournament import BotSpec, _Policy

    pol = make_policy("custom", 50, "armadilheiro")
    assert isinstance(pol, TrapPolicy) and pol.engine is None and pol.personality.key == "armadilheiro"
    close_policy(pol)
    assert not isinstance(make_policy("custom", 50, "atacante"), TrapPolicy)
    engine = FakeEngine(TABLE)
    tp = _Policy(BotSpec("armadilheiro", 40), None, 3, engine)
    assert tp.trap_policy is not None and tp.trap_policy.engine is engine and tp.policy is tp.trap_policy
    tp.close()
    assert _Policy(BotSpec("muralha", 40), None, 3, engine).trap_policy is None
