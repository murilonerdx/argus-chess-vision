# ADR 0017 — Aprendizado por observação: espelhos de você e dos adversários

**Status:** aceito · 2026-10-15

**Contexto.** Pedido: "ele segue usando técnicas de repositórios; eu quero que ele aprenda vendo
o outro cara jogando e eu jogando". Até aqui os bots usavam conhecimento pronto: o livro de
aberturas do Lichess (CC0), as redes Maia (treinadas com partidas do Lichess) e personalidades
escritas à mão. Só o Rival aprendia algo com você (posição → lance). Faltava aprender com o
ADVERSÁRIO e transformar o que se vê em um jogador.

**Decisão.** `src/argus/chess/observation.py` + `storage/observation_store.py`:

1. **Gravação.** Ao fim de uma partida observada no Monitor (com a sua cor conhecida, inclusive
   "Automático"), a partida é guardada para os DOIS jogadores: "Você" e o adversário (nome digitado
   no Monitor; vazio = "Adversários"). No Laboratório, os seus lances contra os bots. PGNs
   importados na página Aprendizado (você escolhe qual nome observar). O repertório (posição EPD →
   lance, vezes) é atualizado na hora; os lances antigos do Rival migram como "Você".
2. **Estudo** (thread própria, Stockfish com 1 thread, `StudyService`): cada lance do jogador vira
   uma *decisão* — as opções do motor na posição (MultiPV 20, 0,1 s), com valor, posição no MultiPV
   e tipos de lance (`move_tags`), mais o lance jogado (avaliado à parte se estiver fora das
   linhas), a fase e a dificuldade da posição.
3. **Ajuste** (`fit_profile`). Os parâmetros ajustados são os do MESMO modelo de escolha dos bots
   (`strength.weigh_candidates`, modo natural): força 0–100 (taxa e tamanho dos erros, teto de
   perda, linhas consideradas) e um desconto em cp por tipo de lance (14 tipos: xeque, captura,
   troca, sacrifício, peça atacada, promoção, roque, ataque ao rei, desenvolvimento, avanço de peão,
   peão passado, lance tranquilo, garfo, cravada). Máxima verossimilhança com prior gaussiano nos
   descontos (MAP): força por busca em grade (0–100, passo 2), descontos por gradiente (Adam, com
   projeção em ±150 cp, o teto do bot), em subida coordenada. `probabilities` é a versão vetorizada
   (numpy) das contas do bot; um teste compara as duas em 4 posições × 5 forças (diferença < 1e-9).
   O lance jogado que o bot daquela força nunca escolheria (fora das linhas que ela considera ou
   acima do teto de perda) recebe probabilidade mínima 1e-4.
