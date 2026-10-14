# Bots do laboratório × Maia (calibração da força 0–100)

Medido em 2026-10-14 (Stockfish 16, 0,05 s/lance, personalidade Equilibrado, jogo natural, adjudicação: ±7 peões por 6 lances ou ±0,2 por 12 lances após o lance 40).
Amostras pequenas: use como ordem de grandeza. As redes Maia imitam pessoas de 1100/1500/1900 no Lichess, mas a força delas jogando é mais comprimida que esses números.

## Contra o Maia (4 partidas por par)

Elo estimado por Bradley–Terry com âncora Maia 1500 (aproximado; poucas partidas).

| Bot | Pontos | Partidas | V | E | D | % | Elo estimado |
|---|---|---|---|---|---|---|---|
| Maia 1900 | 16 | 20 | 15 | 2 | 3 | 80% | 1591 |
| Maia 1500 | 13.5 | 20 | 12 | 3 | 5 | 68% | 1500 |
| Equilibrado 50 | 13 | 20 | 12 | 2 | 6 | 65% | 1483 |
| Maia 1100 | 9.5 | 20 | 9 | 1 | 10 | 48% | 1366 |
| Equilibrado 30 | 8 | 20 | 8 | 0 | 12 | 40% | 1314 |
| Equilibrado 10 | 0 | 20 | 0 | 0 | 20 | 0% | 890 |

Matriz (pontos da linha contra a coluna):

| | Equilibrado 10 | Equilibrado 30 | Equilibrado 50 | Maia 1100 | Maia 1500 | Maia 1900 |
|---|---|---|---|---|---|---|
| Equilibrado 10 | — | 0 | 0 | 0 | 0 | 0 |
| Equilibrado 30 | 4 | — | 1 | 2 | 0 | 1 |
| Equilibrado 50 | 4 | 3 | — | 3 | 1.5 | 1.5 |
| Maia 1100 | 4 | 2 | 1 | — | 1.5 | 1 |
| Maia 1500 | 4 | 4 | 2.5 | 2.5 | — | 0.5 |
| Maia 1900 | 4 | 3 | 2.5 | 3 | 3.5 | — |

## Degraus de 10 (2 partidas por par)

Elo estimado por Bradley–Terry com âncora na média = 1500 (aproximado; poucas partidas).

| Bot | Pontos | Partidas | V | E | D | % | Elo estimado |
|---|---|---|---|---|---|---|---|
| Equilibrado 90 | 15.5 | 16 | 15 | 1 | 0 | 97% | 2029 |
| Equilibrado 80 | 14.5 | 16 | 14 | 1 | 1 | 91% | 1900 |
| Equilibrado 70 | 12 | 16 | 12 | 0 | 4 | 75% | 1728 |
| Equilibrado 60 | 10 | 16 | 10 | 0 | 6 | 62% | 1605 |
| Equilibrado 50 | 6.5 | 16 | 6 | 1 | 9 | 41% | 1410 |
| Equilibrado 40 | 6 | 16 | 6 | 0 | 10 | 38% | 1383 |
| Equilibrado 30 | 4 | 16 | 4 | 0 | 12 | 25% | 1268 |
| Equilibrado 20 | 3.5 | 16 | 3 | 1 | 12 | 22% | 1237 |
| Equilibrado 10 | 0 | 16 | 0 | 0 | 16 | 0% | 941 |

Matriz (pontos da linha contra a coluna):

| | Equilibrado 10 | Equilibrado 20 | Equilibrado 30 | Equilibrado 40 | Equilibrado 50 | Equilibrado 60 | Equilibrado 70 | Equilibrado 80 | Equilibrado 90 |
|---|---|---|---|---|---|---|---|---|---|
| Equilibrado 10 | — | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| Equilibrado 20 | 2 | — | 0 | 1 | 0.5 | 0 | 0 | 0 | 0 |
| Equilibrado 30 | 2 | 2 | — | 0 | 0 | 0 | 0 | 0 | 0 |
| Equilibrado 40 | 2 | 1 | 2 | — | 1 | 0 | 0 | 0 | 0 |
| Equilibrado 50 | 2 | 1.5 | 2 | 1 | — | 0 | 0 | 0 | 0 |
| Equilibrado 60 | 2 | 2 | 2 | 2 | 2 | — | 0 | 0 | 0 |
| Equilibrado 70 | 2 | 2 | 2 | 2 | 2 | 2 | — | 0 | 0 |
| Equilibrado 80 | 2 | 2 | 2 | 2 | 2 | 2 | 2 | — | 0.5 |
| Equilibrado 90 | 2 | 2 | 2 | 2 | 2 | 2 | 2 | 1.5 | — |

## Antes da recalibração (registro do problema)

Com a curva anterior (sorteio em todo lance), forças vizinhas (15 pontos) davam 6–0 e até 'Força 20' vencia o Maia 1900 por 3/4 — a escala era comprimida e forte demais no início. Ver ADR 0010.
