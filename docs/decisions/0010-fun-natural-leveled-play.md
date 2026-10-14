# ADR 0010 — Jogo mais divertido, variado e nivelado (laboratório e treino)

**Status:** aceito · 2026-10-14

**Contexto.** Pedido: bots nivelados (ganhar umas, perder outras), jogadas mais variadas e
naturais, personalidades, modos de treino e mais "vida" na interface. A medição anterior
(`docs/benchmarks/strength/ladder.md`) mostrou degraus grandes entre os 4 níveis fixos.

**Decisão.**

| Recurso | Onde | Como |
|---|---|---|
| Força contínua 0–100 | `chess/strength.py::strength_from_value` | interpola temperatura, teto de perda e nº de linhas; 100 = Super inteligente |
| Jogo natural | `position_difficulty`, `time_pressure_factor` | temperatura ×0,25 em lances óbvios (recaptura/xeque com única boa), ×1,4 em posições com ≥ 4 lances próximos, ×1,3 em tática escondida, ×1,25–1,6 com pouco tempo |
| Personalidades | `chess/personality.py` | descontos (cp) por tipo de lance, risco (V/E/D), gambitos do livro, trocas quando à frente; escalados pela força e limitados a 150 cp; nunca furam o teto de perda |
| Rival | `ProgressStore.human_moves` + `rival_bonus` | prefere lances que levam a posições onde VOCÊ costuma errar (seus lances do Monitor e do Laboratório) |
| Maia 1100/1500/1900 | `chess/maia.py` (lc0, `nodes=1`, `VerboseMoveStats`) | sorteia pela probabilidade de uma pessoa daquele rating jogar o lance (top-p 0,95) |
| Nivelamento automático | `adapt_strength` | após cada partida, ±12 pontos de força na direção de 50% |
| Rating local, conquistas, exercícios | `storage/progress.py`, página Jogar & Treinar | Elo K=32/20; 11 conquistas; erros seus viram exercícios (aceita lances a ≤ 0,5 peão do melhor) |
| Torneio de personalidades | `sandbox/tournament.py` | todos contra todos sem visão, em segundo plano, cancelável |
| Relógio, vantagem, Chess960 | `sandbox/clock.py`, `SandboxGame` | bandeira, incremento; vantagem: o agente joga sem a peça; 960 **sem roque** (simplificação) |
| Adivinhe o lance / Desafio do plano | `chess/minigames.py`, Planejador | 3/1 pontos; o bot procura o desvio mais forte do adversário no seu plano |
| Narração, resumo, animação, sons | `chess/narration.py`, `chess/summary.py`, widget, `ui/sounds.py` | precisão pela fórmula pública do Lichess; sons gerados (só Windows via `winsound`) |

**Tempo dos bots.** Com relógio, o adversário recebe um orçamento de busca REAL proporcional ao
tempo restante (mais tempo → busca mais funda). Não há espera artificial nem imitação de tempo de
reflexão; a "pressão de tempo" só aumenta a chance de erro na escolha.

**Escopo.** Tudo isso vale no laboratório, no Planejador e no treino do próprio app. Nada joga
em telas de outros jogos ou sites (ver `docs/security_and_fair_play.md`).

**Evidência.** `tests/unit/test_fun_core.py`, `test_clock_starts.py`, `test_minigames_sounds.py`,
`tests/integration/test_maia_tournament.py`, `tests/e2e/test_lab_fun.py`, `test_play_page.py`,
`test_planner_and_plan.py`; medições em `docs/benchmarks/bots/ladder.md`.
