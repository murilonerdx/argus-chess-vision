"""Treinador do repertório: caminho até o cartão, sorteio restrito, notas 5/3/1 e troca de modelo."""

from __future__ import annotations

import datetime as dt
import random
import threading
from collections import Counter

import chess
import pytest

from argus.chess.repertoire import Repertoire, key_of
from argus.chess.repertoire_trainer import EndReason, RepertoireTrainer, SessionMode
from argus.chess.srs import DAY
from argus.storage.repertoire_store import RepertoireStore
from tests.unit.repertoire_fakes import FakeHuman, board_after, ucis

START = chess.STARTING_FEN
T0 = dt.datetime(2026, 1, 5, 10, 0).timestamp()
LINES = ("e4 e5 Nf3 Nc6 Bb5", "e4 c5 Nf3 d6 d4", "e4 e6 d4 d5 Nc3")


@pytest.fixture
def setup(tmp_path):
    store = RepertoireStore(tmp_path / "r.sqlite3", clock=lambda: T0)
    rep = Repertoire("Aberto", chess.WHITE)
    for line in LINES:
        rep.add_line(START, ucis(line))
    store.save(rep)
    return store, rep


def _only(board: chess.Board, uci: str) -> FakeHuman:
    m = FakeHuman()
    m.set(board, {uci: 1.0})
    return m


def test_path_from_start_to_target_and_steps(setup):
    store, rep = setup
    trainer = RepertoireTrainer(rep, store, FakeHuman(), rng=random.Random(1))
    target = key_of(board_after("e4 c5 Nf3 d6"))
    for _ in range(10):  # o caminho até o alvo é único: o adversário só pode jogar 1...c5
        line = trainer.plan_line(target)
        assert line.root_fen == START and line.moves == ucis("e4 c5 Nf3 d6 d4")
        assert line.target_ply == 4 and line.end_reason == EndReason.LINE_END
    s = trainer.session_for(target, SessionMode.REVIEW, T0)
    assert sorted(s.steps) == [0, 2, 4] and s.steps[4].key == target and s.steps[4].san == "d4"
    assert s.my_turn() and s.expected() == "e2e4" and s.play_opponent() is None
    assert s.submit("e2e4", T0).correct and s.play_opponent() == "c7c5"
    assert s.board().fen() == board_after("e4 c5").fen()


def test_opponent_replies_follow_model_restricted_to_repertoire(setup):
    store, rep = setup
    model = FakeHuman()
    # d5 é o lance mais provável para o modelo, mas não está no repertório: nunca sai
    model.set(board_after("e4"), {"d7d5": 0.5, "e7e5": 0.3, "c7c5": 0.15, "e7e6": 0.05})
    trainer = RepertoireTrainer(rep, store, model, rng=random.Random(7))
    root = key_of(chess.Board())
    counts = Counter(trainer.plan_line(root).moves[1] for _ in range(1000))
    assert set(counts) == {"e7e5", "c7c5", "e7e6"}
    assert counts["e7e5"] / 1000 == pytest.approx(0.6, abs=0.05)  # 0,3 / (0,3 + 0,15 + 0,05)
    assert counts["c7c5"] / 1000 == pytest.approx(0.3, abs=0.05)
    assert counts["e7e6"] / 1000 == pytest.approx(0.1, abs=0.03)
    # modelo que não conhece a posição: uniforme entre as respostas do repertório
    trainer.set_model(FakeHuman())
    counts = Counter(trainer.plan_line(root).moves[1] for _ in range(900))
    assert all(abs(n / 900 - 1 / 3) < 0.06 for n in counts.values()) and len(counts) == 3


def test_model_can_be_swapped_at_runtime(setup):
    store, rep = setup
    trainer = RepertoireTrainer(rep, store, _only(board_after("e4"), "c7c5"), rng=random.Random(3))
    root = key_of(chess.Board())
    assert {trainer.plan_line(root).moves[1] for _ in range(20)} == {"c7c5"}
    learned = _only(board_after("e4"), "e7e6")  # ex.: modelo aprendido observando adversários
    trainer.set_model(learned)
    assert trainer.model is learned
    assert {trainer.plan_line(root).moves[1] for _ in range(20)} == {"e7e6"}
    s = trainer.new_session(T0)
    assert s is not None and s.moves[:2] == ["e2e4", "e7e6"]
    trainer.close()
    assert not learned.closed  # quem passou o modelo continua dono dele


