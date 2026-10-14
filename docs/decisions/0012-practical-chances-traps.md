# ADR 0012 — Chances práticas: armadilhas contra um modelo humano (expectimax)

**Status:** aceito · 2026-10-14

**Contexto.** O Stockfish avalia cada lance supondo a resposta PERFEITA. Contra pessoas, um lance
que deixa a resposta natural perdedora vale mais na prática do que a avaliação do motor diz — é a
ideia de uma armadilha. A base comum `chess/human_model.py` já dá a probabilidade de cada resposta
humana (Maia, livro, os seus lances, misturas). Pedido: medir isso, mostrar no Planejador e criar
uma personalidade de bot que prefira armar armadilhas.

**Decisão — algoritmo (`src/argus/chess/traps.py::practical_chances`).** Expectimax de 2
meios-lances, do ponto de vista de quem joga ("eu"):

1. candidatos = MultiPV `k` (6) do motor; ficam de fora os que perdem mais de `max_own_loss_cp`
   (80) para o melhor na raiz (`include` força lances extras, `moves` restringe);
2. para cada candidato P1: respostas = `top_p(modelo(P1), 0,95, max_replies=8)`. Se o modelo não
   conhece a posição (distribuição vazia), as respostas são as `fallback_replies` (4) linhas do
   motor com softmax sobre a perda, temperatura 100 cp (suposição, não calibrada) — e o resultado é
   marcado `fallback`;
3. a posição depois de P1 é avaliada (MultiPV 1) só para achar a melhor resposta do motor, que entra
   SEMPRE (probabilidade 0 se o modelo não a considera; se o modelo já tem `max_replies` lances, o
   menos provável sai para dar lugar a ela);
4. cada resposta P2 é avaliada pelo motor na posição resultante (MultiPV 1, minha vez): o valor é o
   da minha melhor continuação, cujo 1º lance é a punição. Mate/empate na própria jogada são
   resolvidos sem motor (`±MATE_CP`/0);
5. `engine_cp` = mínimo sobre as respostas avaliadas (minimax); `expected_cp` = Σ p·v; `gain_cp` =
   `expected_cp − engine_cp` (≥ 0); `p_error` = Σ p das respostas que perdem ≥ 150 cp para a melhor;
   `likely_mistake` = o erro mais provável (resposta, prob., punição, valor e ganho);
   `practical_cp = engine_cp + risk·gain_cp` (risco 0,5 no Planejador); ordenação por `practical_cp`;
6. **armadilha** (`is_trap`): `p_error ≥ 0,25`, `gain_cp ≥ 80` e o lance perde ≤ 50 cp para o
   melhor candidato (pelo `engine_cp` de cada um).

Mates entram como `MATE_CP` (`strength.line_value`), mas na esperança cada valor satura em ±10
peões: ganhar a dama e dar mate valem o mesmo "ganho decisivo", e um mate improvável não domina a
média. **Complexidade:** no pior caso, sem cache, `1 + k·(1 + max_replies)` avaliações (55 com os
valores padrão). Há cache por FEN (o `position_id` guarda quantas linhas foram pedidas; o
histórico de repetições é ignorado), orçamento `max_evals` e cancelamento por `threading.Event`
checado antes e depois de cada avaliação — cancelada, a busca devolve só os candidatos já
calculados (`partial` marca os que perderam respostas).

**Planejador (`ui/components/traps_panel.py`, `ui/pages/planner_page.py`).** Painel "Armadilhas
práticas": quem responde = Maia 1100/1500/1900 (se instalado), "Você" (`traps.you_model`: seus
lances de `ProgressStore.human_replies` a partir de 2 registros, peso 2, + Maia do seu rating local
+ livro) ou "Livro de aberturas"; quem arma = "Para mim" ou "Do adversário (contra mim)" — este
último é o par natural do modelo "Você": mostra, na vez do adversário, os lances que costumam pegar
VOCÊ. O cálculo roda em `traps.TrapService` (thread daemon, Stockfish PRÓPRIO de 1 thread, fechado
em `shutdown`) só quando é a vez do lado escolhido e a análise principal daquela posição terminou;
mudar de posição cancela (evento + `StockfishClient.cancel`). Resultados ficam guardados por
posição/lado/modelo (voltar/avançar não recalcula). Clicar num lance desenha a seta do lance
(★) e a da resposta errada mais provável (%). No "Adivinhe o lance", na sua vez, o painel fica
escondido. Preferências em `Settings.extra` (`traps_enabled`, `traps_side`, `traps_model`).
**Nada disso existe no Monitor** (partidas ao vivo).

