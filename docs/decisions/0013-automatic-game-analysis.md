# ADR 0013 — Análise automática de partidas e plano de treino

**Status:** aceito · 2026-10-14

**Contexto.** O ARGUS já julgava lances durante uma sessão (`chess/coach.py`, `chess/summary.py`),
mas não havia como revisar partidas já jogadas em lote nem transformar os erros recorrentes em
treino. Pedido: importar PGN (arquivo, colado ou histórico local), analisar com o Stockfish, mostrar
pontos fracos por fase, por tipo de erro e por abertura e montar um plano de treino com exercícios.

**Decisão.** Pacote novo `argus.analysis` (sem Qt) e página **Análise** (`ui/pages/analysis_page.py`),
reaproveitando o que já existia:

| Peça | Onde | Reaproveita |
|---|---|---|
| Uma partida → `GameReport` | `analysis/game_report.py::analyze_game` | `StockfishClient.analyse`, `coach.review_move`, `move_tags`, `summary.summarize`, `openings.identify`, `strength.line_value` |
| Vários jogos → `BatchReport` | `analysis/batch.py` (`analyze_pgn_text`/`_file`, `scan_players`) | cache por posição compartilhado entre partidas |
| Plano de treino | `analysis/training.py::training_plan` | `ProgressStore.add_puzzle(theme, rating, solution)`, `human_model.HumanModel`/`MaiaModel` |
| Relatório | `analysis/export.py` (Markdown e HTML autocontido, com gráfico SVG) | — |
| Material/SEE | `analysis/tactics.py` | lances legais do python-chess |

Cada posição da linha principal é analisada **uma vez** (a análise depois do lance N é a de antes do
lance N+1), com o histórico completo para o motor ver repetições. Posições finais (mate, afogamento)
não vão ao motor.

**Perda efetiva.** Avaliações limitadas a ±1000 cp antes da subtração (convenção do ACPL: +25 → +12
não é erro). Mates seguem a regra do Lichess: perder um mate e continuar acima de +10 = 100 cp
(imprecisão), acima de +7 = 200 (erro), senão erro grave; permitir mate a partir de −10/−7 é
simétrico. Se a linha MultiPV do próprio lance jogado prova um mate, o mate não foi perdido (só o
horizonte da busca seguinte). A qualidade exibida é `coach.classify_loss` dessa perda — igual à de
`review_move` sempre que as duas avaliações ficam dentro de ±10 peões. A precisão continua a do
`summary.summarize` (fórmula pública do Lichess) sobre as avaliações brutas.

**Fases** (posição antes do lance): abertura se ainda no livro de aberturas; senão **final** se o
material de peças (sem reis e peões; C/B 3, T 5, D 9) somar ≤ 13 nos dois lados **ou** cada lado
tiver ≤ 2 peças maiores/menores; senão abertura até o 20º meio-lance da partida (contado pelo número
do lance, então PGNs que começam no meio do jogo funcionam); senão meio-jogo. Ex.: D+T contra D+T é
final (2 peças por lado); T+B+C contra T é meio-jogo pela regra (16 pontos, um lado com 3 peças).

**Categorias** (só com perda efetiva ≥ 80 cp), em ordem de prioridade:

1. **mate perdido** — havia mate forçado e o lance o deixou escapar;
2. **tática perdida** — perda ≥ 150 e o melhor lance era garfo, cravada, mate ou sacrifício
   (`move_tags`), captura com SEE ≥ 1 peão, ou a linha do motor ganha ≥ 2 peões de material
   (pega ataques descobertos/espetos que as etiquetas não veem). Não conta se o lance jogado captura
   na mesma casa (viu a tática, escolheu a peça errada);
3. **peça pendurada** — a melhor resposta do adversário é uma captura e o saldo "material do meu
   lance − SEE da captura dele" é ≤ −200 cp (BxC recapturado é troca, não pendurada);
4. **erro de abertura / erro de final / imprecisão posicional** — pela fase.

**Plano de treino.** Fase mais fraca = maior perda média por lance entre fases com ≥ 4 lances;
erro mais frequente = categoria com mais ocorrências; abertura a revisar = família com ≥ 2 partidas e
aproveitamento < 50 %. Cada lance com perda ≥ 150 cp vira exercício (`source="análise"`,
`theme=<categoria>`): vale o melhor lance e as linhas MultiPV a até 50 cp; num mate perdido a sequência
de mate vai em `solution`. A posição repetida é ignorada pelo banco (o plano diz "já existia").

**Dificuldade do exercício (estimativa).** Com Maia instalada: para cada rede (1100/1500/1900) a
probabilidade `p` de jogar um lance aceito é tratada como chance de acerto de um jogador daquele
rating e, pela fórmula do Elo, `R = r + 400·log10((1−p)/p)` (p limitado a 3–97 %); o rating é a média.
Sem Maia: `1900 − 300·log2(perda/150)` limitado a 900–1900. **Nenhuma das duas fórmulas foi validada
contra taxas reais de acerto**; são o chute inicial que o treino ajusta.

**Interface.** Entrada logo após "Jogar & Treinar". Análise e plano rodam em threads daemon com um
`StockfishClient` próprio (fechado ao terminar); sinais Qt levam progresso/resultado à UI; **Parar**
marca o evento e chama `cancel()` do motor. Preferências novas ficam em `settings.extra`
(`analysis_time_s`, `analysis_max_games`, `analysis_player`, `analysis_use_maia`).

**Escopo / fair play.** Só partidas já jogadas que o usuário importa (arquivo, texto colado ou o
histórico local do próprio ARGUS). Nada é desenhado sobre tabuleiros de terceiros, nada clica nem
joga em outras janelas.

**Medições (esta máquina: 4 CPUs compartilhadas com outros processos, Stockfish 16).**

* 5 partidas de `docs/benchmarks/sandbox-100/games.pgn` (jogador "ARGUS"), 0,1 s por posição,
  MultiPV 2, 2 threads: 318 posições em 33,0 s (0,104 s/posição); a mesma análise de novo, pelo
  cache, levou 0,41 s.
* Parar no meio de uma análise de 3 s por posição: o relatório parcial voltou em 0,40 s
  (`tests/integration/test_analysis_stockfish.py`).
* Maia (rede pura, `nodes=1`, determinística): na posição do mate do pastor, P(Qxf7#) = 0,604 /
  0,593 / 0,790 para 1100/1500/1900 → rating 1377; na Alekhine após 2.e5, P(Nd5) = 0,352 / 0,554 /
  0,669 → 1482.

**Limitações.** Com 0,1 s por posição a busca é rasa: o mesmo lance pode mudar de categoria com
mais tempo. As categorias são regras explicáveis, não um classificador treinado; "peça pendurada" só
vê a 1ª resposta do motor. O livro (lichess-org/chess-openings) não cobre Chess960; variantes
(atômico etc.) são puladas. O histórico local não guarda nomes de jogadores: escolhe-se a cor. O
cache vive só enquanto a página está aberta.

**Evidência.** `tests/unit/test_analysis_core.py` (fases, perda efetiva, SEE, categorias com motor
falso, cache, cancelamento, variantes), `tests/unit/test_analysis_report.py` (agregados, tendência,
plano e exercícios no `ProgressStore`, dificuldade, exportação), `tests/integration/test_analysis_stockfish.py`
(Stockfish real: 4.Qf3 = mate perdido, 2…Ng4 = peça pendurada; Maia), `tests/e2e/test_analysis_page.py`
(página offscreen: importar, analisar, navegar, plano, exportar, Parar e histórico).
