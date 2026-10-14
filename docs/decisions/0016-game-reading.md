# ADR 0016 — Leitura da partida: rumo, estrutura e planos, foco, padrões e lances usados

**Status:** aceito · 2026-10-14

**Contexto.** Pedido: o app "precisa saber exatamente para onde a partida está encaminhando, se as
jogadas estão seguindo qual padrão, e quais jogadas estão sendo usadas". O Monitor e o Planejador já
mostravam avaliação, candidatos, abertura e plano acompanhado, mas nada descrevia a partida como um
todo: tendência, estrutura de peões, planos típicos, alas em que cada lado joga, padrões repetidos.

**Decisão.** Um módulo puro, `argus.chess.game_reading`, sem motor e sem Qt:

```python
read_game(board, analysis=None, eval_history=None, my_color=None, book=None) -> GameReading
```

* `board`: a partida com `move_stack` (a raiz é a 1ª posição acompanhada).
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
| Peões pendentes | peões c e d lado a lado na 4ª/5ª, sem peões próprios em b/e | avançar um deles no momento certo × torres em c/d, …b5/…e5 |
| Carlsbad | d4 + e2/e3 sem peão c × d5 + c6/c7 sem peão e | ataque de minoria b4–b5 (ou f3+e4) × ala do rei (…Ne4, …f5) e …a5/…b5 |
| Maroczy | c4 + e4 sem peão d × sem peão c, peão d em d6/d7 | controlar d5 (Be3, Qd2, Rc1, f3) × rupturas …b5/…d5 (…f5) |
| Siciliana aberta | sem peão d (com c e e) × sem peão c (com d e e); não vale se for Maroczy | ala do rei (f4–f5, g4–g5), pressão em d5 × coluna c, …b5–b4, ruptura …d5 |
| Cadeia da Francesa avançada | e5 + d4 × e6 + d5 | ala do rei (f4–f5, Bd3, Qg4) × …c5 na base e …f6 na ponta |
| Centro fechado tipo Índia do Rei | d5 + e4 × d6 + e5 | ala da dama com c4–c5 (b4, Nc4) × ala do rei com …f5 (…f4, …g5) |
| Stonewall | d4 + e3 + f4 | Ne5 apoiado e ataque na ala do rei × cavalo na casa forte e4, trocar os bispos das casas claras, …c5 |
| Centro aberto | nenhum peão nas colunas d e e | jogo de peças, torres em d/e, par de bispos |
| Peões simétricos | peões pretos = espelho exato dos brancos (4+ de cada lado) | ocupar as colunas abertas primeiro e criar uma assimetria |

Nota sobre a Carlsbad: o pedido citava "ruptura e5 das Pretas", mas nessa estrutura o peão e das
Pretas foi trocado em d5 — a ruptura não existe. O plano usado é o clássico (…Ne4, …f5 e peças contra o
roque; …a5/…b5 contra a minoria). Ao espelhar, a cor das casas também troca ("claras" ↔ "escuras").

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
  ("Cavalo g1→f3→d4"); trocas = capturas de cada lado pareadas por tipo e depois por valor ("damas",
  "bispo por cavalo"); roques; rupturas = lance de peão que entra em contato com peão adversário ou
  captura um peão (recaptura na mesma casa não conta). No fim da linha: fase, tipo de final ("final de
  torres", "bispos de cores opostas"…), material em palavras e a estrutura, se mudar.
* *Fase*: "final" se nenhum lado tem mais de 13 pontos em peças; "abertura" até o lance 12 com ≥ 28
  pontos em peças de cada lado; senão "meio-jogo".

**Foco.**
* *Ala*: destino do lance (a–c dama, d–e centro, f–h rei), sem lances de rei/roque, nos últimos 8 lances
  de cada cor. Predominante = 4+ lances, a ala líder tem 3+ e ≥ metade, sem empate. A linha projetada é
  medida à parte ("a linha do motor continua ali" / "leva o jogo para…").
* *Aproximação ao rei*: lance de peça que termina a ≤ 3 casas do rei adversário e mais perto do que
  estava; 3+ assim nos últimos 8 lances.
* *Avalanche*: o rei adversário abrigado numa ala (colunas a–c ou f–h, 1ª/2ª fileira), 2+ lances de peão
  recentes nessa ala e 2+ peões próprios ali já na 4ª fileira ou além.
* *Roques opostos*: os dois reis abrigados em alas diferentes.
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
NÃO abrigado na ala da dama — senão é avalanche). Sacrifício de qualidade (torre captura cavalo/bispo e
é recapturada no lance seguinte; se a avaliação de quem entregou cair > 1,5, vira "entrega de
qualidade"). Ida e volta (peça vai de X a Y e volta a X entre os últimos 12 lances da cor). Contagem de
tipos de lance (`move_tags`): garfo, cravada, peão passado, promoção, ataque ao rei, xeque; um
**sacrifício** só conta se a avaliação antes/depois (`eval_history`) mostrar queda ≤ 1 peão para quem
entregou — sem avaliação, não afirmamos.

**Segue o padrão?** Cada plano típico tem lances-chave (peça + casas/colunas de destino; avanço de peão
não conta recaptura). Lance-chave entre os últimos 10 da cor = **seguindo** (com os lances que
comprovam); senão, 4+ dos últimos 6 lances (sem rei/roque) na ala OPOSTA à do plano = **desviando**;
senão **ainda não iniciado** (com os lances-chave esperados). Se a linha do motor contém lances-chave,
aparece "o motor prevê …".

**Lances usados.** Por cor: lances por peça (roque à parte), capturas, xeques, quando rocou (número do
lance) ou "ainda sem roque"/"rei já se moveu sem roque" a partir do lance 10.

**Desempenho e atualização.** `read_game` é rápido o bastante para a thread da UI: medido em
`test_read_game_speed_middlegame` (Kasparov × Topalov até 24…cxd4, 48 meios-lances, com livro, histórico
e projeção de 10 lances): ~7 ms a frio e ~4 ms a quente nesta máquina (limite do teste: 20 ms). Os tipos de
lance ficam em cache por (posição, lance); o livro é consultado pelo EPD já calculado
(`OpeningBook.lookup_epd`). O painel recalcula na hora quando chega posição nova ou análise final e, com
análises parciais, no máximo a cada 250 ms (~4×/s).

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

## Evidência

`tests/unit/test_reading_structures.py` (FENs reais de cada estrutura, positivos e negativos;
passados/dobrados/isolados/atrasados/ilhas; casas fortes; colunas; saída da teoria com lance e teoria;
fase/material/finais) e `tests/unit/test_reading_flow.py` (tendência, projeção com manobra, trocas e
final de torres, roques opostos e avalanche, aproximação, rei exposto, Carlsbad com b4–b5 "seguindo",
Índia do Rei "desviando", estatísticas por cor, garfo e sacrifício confirmado, motivos, frases e tempo).
`tests/e2e/test_reading_gui.py`: painel offscreen (seções recolhíveis, limite de ~4×/s), Monitor
(partida acompanhada, parcial limitada, final na hora) e Planejador (linha planejada).