4. **Quanto estilo os dados sustentam.** O desvio do prior dos descontos é escolhido por validação
   cruzada em 3 blocos contíguos (≈ partidas inteiras) entre {0, 10, 25, 50, 100} cp, a partir de
   120 decisões; abaixo disso, sem estilo (na revisão, com menos lances o estilo não ganhava de "só a
   força" fora da amostra). σ = 0 significa "sem estilo": se os gostos não melhoram a
   previsão fora da amostra, o perfil não inventa nenhum. A interface só mostra gostos com
   |desconto| ≥ 10 cp e apoio ≥ 10 decisões em que aquele tipo de lance fazia diferença (no
   controle sem estilo, o Equilibrado 20, sobraram descontos de até 9 cp).
5. **Espelho** (`MirrorPolicy`, personalidade `espelho:<jogador>` no Laboratório): numa posição que
   a pessoa já enfrentou, repete o que ela jogou (sorteio pela frequência) com confiança `n/(n+1)`;
   fora disso, sorteia entre as linhas do motor com a força e os gostos ajustados. Como o modelo é o
   do bot, o perfil vira bot sem conversão.
6. **Sem repositórios** (opção "Bots usam só o que observaram"): o livro dos bots vira o
   `ObservedBook` (todas as partidas observadas, sem nomes de abertura) e o modelo humano do
   Armadilheiro vira os SEUS lances observados (`ObservedModel`) em vez de Maia + livro. No
   Planejador, as armadilhas podem usar "<jogador> (só o observado)" como quem responde.

**Fair play.** O espelho de um adversário serve para treinar no Laboratório — é o equivalente a
estudar as partidas dele. Nada aprendido aparece no Monitor durante a partida; nada joga em
janelas de terceiros.

**Medição** (`scripts/observation_eval.py`, resultados em `docs/benchmarks/observation/`): bots de
parâmetros conhecidos fazem o papel da pessoa observada; o perfil é ajustado com 75% das partidas e
avaliado nas outras 25%. Ver a tabela no README da pasta; resumo abaixo.

| Alvo (bot conhecido) | Lance do bot | Força real | Força ajustada | σ escolhido | Gostos aprendidos (≥ 10 cp) × verdadeiros |
|---|---|---|---|---|---|
| Atacante | 0,03 s | 40 | **40** | 25 | xeque +22, sacrifício +32, ataque ao rei +26, garfo +24, cravada +21, tranquilo −20 × xeque 25, sacrifício 45, ataque ao rei 35, garfo 30 |
| Muralha | 0,03 s | 40 | 34 | 10 | captura −11 × roque 25, tranquilo 10 (o traço principal é o risco V/E/D, que o perfil não tem) |
| Equilibrado (controle sem estilo) | 0,03 s | 20 | **18** | 10 | nenhum ≥ 10 cp × nenhum |
| Posicional | 0,03 s | 65 | 44 | 25 | desenvolvimento +39, peão passado +28, avanço de peão +23, xeque −30, cravada −12 × desenvolvimento 25, peão passado 25, avanço 10, roque 30, tranquilo 20 |
| Equilibrado (sem estilo) | 0,03 s | 65 | 44 | 10 | tranquilo −16 (espúrio) × nenhum |
| Equilibrado | **0,2 s** | 65 | **64** | 0 | — |
| Posicional | **0,2 s** | 65 | **62** | 25 | desenvolvimento +34, avanço de peão +17, troca +11, garfo −30 × (acima) — com 12 partidas o estilo ficou um pouco PIOR que só a força fora da amostra (−2,280 × −2,274 nat/lance) |

Estudo a 0,05 s, MultiPV 20 (24 partidas por alvo; 12 nos dois últimos). Leitura:

* **Força.** Fica a até 6 pontos nos bots de 20 e 40. O "65 → 44" não é erro do ajuste: um bot
  de força 65 que pensa só 0,03 s por lance erra também pela busca rasa, e o estudo (mais fundo) vê
  esses erros — com 0,2 s por lance o mesmo bot sai 64. Reestudar as MESMAS partidas a 0,3 s em vez
  de 0,05 s não mudou nada (44 → 44): o ruído do estudo não é a causa.
* **Gostos.** O Atacante foi recuperado com sinais e ordem certos (encolhidos pelo prior); o
  Posicional, com os principais (desenvolvimento, peões passados) e um "evita xeques" que a
  personalidade produz indiretamente. O Muralha mostra o limite: o que ele tem de especial (risco)
  não é um tipo de lance.
* **Previsão fora da amostra** (25% das partidas, por partida): o espelho acerta o 1º palpite em
  28,4% × 25,7% só com a força (Atacante); nos outros alvos empata com "só a força" (diferença
  ≤ 0,01 nat/lance), que é o que a validação cruzada promete: estilo só onde ajuda.
* **Corte por linhas.** Tirar o corte "a força só considera as k melhores linhas" melhora a
  log-verossimilhança fora da amostra (ex.: −2,70 → −2,45 no Atacante), mas piora a força
  recuperada (Equilibrado 20 → 10). O corte ficou, porque o espelho joga com ele.

**Limitações.**
* O modelo só representa força + gostos por tipo de lance; preferências que dependem do risco de
  derrota (V/E/D), do relógio ou de planos longos não são capturadas (o Muralha da medição mostra
  isso).
* A avaliação do estudo (0,1 s, MultiPV 20) é ruidosa; perdas de poucos centipeões não distinguem
  lances. Bots muito fracos (força < 40) consideram mais de 20 linhas; o estudo usa 20.
* Força e gostos estão na escala dos bots do ARGUS (Força 50 ≈ Maia 1500 nas nossas partidas), não
  em Elo oficial.
* Com poucas partidas o perfil é sobretudo força; o estilo aparece com algumas centenas de lances.

## Revisão adversarial (2026-10-17)

Achados confirmados e corrigidos: a migração dos lances antigos do Rival virou única (marca em
`obs_meta`) — antes, apagar "Você" não apagava (a próxima abertura recopiava) e a 1ª partida numa
instalação nova contava duas vezes; um ajuste em segundo plano não ressuscita mais um jogador apagado;
índice em `obs_moves(position_key)` (o repertório na página fazia milhares de varreduras); importar
PGN roda fora da thread da interface; com menos de 120 lances não há estilo (eram gostos inventados);
"Jogar contra o espelho" põe o espelho no lugar do agente e você do outro lado (antes montava bot ×
espelho). Gostos de 10–16 cp ainda podem ser ruído: o controle sem estilo de força 65 a 0,03 s saiu
com "tranquilo −16". Rejeitados pelos verificadores: força 100 com MultiPV fora de ordem, MultiPV 20
abaixo do dos bots muito fracos (já nos limites), espelho com `natural`/relógio, e o modelo "só o
observado" nas armadilhas do Planejador (o Planejador é análise manual, como o resto dele).