def test_default_model_is_the_shared_human_model(setup):
    from argus.chess.human_model import BlendModel

    store, rep = setup
    trainer = RepertoireTrainer(rep, store)
    assert isinstance(trainer.model, BlendModel) and "livro" in trainer.model.name
    trainer.close()


def test_grades_first_try_hint_and_error(setup):
    store, rep = setup
    model = FakeHuman()
    model.set(board_after("e4"), {"e7e5": 1.0})
    trainer = RepertoireTrainer(rep, store, model, rng=random.Random(0))
    s = trainer.new_session(T0)
    assert s is not None and s.mode == SessionMode.REVIEW and s.target_key == key_of(chess.Board())
    assert s.moves == ucis("e4 e5 Nf3 Nc6 Bb5") and all(st.new for st in s.steps.values())
    a = s.submit("e2e4", T0)  # de primeira
    assert (a.correct, a.quality, a.recorded) == (True, 5, 5)
    assert s.play_opponent() == "e7e5"
    assert s.hint() == chess.G1  # dica: a casa da peça a mover
    a = s.submit("g1f3", T0)
    assert (a.quality, a.recorded) == (3, 3)
    s.play_opponent()
    a = s.submit("f1c4", T0)  # errado: nota 1 registrada uma vez, continua na mesma vez
    assert (a.correct, a.quality, a.recorded, a.expected_san, a.played_san) == (False, 1, 1, "Bb5", "Bc4")
    assert "Bb5" in a.message and not s.finished
    assert s.submit("f1c4", T0).recorded is None  # o 2º erro não registra de novo
    a = s.submit("f1b5", T0)
    assert (a.correct, a.quality, a.recorded) == (True, 1, None) and s.finished
    assert "1 de primeira, 1 com dica, 1 com erro" in s.summary()
    grades = [(r.key, r.grade) for r in store.reviews(trainer.rep_id)]
    assert grades == [
        (key_of(chess.Board()), 5),
        (key_of(board_after("e4 e5")), 3),
        (key_of(board_after("e4 e5 Nf3 Nc6")), 1),
    ]
    card = store.card(trainer.rep_id, key_of(chess.Board()))
    assert card is not None and card.reps == 1 and card.due == pytest.approx(T0 + DAY)
    # SM-2, passo 7: o que ficou abaixo de 4 é repetido hoje (sem mexer no agendamento)
    assert trainer.relearn == [key_of(board_after("e4 e5")), key_of(board_after("e4 e5 Nf3 Nc6"))]
    with pytest.raises(RuntimeError):
        s.submit("e2e4", T0)


def test_queue_new_limit_relearn_ahead_and_next_day(setup):
    store, rep = setup
    trainer = RepertoireTrainer(rep, store, FakeHuman(), rng=random.Random(2), new_per_day=2)
    assert trainer.due_count(T0) == 2  # 7 cartões novos, 2 por dia
    target, mode = trainer.next_target(T0)
    assert target == key_of(chess.Board()) and mode == SessionMode.REVIEW  # o mais raso primeiro
    store.grade(trainer.rep_id, target, 5, T0)
    k2 = key_of(board_after("e4 e5"))
    store.grade(trainer.rep_id, k2, 5, T0)
    assert trainer.due_count(T0) == 0  # limite de novos do dia atingido
    trainer.relearn = [k2]
    assert trainer.next_target(T0) == (k2, SessionMode.RELEARN)
    s = trainer.session_for(k2, SessionMode.RELEARN, T0)
    s.submit("e2e4", T0)
    s.play_opponent()
    a = s.submit("g1f3", T0)  # reforço: acerto de primeira tira da lista e nada é registrado
    assert a.recorded is None and trainer.relearn == []
    assert len(store.reviews(trainer.rep_id)) == 2
    # nada vencido nem para reforçar: adianta o mais próximo de vencer
    target, mode = trainer.next_target(T0)
    assert mode == SessionMode.AHEAD and target in (key_of(chess.Board()), k2)
    s = trainer.session_for(target, mode, T0)
    if s.steps[0].key == target:
        assert s.submit("e2e4", T0).recorded is None  # adiantado: acerto não mexe no SM-2
    # dia seguinte: as revisões vencidas vêm antes dos novos
    t1 = T0 + DAY
    queue = trainer.queue(t1)
    assert [c.key for c in queue[:2]] == [key_of(chess.Board()), k2] and len(queue) == 4
    assert all(not c.is_new for c in queue[:2]) and all(c.is_new for c in queue[2:])


