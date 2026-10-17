# ADR 0018 — Mistura de lances: muito bons + aprendidos + razoáveis

**Status:** aceito · 2026-10-15

**Contexto.** Pedido: "o sistema não pode só fazer as melhores jogadas catalogadas no git; ele deve
pegar e aprender novas jogadas e misturar jogadas muito boas, novas jogadas aprendidas e jogadas
razoáveis". Até aqui os bots do laboratório escolhiam entre as linhas do Stockfish (não de um
catálogo: o livro de aberturas do repositório só dá nomes e um pequeno desconto às linhas
conhecidas) com a temperatura do nível de força, e a experiência do laboratório (`LearningStore`)
só reordenava os lances aceitos pelo nível. Faltava (1) uma mistura explícita e controlável de
tipos de lance e (2) um ciclo em que o bot experimenta e passa a repetir o que funcionou.

**Decisão** (`src/argus/chess/move_mix.py`, `MixPolicy`). A cada lance:

1. classifica as linhas do motor (MultiPV ≥ 12): **muito bom** = perda ≤ 25 cp para a melhor;
   **razoável** = perda entre 25 e 150 cp (nunca um erro grave);
2. **aprendido** = lances que o ARGUS aprendeu, de duas fontes: vistos em partidas observadas (você e
   os adversários, `ObservationStore`, peso = vezes visto) e da experiência do próprio laboratório
   (`LearningStore`: lances com placar ≥ 50% para quem os jogou, peso = partidas × placar). Só
   entram se estiverem entre as linhas do motor com perda ≤ 150 cp (o mesmo teto dos razoáveis) — aprender não é repetir um erro
   grave;
3. sorteia a FONTE com os pesos do usuário (padrão 50/30/20); uma fonte sem lance na posição cede o
   peso às outras, proporcionalmente;
4. sorteia o lance dentro da fonte: muito bons ∝ exp(−perda/12 cp), razoáveis ∝ exp(−(perda−25)/70 cp)
   (os tipos de lance da personalidade entram com metade do peso de sempre), aprendidos ∝ peso.

**O ciclo de aprendizado.** Com a mistura ligada, toda partida do laboratório é gravada na
experiência (mesmo com "Aprender com as partidas" desligado). Um lance razoável que levou à vitória
passa a ser candidato "aprendido" nas partidas seguintes naquela posição (teste
`test_reasonable_experiment_that_wins_becomes_learned`).

**Interface.** Laboratório → "Misturar lances" + três pesos (agente e adversário Stockfish; não vale
para Maia, Armadilheiro e espelhos, que já têm a própria forma de escolher). A narração marca cada
lance ("[lance aprendido]", com o motivo na dica) e o resumo conta os lances de cada fonte.

**Medição** (`scripts/move_mix_eval.py`, `docs/benchmarks/move_mix/`; bots com 0,03 s por lance,
Stockfish 16, 1 thread):

| Mistura (muito bons/aprendidos/razoáveis) | Adversário sem mistura | Partidas | Placar da mistura |
|---|---|---|---|
| 50/30/20 | Força 75 | 16 | 96,9% |
| 50/30/20 | Força 85 | 16 | 65,6% |
| 50/30/20 | Força 95 | 16 | 6,2% |
| 50/30/20 | Força 100 | 16 | 3,1% |
| 20/20/60 | Força 60 | 16 | 68,8% |
| 20/20/60 | Força 75 | 16 | 15,6% |

Perda média dos lances jogados por fonte (50/30/20, 64 partidas acima): muito bom ≈ 2,5 cp, aprendido
≈ 18–36 cp (só 1–4 lances aprendidos por série: amostra pequena), razoável ≈ 75 cp. Lances "aprendidos" efetivamente jogados em partidas bot × bot com a
experiência começando vazia: 0–2 por bloco de 4 partidas (as posições só se repetem na abertura).
Leitura: 50/30/20 fica entre Força 85 e 95; 20/20/60 perto de Força 65 — mais "razoáveis" = bot mais
fraco, então os pesos fazem o papel do controle de força.

**Generalização por estrutura de peões.** Série longa (80 partidas, 50/30/20 contra Força 60,
experiência começando vazia), lances "aprendidos" jogados por bloco de 20 partidas:

| Experiência usada | Blocos 1–4 | Último bloco | Placar contra Força 85 (16 partidas) |
|---|---|---|---|
| só a posição exata | 2, 7, 8, 4 | 0,7% dos lances | 65,6% |
| + estrutura completa | 2, 7, 8, 7 | 1,4% | 71,9% |
| + estrutura completa, centro c–f e centro d–e (atual) | 16, 31, 30, 48 | **8,0%** | 75,0% |

Só com a posição exata (ou a estrutura completa) o peso de 30% quase nunca encontrava lance aprendido
e passava para as outras fontes (dados: `*-niveis.json`, `*-estrutura-completa.json` e as séries sem
estrutura em `docs/benchmarks/move_mix/`). Numa análise exploratória (script ad hoc não arquivado; treino com as partidas 1–60, teste nas 61–80), só
4,8% das posições tinham um lance vencedor conhecido pela estrutura completa, contra 13,6% pelo
centro c–f e 40,6% pelo centro d–e. Com os três níveis (peso 0,5 / 0,3 / 0,15 da posição exata, o
mais específico vence) o "aprendido" cresce com a experiência e a força não caiu (75,0% contra
Força 85, dentro do ruído de 16 partidas). Os lances aprendidos por estrutura grossa perdem mais em
média (≈ 47–52 cp contra ≈ 18–36 cp dos da posição exata), ainda menos que os "razoáveis" (≈ 74 cp).
O resumo de cada partida mostra a mistura efetiva.

**Consequências e limites.**
* Com a mistura ligada, a força vem dos pesos, não do controle de força: o pior lance possível é um
  "razoável" (−1,5), então o bot nunca entrega uma peça de graça como os níveis baixos fazem.
* Posições idênticas só se repetem na abertura; o que generaliza é a estrutura de peões, que é uma
  evidência mais fraca (um lance que venceu com os mesmos peões d/e pode não servir noutra posição) —
  por isso o peso menor e a checagem do motor. As partidas observadas (Monitor/PGN) alimentam a fonte
  "aprendido" pela posição exata, porque pessoas repetem as próprias aberturas.
* Um lance aprendido fora das ≥ 12 linhas do motor não é jogado (não há avaliação para garantir que
  não é um erro grave).

## Revisão adversarial (2026-10-17)

* O teto dos "aprendidos" passou de 200 para 150 cp: o texto prometia que o pior lance da mistura é um
  "razoável" (−1,5), e um aprendido podia perder até 2,0 (inclusive repetindo um erro de um adversário
  observado). As medições acima são de antes dessa mudança (teto 200).
* Partidas do Laboratório perdidas no tempo passaram a entrar na experiência (o resultado não aparece
  no tabuleiro).