**Armadilheiro (`chess/personality.py`, `traps.TrapPolicy`).** Personalidade "prefere lances que
armam armadilhas práticas" (`trap_weight = 1`). `TrapPolicy` é uma `MovePolicy`: o sorteio continua
entre os lances ACEITOS pelo nível; cada um recebe o desconto `trap_weight × gain_cp`, o que
equivale a preferir o maior `practical_cp`. O desconto passa pelo mesmo limite (150 cp) e pela
mesma escala por força das personalidades — nunca fura o teto de perda do nível. Mudança mínima em
`strength.py`: parâmetro `extra_bonus` em `weigh_candidates` e o gancho `MovePolicy.move_bonus`.
Orçamento curto (`trap_budget`): até 4 candidatos × 4 respostas a 30 ms (≤ 20 avaliações, a raiz
é a própria análise do lance); com relógio, no máximo ~1/60 do tempo restante e nada abaixo de
20 s; já ganhando por ≥ 5 peões, só converte. Modelo humano do bot: Maia mais próxima do rating
inicial da sua força + livro (supõe um adversário de força parecida).
- Adversário do laboratório (`sandbox/opponent.py`): conecta o próprio motor à política (mesma
  thread, uma análise por vez) e respeita o relógio da partida.
- Torneios (`sandbox/tournament.py`, `sandbox/bots.py`): o motor compartilhado do torneio; o
  modelo humano (lc0) é fechado ao fim de cada partida.
- **O agente do laboratório (controlador por visão) NÃO suporta** a busca: com o Armadilheiro ele
  recebe uma `TrapPolicy` sem motor e joga como uma `MovePolicy` comum (só o bônus de livro).

**Medições** (`scripts/traps_bench.py`, Stockfish 16, 1 thread, Maia 1500, 4 CPUs compartilhadas
com outros processos; resultados em `docs/benchmarks/traps/traps.json`):

*Planejador* — `practical_chances` com os valores padrão (k=6, 8 respostas, 60 ms):

| Posição | Tempo | Avaliações (teto 55) | Melhor prático | p_erro | Armadilha |
|---|---|---|---|---|---|
| Elefante, 5...? (só exd5 fica no teto de 80 cp) | 0,75 s | 10 | exd5 | 0,59 | exd5 ★ |
| Italiana, 3...? (Blackburne Shilling) | 3,63 s | 55 | Nf6 | 0,01 | — |
| Posição inicial | 3,64 s | 55 | e4 | 0 | — |
| Najdorf, 6.Bg5 | 3,60 s | 55 | Qa5 (ganho esperado +3,0) | 0,52 | — (perde > 0,5 para o melhor) |
| Meio-jogo do Gambito da Dama Recusado | 3,28 s | 50 | g3 | 0 | — |

*Armadilheiro × controle* — força 45 (modelo humano Maia 1100 + livro), 4 partidas de até 80
meios-lances, análise do lance a 30 ms; o controle é o mesmo bot com peso de armadilha 0:

| Bot | Lances com busca | Lances-armadilha escolhidos | Ganho esperado médio do lance | Tempo da busca (mediana / p90) |
|---|---|---|---|---|
| Armadilheiro | 123 | 25 (20,3%) | 79,6 cp | 0,74 s / 0,77 s |
| Controle | 127 | 13 (10,2%) | 43,0 cp | 0,74 s / 0,78 s |

A diferença de taxa (teste de duas proporções, z ≈ 2,2) é compatível com o efeito pretendido, mas a
amostra é pequena e as posições dos dois lados não são as mesmas. Resultados: 1 vitória do
Armadilheiro, 1 empate e 2 partidas interrompidas no limite de 80 meios-lances — **nada** a dizer
sobre força. Cada lance do Armadilheiro custa ~0,74 s a mais (nos torneios, partidas mais lentas).

**Limitações.**
- Só 1 meio-lance de resposta: armadilhas que exigem dois erros seguidos só aparecem na posição do
  último erro (a do Elefante é vista em 5...exd5, não em 4...Nbd7).
- Lances objetivamente duvidosos fora do MultiPV `k` ou do teto de 80 cp não são avaliados (3...Nd4,
  o Blackburne Shilling, perde ~1 peão para o motor e só aparece com `include`; mesmo assim não é
  marcado como armadilha porque perde > 50 cp — os testes registram isso).
- Avaliações curtas (60 ms) têm ruído de dezenas de centipeões; o mínimo sobre várias respostas puxa
  `engine_cp` um pouco para baixo (o viés usual do minimax com ruído). Os limiares têm folga.
- O livro de aberturas é um modelo humano fraco (popularidade de linhas nomeadas ≠ frequência real);
  o softmax do fallback (100 cp) é uma suposição.
- Não há afirmação de que o Armadilheiro seja mais forte: as poucas partidas medidas só mostram que
  ele escolhe mais lances-armadilha que o controle.

**Escopo (fair play).** Planejador e bots do laboratório/torneio do próprio ARGUS. Nada observa,
sobrepõe ou joga em partidas de terceiros; o autoplay continua exclusivo do Laboratório.

**Evidência.** `tests/unit/test_traps_core.py` (motor e modelo falsos: esperança, `p_error`,
`is_trap`, ordenação, cache, cancelamento, orçamento, fallback, mates, `TrapService`, política),
`tests/integration/test_traps_stockfish.py` (Stockfish real: Elefante com modelo fixo e com Maia
1500, Blackburne Shilling, Armadilheiro no teto, adversário do laboratório e torneio),
`tests/e2e/test_traps_planner.py` (painel com motor falso e no Planejador real com o modelo "Você").