def test_unprepared_reply_and_limits(setup):
    store, rep = setup
    rep.add_line(START, ucis("e4 d5"))  # resposta conhecida sem o seu lance
    store.save(rep)
    root = key_of(chess.Board())
    trainer = RepertoireTrainer(rep, store, _only(board_after("e4"), "d7d5"))
    s = trainer.session_for(root, SessionMode.REVIEW, T0)
    assert s.end_reason == EndReason.UNPREPARED and s.unprepared_fen == board_after("e4 d5").fen()
    assert s.moves == ucis("e4 d5") and sorted(s.steps) == [0]
    s.submit("e2e4", T0)
    assert s.play_opponent() == "d7d5" and s.finished and "ainda não preparou" in s.summary()
    # max_after limita quantos lances seus vêm depois do alvo
    short = RepertoireTrainer(rep, store, _only(board_after("e4"), "e7e5"), max_after=1)
    s = short.session_for(root, SessionMode.REVIEW, T0)
    assert s.moves == ucis("e4 e5 Nf3") and s.end_reason == EndReason.LIMIT
    with pytest.raises(ValueError):
        RepertoireTrainer(Repertoire("sem id", chess.WHITE), store)


def test_stale_cards_are_ignored(setup):
    store, rep = setup
    trainer = RepertoireTrainer(rep, store, FakeHuman())
    assert len(trainer.cards()) == 7
    rep.add_line(START, ucis("e4 e5 Bc4"), replace=True)  # ainda não salvo: cartão antigo não vale
    assert key_of(board_after("e4 e5")) not in trainer.cards()
    store.save(rep)
    assert trainer.cards()[key_of(board_after("e4 e5"))].move_uci == "f1c4"


def _play(s, now, wrong_at: str | None = None) -> None:
    """Joga a sessão inteira de primeira, com um erro (lance legal qualquer) na vez ``wrong_at``."""
    while not s.finished:
        st = s.current_step()
        if st is None:
            s.play_opponent()
            continue
        if st.key == wrong_at and st.errors == 0:
            other = next(m.uci() for m in s.board().legal_moves if m.uci() != st.move_uci)
            s.submit(other, now)
        s.submit(st.move_uci, now)


def test_one_sm2_grade_per_card_per_day(tmp_path):
    """M3: quatro linhas no mesmo dia passam por 1.e4 vencido e você erra em todas — um lapso
    e uma revisão SM-2 só (o resto vira treino sem agendamento), não uma sanguessuga."""
    store = RepertoireStore(tmp_path / "r.sqlite3", clock=lambda: T0)
    rep = Repertoire("r", chess.WHITE)
    for line in (*LINES, "e4 d5 exd5 Qxd5 Nc3"):
        rep.add_line(START, ucis(line))
    store.save(rep)
    trainer = RepertoireTrainer(rep, store, FakeHuman(), rng=random.Random(0))
    root = key_of(chess.Board())
    store.grade(trainer.rep_id, root, 5, T0)
    store.grade(trainer.rep_id, root, 5, T0 + DAY)  # aprendido: repetições 2, intervalo 6
    day7 = T0 + 7 * DAY
    for i in range(4):
        now = day7 + i * 60
        key, mode = trainer.next_target(now)
        s = trainer.session_for(key, mode, now)
        assert s.steps[0].key == root and s.steps[0].graded_today == (i > 0)
        _play(s, now, wrong_at=root)
    card = store.card(trainer.rep_id, root)
    assert card is not None and (card.lapses, card.reps, card.leech) == (1, 0, False)
    assert [r.grade for r in store.reviews(trainer.rep_id, day7) if r.key == root] == [1]
    # outro treinador (ex.: a página reaberta) também respeita a nota já dada hoje
    other = RepertoireTrainer(rep, store, FakeHuman(), rng=random.Random(1), now=day7)
    s = other.session_for(key_of(board_after("e4 e5")), SessionMode.REVIEW, day7 + 600)
    assert s.steps[0].graded_today and not s.steps[0].gradable
    a = s.submit("e2e4", day7 + 600)
    assert a.correct and a.recorded is None
    assert store.card(trainer.rep_id, root) == card  # nada mudou no agendamento
    # no dia seguinte vale de novo
    s = other.session_for(root, SessionMode.REVIEW, day7 + DAY)
    assert s.submit("e2e4", day7 + DAY).recorded == 5


