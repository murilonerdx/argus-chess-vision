"""Laboratório com a mistura de lances: agente e adversário misturam lances e a narração diz a fonte."""

from __future__ import annotations

import pytest

from argus.chess.move_mix import MixPolicy, Source
from tests.e2e.test_lab_fun import _wait, _window

pytestmark = [pytest.mark.stockfish, pytest.mark.slow]


def test_lab_mix_bots_play_and_say_where_each_move_came_from(qgui) -> None:
    win, page = _window(qgui)
    try:
        # estilos explícitos: o Laboratório lembra o último (ex.: um espelho escolhido noutro teste), e
        # espelhos de propósito não usam a mistura
        page.agent_pers.setCurrentIndex(page.agent_pers.findData("equilibrado"))
        page.opp_pers.setCurrentIndex(page.opp_pers.findData("equilibrado"))
        page.agent_level.setCurrentIndex(page.agent_level.findData("custom"))
        page.agent_strength.setValue(70)
        page.opp_level.setCurrentIndex(page.opp_level.findData("custom"))
        page.opp_strength.setValue(50)
        page.mix_on.setChecked(True)
        page.mix_spins["very_good"].setValue(40)
        page.mix_spins["learned"].setValue(20)
        page.mix_spins["reasonable"].setValue(40)
        assert page.settings.extra["move_mix"] == {
            "on": True,
            "very_good": 40,
            "learned": 20,
            "reasonable": 40,
        }
        page.start_agent()
        ctrl = win.sessions.controller
        assert ctrl is not None and page.agent_running
        agent = ctrl.config.move_policy
        assert isinstance(agent, MixPolicy) and "mistura" in agent.label
        assert page.opponent is not None and isinstance(page.opponent.policy, MixPolicy)
        assert not page.mix_on.isEnabled()  # configuração travada durante a partida
        assert _wait(qgui, lambda: ctrl.verified_moves >= 4, 90), page.agent_msg.text()
        played = sum(agent.counts.values()) + sum(page.opponent.policy.counts.values())
        assert played >= 4
        sources = {s.value for s in Source}
        last = agent.last_choice
        assert last is not None and last.source in sources
        assert _wait(qgui, lambda: "[lance " in page.narration.text(), 10), page.narration.text()
        assert page.game.stats.rejected_actions == 0
    finally:
        win.sessions.stop()
        win.close()
