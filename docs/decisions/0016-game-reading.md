# ADR 0016 — Leitura da partida: rumo, estrutura e planos, foco, padrões e lances usados

**Status:** aceito · 2026-10-14 · revisado em 2026-10-15 (13 achados de revisão adversarial, ver
"Revisão" no fim)

**Contexto.** Pedido: o app "precisa saber exatamente para onde a partida está encaminhando, se as
jogadas estão seguindo qual padrão, e quais jogadas estão sendo usadas". O Monitor e o Planejador já
mostravam avaliação, candidatos, abertura e plano acompanhado, mas nada descrevia a partida como um
todo: tendência, estrutura de peões, planos típicos, alas em que cada lado joga, padrões repetidos.

**Decisão.** Um módulo puro, `argus.chess.game_reading`, sem motor e sem Qt:

```python
read_game(board, analysis=None, eval_history=None, my_color=None, book=None) -> GameReading
```

* `board`: a partida com `move_stack` (a raiz é a 1ª posição acompanhada). Se a raiz não é a posição
  inicial (Monitor ligado no meio da partida, reancoragem do rastreador), `GameReading.tracked_from`
  traz o número do lance da raiz e as contagens dizem "desde o início do acompanhamento (lance N)".
* `analysis`: análise da posição ATUAL — só a linha principal é usada (projeção).
* `eval_history`: `{ply: análise final}` (ply = lances desde a raiz) — tendência e confirmação de
  sacrifícios. Entradas cujo FEN (colocação + lado a jogar) não bate com a posição daquele ply são
  descartadas: uma análise de outra partida nunca vira "tendência".
* `my_color`: fala em "você/adversário" e usa a sua perspectiva; `None` = Brancas/Pretas.
* `book`: livro de aberturas (`None` = sem leitura de abertura).

`GameReading` traz os dados estruturados (para testes e para a interface) e `items`: frases curtas com
seção, prioridade e tom (bom/ruim para você, alerta, info). `bullets()` devolve até 8 frases, da mais
importante para a menos. O painel `ReadingPanel` (`argus.ui.components.reading_panel`) mostra os itens
em seções recolhíveis — **Rumo · Estrutura e planos · Foco · Padrões · Lances usados** — com um
ícone/cor discreto por tom. Está no Monitor (coluna do Stockfish, abaixo do gráfico) e no Planejador
(linha planejada; o cache de análises do Planejador vira `eval_history` por ply).

## Regras de cada detector

**Abertura.** Nome/ECO = abertura nomeada mais recente alcançada (por posição: transposições contam).
"Saída da teoria" = o lance que levou da ÚLTIMA posição do livro para fora dele; "a teoria seguia" =
até 3 lances do livro naquela posição (os de mais linhas). Formato: *"saiu da teoria no lance 9 com
…Kh8; a teoria seguia …Na5/…Nb8/…Bb7"*. Se o livro não tem continuação ali: *"(as linhas do livro
terminavam ali)"*.

**Estruturas** (descritas com o "dono" nas Brancas e espelhadas para as Pretas; fileiras relativas):

| Estrutura | Regra | Plano típico (dono × adversário) |
|---|---|---|
| IQP | um único peão d, em d4/d5, sem peões próprios em c/e e sem peão adversário em d | ataque na ala do rei, Ne5, ruptura d4–d5, evitar trocas × bloquear d5 com cavalo, trocar peças |
| Peões pendentes | peões c e d lado a lado na 4ª/5ª, sem peões próprios em b/e e sem peões adversários em c/d (colunas semiabertas) | avançar um deles no momento certo × torres em c/d, …b5/…e5 |
| Carlsbad | d4 + e2/e3 sem peão c × d5 + c6/c7 sem peão e | ataque de minoria b4–b5 (ou f3+e4) × ala do rei (…Ne4, …f5) e …a5/…b5 |
| Maroczy | c4 + e4 sem peão d × sem peão c, peão d em d6/d7 | controlar d5 (Be3, Qd2, Rc1, f3) × rupturas …b5/…d5 (…f5) |
| Siciliana aberta | sem peão d, com e4 e o peão c em c2/c3 × sem peão c, com o peão d em d7/d6 e um peão e; não vale se for Maroczy | ala do rei (f4–f5, g4–g5), pressão em d5 × coluna c, …b5–b4, ruptura …d5 |
| Cadeia da Francesa avançada | e5 + d4 × e6 + d5 | ala do rei (f4–f5, Bd3, Qg4) × …c5 na base e …f6 na ponta |
| Centro fechado tipo Índia do Rei | d5 + e4 × d6 + e5 | ala da dama com c4–c5 (b4, Nc4) × ala do rei com …f5 (…f4, …g5) |
| Stonewall | d4 + e3 + f4 | Ne5 apoiado e ataque na ala do rei × cavalo na casa forte e4, trocar os bispos das casas claras, …c5 |
| Centro aberto | nenhum peão nas colunas d e e | jogo de peças, torres em d/e, par de bispos |
| Peões simétricos | peões pretos = espelho exato dos brancos (4+ de cada lado) | ocupar as colunas abertas primeiro e criar uma assimetria |