def test_ahead_rotates_targets(setup):
    """M4: sem nada vencido, cada "próxima linha" adiantada treina um alvo diferente."""
    store, rep = setup
    trainer = RepertoireTrainer(rep, store, FakeHuman(), rng=random.Random(0))
    while (target := trainer.next_target(T0)) and target[1] == SessionMode.REVIEW:
        _play(trainer.session_for(target[0], target[1], T0), T0)
    assert trainer.due_count(T0) == 0
    targets = []
    for _ in range(len(trainer.cards()) + 1):
        key, mode = trainer.next_target(T0)
        assert mode == SessionMode.AHEAD
        targets.append(key)
        _play(trainer.session_for(key, mode, T0), T0)
    assert len(set(targets[:-1])) == len(trainer.cards()) == 7  # todos antes de repetir
    assert targets[-1] == targets[0]  # e então recomeça o rodízio


def test_relearn_survives_a_new_trainer(setup):
    """M4: o reforço do dia vem do banco (notas e treinos de hoje), não só da memória."""
    store, rep = setup
    root = key_of(chess.Board())
    a = RepertoireTrainer(rep, store, FakeHuman(), rng=random.Random(0))
    s = a.session_for(root, SessionMode.REVIEW, T0)
    s.submit("d2d4", T0)  # erro: nota 1 registrada, vai para o reforço
    s.submit("e2e4", T0)
    s.play_opponent()
    step = s.current_step()
    assert step is not None
    s.hint()
    assert s.submit(step.move_uci, T0).recorded == 3  # com dica: também precisa de reforço
    assert a.relearn == [root, step.key]
    b = RepertoireTrainer(
        rep, store, FakeHuman(), rng=random.Random(0), now=T0 + 60
    )  # ex.: trocou de repertório
    assert b.relearn == a.relearn
    r = b.session_for(root, SessionMode.RELEARN, T0 + 120)
    assert r.submit("e2e4", T0 + 120).recorded is None  # reforço de primeira: sai da lista
    c = RepertoireTrainer(rep, store, FakeHuman(), now=T0 + 180)
    assert c.relearn == a.relearn[1:]
    assert len(store.reviews(c.rep_id)) == 2  # o reforço não mexe no SM-2
    assert RepertoireTrainer(rep, store, FakeHuman(), now=T0 + DAY).relearn == []  # é só do dia


def test_due_counts_without_ordering_by_depth(setup, monkeypatch):
    """L11: contar vencidos (botão, a cada lance certo) não calcula a profundidade das posições."""
    store, rep = setup
    trainer = RepertoireTrainer(rep, store, FakeHuman(), new_per_day=5)
    store.grade(trainer.rep_id, key_of(chess.Board()), 5, T0 - DAY)
    expected = (1, 5)  # 1.e4 venceu hoje; 6 novos, 5 por dia
    assert len(trainer.queue(T0)) == sum(expected)
    monkeypatch.setattr(Repertoire, "depths", lambda self: pytest.fail("depths() só para contar"))
    assert trainer.due_counts(T0) == expected and trainer.due_count(T0) == 6


def test_closed_maia_model_never_reopens_lc0(monkeypatch):
    """M1: depois de ``close`` nenhuma consulta (nem a de uma thread que já estava no meio)
    recria o lc0 — antes, o próximo ``policy`` abria um processo que ninguém fechava."""
    import argus.chess.maia as maia
    from argus.chess.human_model import MaiaModel

    made: list[object] = []
    entered, release = threading.Event(), threading.Event()

    class FakeClient:
        def __init__(self, rating: int) -> None:
            self.closed = False
            made.append(self)

        def policy(self, board: chess.Board) -> dict[str, float]:
            entered.set()
            assert release.wait(10)
            return {"e2e4": 1.0}

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(maia, "MaiaClient", FakeClient)
    model = MaiaModel(1500)
    out: list[dict[str, float]] = []
    t = threading.Thread(target=lambda: out.append(model.reply_distribution(chess.Board())))
    t.start()
    assert entered.wait(10)
    closer = threading.Thread(target=model.close)  # espera a consulta em andamento terminar
    closer.start()
    release.set()
    t.join(10)
    closer.join(10)
    assert out == [{"e2e4": 1.0}] and len(made) == 1 and made[0].closed  # type: ignore[attr-defined]
    assert model.reply_distribution(chess.Board()) == {} and len(made) == 1  # não reabre
