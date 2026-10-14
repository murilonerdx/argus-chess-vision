# ADR 0007 — Níveis de força e aprendizado no Laboratório

**Status:** aceito · 2026-10-14

**Contexto.** O agente do laboratório jogava sempre a melhor linha do Stockfish e o adversário
só tinha o `Skill Level` nativo. Pedido: escolher níveis (inclusive manter o "super
inteligente"), ver vitórias/derrotas por nível e aprender com as partidas.

**Decisão.**

* `argus.chess.strength`: quatro níveis — Iniciante, Convencional, Forte, Super inteligente. A
  análise MultiPV é a mesma; o nível **sorteia** entre as linhas com peso
  `exp(-perda/temperatura)` e um teto de perda por lance. Super inteligente = sempre a linha 1.
  O mesmo código serve ao agente (via `ControllerConfig.move_policy`) e ao adversário
  (`StockfishOpponent(strength=...)`), então os níveis são comparáveis entre si. O `Skill
  Level` nativo continua disponível para o adversário.
* `argus.storage.learning.LearningStore` (SQLite local): cada partida do laboratório em que o
  agente jogou grava o placar por par de níveis, a perda média do agente (das avaliações do modo
  treinador) e, para os primeiros 30 meios-lances, o resultado de cada lance do ponto de vista
  de quem o jogou (inclusive os do adversário). Na escolha, um lance com histórico vencedor
  recebe um "desconto" na perda (até 60/40/20 cp conforme o nível, ponderado por
  `n/(n+2)`); um lance com histórico perdedor é penalizado. O desconto **só reordena candidatos
  já aceitos pelo teto do nível** — nunca libera um lance pior. É estatística de aberturas,
  não um modelo de IA.

**Fora do escopo, por decisão.** Os níveis existem só no laboratório (o modo Observação/treinador
sempre mostra a melhor linha). Não há atraso artificial, imitação de tempo de reflexão,
calibração contra métricas de detecção (concordância com motor, padrões de tempo etc.) nem
execução em telas de terceiros — ver `docs/security_and_fair_play.md`.

**Evidência.**

* `tests/unit/test_strength_learning.py`: Super = sempre a melhor linha; teto de perda respeitado;
  perda média estritamente crescente Forte < Convencional < Iniciante; perspectiva das Pretas e
  linhas de mate; histórico favorece lances vencedores sem furar o teto; SQLite por transposição.
* `tests/e2e/test_sandbox_e2e.py::test_gui_agent_level_and_learning_record` (nível escolhido na
  GUI chega ao agente e ao adversário; fim de partida entra no placar) e
  `::test_headless_levels_and_learning` (partida completa por visão com nível + aprendizado,
  0 ações ilegais).
* `scripts/strength_ladder.py` → `docs/benchmarks/strength/ladder.md`: round-robin entre níveis.
  Não é medida de Elo; os rótulos não prometem rating.