Nota sobre a Carlsbad: o pedido citava "ruptura e5 das Pretas", mas nessa estrutura o peão e das
Pretas foi trocado em d5 — a ruptura não existe. O plano usado é o clássico (…Ne4, …f5 e peças contra o
roque; …a5/…b5 contra a minoria). Ao espelhar, a cor das casas também troca ("claras" ↔ "escuras").

As fileiras da Siciliana aberta são o que a separa das aberturas de d4 com …dxc4 e recaptura de peça
(QGA, Eslava, Catalã aberta, Nimzo Rubinstein): ali também "falta o peão d de um lado e o c do outro",
mas é o peão d4 encarando o e6, e o plano é romper com …c5/…e5, não atacar com f4–f5. A Inglesa
simétrica com c4 (sem d) contra d7/e6 também não casa; o Dragão invertido (1.c4 e5 … cxd5 Nxd5) casa,
espelhado para as Pretas.

**Planos na posição concreta.** O texto e a chave de cada plano só citam avanços de peão que ainda
podem acontecer: há peão próprio atrás da casa na coluna e nenhum peão (de ninguém) no caminho. Um
avanço já feito (Stonewall holandês: o c4 das Brancas está lá desde o lance 2 → nada de "romper com
c4") ou bloqueado (Benoni Tcheca: c5 ocupado por peão preto → nada de "c4–c5"; a ala da dama abre com
b4/a4) sai do texto. Sequências na mesma coluna mostram só o que falta, a partir da casa atual do peão
("b4–b5" com o peão em b2 ou já em b4; só "bxc6" depois de b5). Os padrões que reconhecem lances
jogados continuam completos: um b5 jogado depois que a estrutura surgiu é prova de que o plano está
sendo seguido. Estruturas e planos só dependem dos peões e ficam em cache pela estrutura de peões.

**Peões.** Passado: nenhum peão adversário à frente na mesma coluna ou nas vizinhas. Isolado: sem
peões próprios nas colunas vizinhas. Atrasado: não isolado, todos os vizinhos próprios estão À FRENTE
(nenhum pode defendê-lo), a casa à frente é atacada por peão adversário e a coluna é semiaberta para o
adversário. Dobrados: 2+ peões na coluna. Ilhas: grupos de colunas vizinhas com peões.

**Rumo.**
* *Tendência*: avaliações nos últimos 8 meios-lances (2+ pontos, cobrindo 2+ meios-lances), na sua
  perspectiva (ou das Brancas). Variação < 0,4 = estável; |aval.| < 0,5 = equilíbrio. Quem está à
  frente no fim "cresce/diminui" se já estava à frente no início, "virou" se estava ≥ 0,5 atrás, senão
  "a vantagem passa". Ex.: *"A vantagem das Brancas cresce: +0,3 → +1,4"*. Mates saturam em ±15.
