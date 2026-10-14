# ADR 0009 — Setas coloridas, livro de aberturas, Planejador e acompanhamento de plano

**Status:** aceito · 2026-10-14

**Contexto.** Pedidos: cada opção de lance com cor e probabilidade no tabuleiro; montar as
próprias jogadas e ver o motor recalcular; listar jogadas conhecidas ("jogada encontrada");
mostrar num gráfico se o plano ainda vale ou se foi contrariado.

**Decisão.**

* **Setas por candidato** (`ChessBoardWidget.set_arrows` / `BoardArrow`): uma cor fixa por posição
  na lista (ciano, laranja, roxo, verde, amarelo, azul, rosa, cinza), rótulo = pontuação
  esperada; a escolhida fica em destaque. No Laboratório **não** há setas sobre o tabuleiro
  observado pela visão (atrapalhariam o reconhecimento).
* **Livro de aberturas**: `assets/openings/*.tsv` de lichess-org/chess-openings (CC0, commit
  fixo, SHA256 em `assets/openings/README.md`). Índice por posição (EPD), então transposições
  contam. Carregado em segundo plano (~2–3 s) ao abrir a janela. Usos: nome da abertura e
  "jogada encontrada" no Monitor, lista de **jogadas conhecidas** (lances que seguem linhas
  nomeadas) e a etiqueta "jogada conhecida → nome" nos candidatos.
* **Planejador** (nova página): tabuleiro de análise do próprio app; você joga os lances dos
  dois lados; cada posição da linha é analisada em sequência (a atual primeiro). Mostra a
  avaliação do seu lance, a melhor resposta, a melhor continuação, candidatos com setas, jogadas
  conhecidas e o gráfico da linha. "Jogar a melhor resposta", "Completar a linha", voltar/avançar,
  FEN e "Posição do Monitor".
* **Plano** (`argus.chess.plan`): sequência de lances a partir de uma posição. Vem da opção
  escolhida no Monitor ("Acompanhar") ou do Planejador ("Usar como plano"). `PlanTracker`
  localiza a posição inicial na partida (por EPD) e informa: aguardando / seguindo (n/m) /
  concluído / **o adversário saiu do plano (contra-jogada)** / você saiu do plano.
  `verdict` compara a avaliação atual com o valor prometido: ainda vale (≥ −0,5), perdeu força
  (≥ −1,5), contrariado (< −1,5) ou melhor que o previsto (≥ +1,0).
* **Gráfico** (`EvalChart`): avaliação por lance na sua perspectiva, linha tracejada laranja com o
  valor prometido, marcações "plano" e "desvio"; escala automática entre ±1,5 e ±5 peões.

**Limites honestos.** Nomes de aberturas em inglês (como na fonte). O valor "prometido" de um plano
é a avaliação do motor no momento em que o plano foi criado, no tempo configurado — não uma
garantia. Lances muito rápidos podem deixar pontos sem avaliação no gráfico (nunca se inventa
avaliação).

**Evidência.** `tests/unit/test_plan_openings.py`, `tests/e2e/test_planner_and_plan.py`
(Planejador avalia "Seu lance d4", reconhece a Siciliana, completa a linha e envia o plano;
Monitor observando um tabuleiro renderizado: "seguindo o plano (1/3)" → "o adversário saiu do
plano (contra-jogada): jogou c5 em vez de e5", marcação no ply 2) e
`tests/e2e/test_gui_smoke.py::test_monitor_lists_candidates_and_follows_choice` (setas).
