# ADR 0008 — Lances candidatos com probabilidades e tipos de jogada

**Status:** aceito · 2026-10-14

**Contexto.** O treinador mostrava um único lance ("SUA VEZ — jogue X"). Pedido: ver a
probabilidade de cada lance, vários tipos de jogada e escolher.

**Decisão.**

* O Stockfish passa a informar **V/E/D** por linha (`UCI_ShowWDL`), guardado em `EngineLine.wdl`.
  É o modelo do próprio motor (supõe jogo no nível do motor — por isso mostra muito empate em
  posições equilibradas); a UI explica isso e mostra também a **pontuação esperada** pela curva
  de avaliação do Lichess (`1/(1+e^(-0,00368208·cp))`).
* `argus.chess.move_tags`: tipos por regras explícitas de python-chess (xeque-mate, xeque,
  captura, troca, sacrifício/deixa peça atacada, promoção, roque, ataque ao rei,
  desenvolvimento, avanço de peão, peão passado, lance tranquilo). Heurística: não vê cravadas
  nem raios-X.
* `argus.chess.candidates`: cada linha MultiPV vira um candidato (avaliação, perda, qualidade,
  V/E/D, tipos, plano). `style_options` dá uma sugestão por tipo — **melhor**, **mais seguro**
  (menor chance de derrota, perdendo ≤ 0,8 peão), **agressivo** (forçante, ≤ 1,5 peão) e
  **posicional** (≤ 1 peão), preferindo lances diferentes entre si quando existem.
* Monitor: painel "Suas opções de lance"; clicar troca a seta e o plano; "Opções de lance"
  ajusta o MultiPV (1–8) ao vivo.
* Laboratório: o painel mostra a **chance de o nível do agente sortear** cada lance; novo nível
  **"Você escolhe"** — o agente espera (`SessionController.choose_move`) e executa o lance
  clicado, com as mesmas travas do executor; escolha fora da posição aguardada é ignorada.
  **Estilo do agente** (Equilibrado/Agressivo/Posicional) dá +30 cp aos tipos do estilo entre os
  lances já aceitos pelo nível (não vale para o Super inteligente).

**Evidência.** `tests/unit/test_candidates.py` (tipos, curva, perspectiva das Pretas, V/E/D,
opções distintas, probabilidades de sorteio = frequência observada ±3 pp, estilo),
`tests/integration/test_stockfish.py::test_wdl_and_candidates_from_real_engine`,
`tests/e2e/test_gui_smoke.py::test_monitor_lists_candidates_and_follows_choice`,
`tests/e2e/test_sandbox_e2e.py::test_gui_you_choose_mode_executes_selected_candidate` (o agente
não joga até a escolha e executa exatamente o 2º candidato).
