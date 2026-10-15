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
   entram se estiverem entre as linhas do motor com perda ≤ 200 cp — aprender não é repetir um erro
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
≈ 28–36 cp, razoável ≈ 75 cp. Lances "aprendidos" efetivamente jogados em partidas bot × bot com a
experiência começando vazia: 0–2 por bloco de 4 partidas (as posições só se repetem na abertura).
Leitura: 50/30/20 fica entre Força 85 e 95; 20/20/60 perto de Força 65 — mais "razoáveis" = bot mais
fraco, então os pesos fazem o papel do controle de força.

Série longa (80 partidas, 50/30/20 contra Força 60, experiência começando vazia): lances "aprendidos"
jogados por bloco de 20 partidas = 2, 7, 8 e 4 (0,3% → 1,4% dos lances). O peso de 30% quase
nunca encontra lance aprendido na posição e passa para as outras fontes: em bot × bot as posições só
se repetem nos primeiros lances. O resumo de cada partida mostra a mistura efetiva.

**Consequências e limites.**
* Com a mistura ligada, a força vem dos pesos, não do controle de força: o pior lance possível é um
  "razoável" (−1,5), então o bot nunca entrega uma peça de graça como os níveis baixos fazem.
* Em partidas bot × bot as posições só se repetem na abertura, então a experiência gera poucos
  lances "aprendidos" (ver a medição); as partidas observadas (Monitor/PGN) alimentam essa fonte
  muito mais, porque pessoas repetem as próprias aberturas.
* Um lance aprendido fora das ≥ 12 linhas do motor não é jogado (não há avaliação para garantir que
  não é um erro grave).