* *Projeção*: até 10 meios-lances da linha principal (só lances legais; para no primeiro ilegal).
  Linha parcial com profundidade < 10 não é projetada. Manobras = peça (não peão) que se move 2+ vezes
  ("Cavalo g1→f3→d4"); trocas = capturas de cada lado pareadas por tipo e depois por valor ("damas";
  trocas desiguais do ponto de vista de quem lê: "você troca bispo por cavalo" = você entrega o bispo,
  sem cor "Brancas trocam cavalo por bispo"); roques; rupturas = lance de peão que entra em contato com
  peão adversário ou captura um peão (recaptura na mesma casa não conta — no 1º lance projetado, o
  lance anterior é o último jogado na partida). No fim da linha: fase, tipo de final ("final de
  torres", "bispos de cores opostas"…), material em palavras e a estrutura, se mudar.
* *Fase*: "final" se nenhum lado tem mais de 13 pontos em peças; "abertura" até o lance 12 com ≥ 28
  pontos em peças de cada lado; senão "meio-jogo".

**Foco.**
* *Ala*: destino do lance (a–c dama, d–e centro, f–h rei), sem lances de rei/roque, nos últimos 8 lances
  de cada cor. Bispo, torre ou dama que, depois do lance, ataca a zona do rei adversário (rei + casas
  vizinhas, com as peças no caminho) conta na ala desse rei: na Iugoslava, Bc4/Bb3/Bxc4 contra o rei em
  g8 são lances "na ala do rei", junto da avalanche h4/g4. Predominante = 4+ lances, a ala líder tem 3+
  e ≥ metade, sem empate. A linha projetada é medida à parte ("a linha do motor continua ali" / "leva
  o jogo para…").
* *Aproximação ao rei*: lance de peça que termina a ≤ 3 casas do rei adversário e mais perto do que
  estava; 3+ assim nos últimos 8 lances.
* *Avalanche* (fora do final): o rei adversário abrigado numa ala (colunas a–c ou f–h, 1ª/2ª fileira),
  2+ lances de peão recentes nessa ala e 2+ peões próprios ali já na 4ª fileira ou além.
* *Roques opostos* (fora do final): os dois reis abrigados em alas diferentes. No final o rei é peça
  ativa e reis em g1 e b8 não são "corrida de ataques".
* *Colunas*: abertas (sem peões) com as torres/damas de cada lado ("disputada", "livre"); semiabertas só
  quando ocupadas pelo lado que não tem peões nela.
* *Casas fortes*: colunas b–g, 5ª/6ª fileira relativas, sem peão, protegidas por peão próprio e que
  nenhum peão adversário pode mais atacar.
* *Segurança do rei* (fora do final): escudo de peões (até 3), peças adversárias que atacam a zona do
  rei e colunas sem peão próprio perto dele. "Exposto": escudo ≤ 1 com 2+ atacantes, ou 3+ atacantes,
  ou escudo 0 com 2+ colunas abertas e dama adversária. Também "rei ainda no centro" (d/e, coluna aberta
  perto, lance ≥ 12, damas em jogo). Na abertura só 3+ atacantes contam.

**Padrões.** Fianchetto (Bg2+g3 / Bb2+b3 e espelhos). Ataque de minoria (menos peões em a–c que o
adversário, peão b na 4ª+ ou capturou para c, lance desse peão entre os últimos 10, e o rei adversário
NÃO abrigado na ala da dama — senão é avalanche). Ida e volta (peça vai de X a Y e volta a X entre os
últimos 12 lances da cor, sem captura na ida nem na volta: Bb3 … Bxc4 não é perda de tempo).

*Qualidade cedida*: torre captura cavalo/bispo e é recapturada ali no lance seguinte. Conta a
sequência inteira de capturas seguidas naquela casa: (1) quem jogou a torre tem de ter iniciado a
sequência (…Bxe1 Rxe1 Rxe1+ é o adversário ganhando a qualidade, não um sacrifício das Brancas);
(2) o saldo da sequência para ele tem de ser −2 (qualidade) ou −1 (qualidade por peão) — Rxd5 Rxd5
Rxd5 ganha peça; (3) enquanto ele ainda pode capturar naquela casa, a sequência está aberta e nada é
dito. Depois, pela avaliação antes e depois da sequência (perspectiva de quem cedeu):

| Avaliação | Frase | Tom |
|---|---|---|
| queda ≤ 1,5 | "Sacrifício de qualidade … (a avaliação confirma)" | bom para quem sacrificou |
| queda > 1,5 | "Entrega de qualidade … (a avaliação caiu 2,5)" | ruim para quem errou (bom para você se foi o adversário; alerta sem cor) |
| faltando | "Qualidade cedida por … — sem avaliação que confirme sacrifício" | info |

Contagem de tipos de lance (`move_tags`): garfo, cravada, peão passado, promoção, ataque ao rei, xeque;
um **sacrifício** só conta se a avaliação antes/depois (`eval_history`) mostrar queda ≤ 1 peão para
quem entregou — sem avaliação, não afirmamos.

**Segue o padrão?** Cada plano típico tem lances-chave (peça + casas/colunas de destino; avanço de peão
não conta recaptura). Só contam os lances jogados DEPOIS que a estrutura surgiu: o replay guarda a
estrutura de peões de cada posição e a leitura acha o início do trecho final em que a estrutura vale
sem interrupção ("Surgiu com 4…d5" no detalhe). Assim 1.d4 ou 2.c4 não "seguem" uma estrutura que só
apareceu depois. Entre esses, lance-chave nos últimos 10 da cor = **seguindo** (com os lances que
comprovam); senão, 4+ dos últimos 6 lances (sem rei/roque) na ala OPOSTA à do plano = **desviando**;
senão **ainda não iniciado** (com os lances-chave que ainda faltam, se houver). Se a linha do motor
contém lances-chave, aparece "o motor prevê …".

**Lances usados.** Por cor: lances por peça (roque à parte), capturas, xeques, quando rocou (número do
lance) ou "ainda sem roque"/"rei já se moveu sem roque" a partir do lance 10. Isso só é afirmado quando
a raiz é a posição inicial ou quando, na raiz, aquela cor ainda tinha direito de roque (então não rocou
antes). Com a raiz no meio da partida e sem direito de roque, não dá para saber o que houve antes: só
se diz "rei já estava em g1 no início do acompanhamento" (fato da raiz) quando o rei estava em c/g na
1ª fileira, e nada nos demais casos. As contagens levam o rótulo "desde o início do acompanhamento
(lance N)" e o painel mostra "desde o lance N" no cabeçalho.

**Desempenho e atualização.** O replay da partida (EPD, SAN, tipos e estrutura de peões de cada
meio-lance) era refeito a cada leitura — 88% do tempo de `read_game` segundo a revisão — inclusive nas
parciais do motor, que só mudam a projeção. Agora ele fica em cache (até 8 partidas; várias podem ter a
mesma raiz) e é reaproveitado pelo maior prefixo comum da pilha de lances: mesma pilha = nenhum replay;
um lance novo = só esse lance; voltar lances = recorte; divergência = refaz só dali em diante. Medido
nesta máquina (4 CPUs, outros processos rodando; melhor de 15 execuções), Kasparov × Topalov até 40…c3
(80 meios-lances), com livro e histórico:

| Cenário | Antes (34b817d) | Depois |
|---|---|---|
| replay frio (cache vazio) | 5,6 ms | 6,1 ms |
| mesma pilha (parcial do motor) | 5,6 ms | 0,9 ms |
| um lance novo por leitura (60→80) | 4,5 ms | 0,8 ms |

`test_read_game_speed_long_game_with_replay_cache` mede frio × com cache a 80 meios-lances (exige
cache mais rápido e < 20 ms); `test_replay_cache_reuses_prefix_and_matches_a_cold_replay` verifica que a
leitura vinda do cache é idêntica à fria, e uma varredura de 2.488 posições de 40 partidas do
benchmark do Laboratório não achou diferença. `test_read_game_speed_middlegame` (48 meios-lances) segue
abaixo de 20 ms a frio. Os tipos de lance ficam em cache por (posição, lance); o livro é consultado
pelo EPD já calculado (`OpeningBook.lookup_epd`). O painel recalcula na hora quando chega posição nova
ou análise final e, com análises parciais, no máximo a cada 250 ms (~4×/s).

## Limites honestos

* São regras, não compreensão: uma estrutura reconhecida não garante que o plano típico seja o melhor
  na posição concreta — a avaliação do motor continua sendo a referência. Posições híbridas podem casar
  com mais de uma estrutura (ex.: centro aberto e simétrica) ou com nenhuma (aí nada é dito).
* "Seguindo o plano" quer dizer que lances-chave apareceram na janela — não que tenham sido bons.
  "Desviando" é só a predominância de lances na ala oposta.
* A tendência depende das análises disponíveis: lances rápidos podem deixar buracos (nunca inventamos
  avaliação). A projeção é a linha principal do motor no tempo configurado, não uma previsão do que o
  adversário vai jogar.
* Segurança do rei, casas fortes e aproximação ignoram táticas concretas (cravadas, raios-X, defesas).
* Nomes de aberturas em inglês (como no livro do Lichess). A leitura usa a cor que o Monitor atribui a
  você ("Eu jogo de"); se a orientação estiver errada, "você/adversário" também fica.
* "Desde que a estrutura surgiu" é o trecho final contínuo: se uma troca no centro desfaz a estrutura
  por um lance e ela volta, a contagem recomeça dali. Com a raiz no meio da partida, nada antes dela é
  conhecido (abertura, roques, lances).

## Evidência

`tests/unit/test_reading_structures.py` (FENs reais de cada estrutura, positivos e negativos;
passados/dobrados/isolados/atrasados/ilhas; casas fortes; colunas; saída da teoria com lance e teoria;
fase/material/finais) e `tests/unit/test_reading_flow.py` (tendência, projeção com manobra, trocas e
final de torres, roques opostos e avalanche, aproximação, rei exposto, Carlsbad com b4–b5 "seguindo",
Índia do Rei "desviando", estatísticas por cor, garfo e sacrifício confirmado, motivos, frases e tempo).
`tests/e2e/test_reading_gui.py`: painel offscreen (seções recolhíveis, limite de ~4×/s, "desde o
lance N" quando a leitura começa no meio da partida), Monitor (partida acompanhada, parcial limitada,
final na hora) e Planejador (linha planejada).

## Revisão (2026-10-15)

Dois revisores apontaram 13 achados. Todos foram reproduzidos com `read_game` e corrigidos na regra,
cada um com teste de regressão:

| Achado | Correção | Teste |
|---|---|---|
| "Siciliana aberta (invertida)" em QGA, Eslava, Catalã aberta, Nimzo Rubinstein e Inglesa simétrica | fileiras na regra (e4 + c2/c3 × d7/d6) | NEGATIVES em `test_reading_structures` |
| "seguindo (1.d4)"/"(2.c4)" com lances de antes da estrutura | só lances depois que a estrutura surgiu | `test_plan_moves_only_count_after_the_structure_appeared` |
| planos sugerem avanços já feitos (c4 no Stonewall) ou bloqueados (c4–c5 na Benoni Tcheca) | texto e chave filtrados pela posição | `test_plans_omit_pawn_pushes_already_played_or_blocked` |
| "Sacrifício de qualidade" sem avaliação | "qualidade cedida", sem juízo | `test_exchange_without_evaluation_is_not_called_a_sacrifice` |
| "Sacrifício" em Rxd5 Rxd5 Rxd5 (ganha peça) e em …Bxe1 Rxe1 Rxe1+ (o adversário ganhou a qualidade) | saldo da sequência e quem a iniciou | `test_exchange_needs_material_balance_and_initiative` |
| "Entrega de qualidade" com tom bom para quem errou (2 achados) | motivo `exchange_loss`, tom de erro | `test_exchange_loss_has_the_tone_of_who_blundered` |
| trocas da projeção sempre do lado das Brancas | do ponto de vista de quem lê | `test_projection_trades_from_the_readers_point_of_view` |
| recaptura no 1º lance projetado contada como ruptura | lance anterior = último jogado | `test_projection_first_move_recapture_is_not_a_break` |
| "ala da dama" para bispos que miram g8; "ida e volta" com captura | alvo das peças de longo alcance; sem capturas | `test_back_and_forth_ignores_captures_and_long_range_pieces_aim_at_the_king` |
| peões pendentes com c6/d5 adversários na frente | exige colunas c/d sem peões adversários | NEGATIVES |
| roques opostos e avalanche em finais | só fora do final | `test_no_opposite_castling_or_storm_in_endgames` |
| raiz no meio da partida/reancoragem: "rei já se moveu sem roque" sem saber; contagens sem aviso | regra do roque pela raiz e rótulo "desde o início do acompanhamento" | `test_mid_game_root_…`, `test_reanchored_tracker_board_…`, e2e do painel |
| replay completo a cada leitura | cache por prefixo (medido acima) | `test_replay_cache_…`, `test_read_game_speed_long_game_…` |
