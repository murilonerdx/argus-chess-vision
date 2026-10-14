# Benchmarks medidos

Todos os números abaixo vieram de execuções reais em 2026-10-13. Nenhum foi estimado.

**Máquina:** Linux x86-64 com 4 vCPUs e 15,7 GB de RAM, sem GPU. Python 3.12.3, ONNX Runtime
1.31.0, OpenCV 4.14.0, python-chess 1.11.2, PySide6 6.10.3, Stockfish 16.

**Como reproduzir:**
- `python -m argus.observability.benchmarks --suite all --boards 40 --games 4` gera os relatórios
  completos em `docs/benchmarks/latest/` (`report.json` e `recognition.csv`).
- `python scripts/sandbox_loop.py --games 100` gera `docs/benchmarks/sandbox-100/` (resumo, JSON
  por partida e PGN).

> Ainda não foram medidos aqui: Windows, DXcam e hardware de usuário final. Rode
> `scripts\benchmark.ps1 -Games 100` na máquina-alvo.

## Reconhecimento: CNN ONNX × templates

Amostras: 40 posições legais aleatórias por caso (seed fixa), com orientação alternada.
Algumas amostras têm destaque de último lance e outras têm coordenadas. A caixa do tabuleiro é
conhecida. O tempo inclui pré-processamento, inferência e pós-processamento.

| Backend | Calibração | Temas × tamanhos | Acerto por casa | Tabuleiros exatos | Erros marcados como confiáveis | p50 / p95 (ms) |
|---|---|---|---|---|---|---|
| CNN ONNX (fenshot v2) | nenhuma | 4 × {256, 400, 640} px | **100%** (12/12 casos) | **100%** | 0 | 7,3–10,5 / 8,2–13,0 |
| Templates | mesmo tema | 4 × 3 | 99,26–100% | 52,5–100% | 0 | 6,3–12,0 / 7,7–13,7 |
| Templates | tema "brown" aplicado a outro tema | 3 × 3 | 99,26–100% | 52,5–100% | 0 | 7,1–13,4 / 8,0–18,4 |

Leitura dos resultados:
- A CNN não precisa de calibração e acertou todos os casos.
- Os templates ficaram próximos com as peças limpas do laboratório. Falharam no tema "blue", com
  até 47,5% dos tabuleiros inexatos, e marcaram até 19 de 40 leituras como não confiáveis.
- A decisão de usar a CNN como padrão está na ADR 0002. Linhas completas em
  `docs/benchmarks/latest/recognition.csv`.

## Capturas reais do conjunto de teste do fenshot

O pipeline completo, com detecção automática da grade, foi rodado nas 8 capturas reais. Resultado:
8/8 conforme esperado.
- 7 leituras exatas: chess.com, lichess (Pretas embaixo), fen2image, Reddit escurecido, tema
  azul-claro, tela inteira com dois tabuleiros e mármore.
- 1 rejeição correta: o conjunto de peças "horsey", com confiança mínima de 0,46.
- O tempo com detecção foi de 55 a 399 ms. A detecção roda só na calibração e quando a grade se
  perde; frames normais usam a caixa calibrada.

## Motor (Stockfish 16, MultiPV 3, 2 threads, 64 MB)

| Orçamento | p50 (ms) | p95 (ms) | Profundidade média | nps médio |
|---|---|---|---|---|
| 0,1 s ("instantaneo") | 103,6 | 104,4 | 12,2 | 961 k |
| 0,45 s ("equilibrado") | 454,7 | 455,7 | 15,7 | 1,01 M |
| 2,0 s ("forte") | 2004,7 | 2006,6 | 19,5 | 974 k |

O cancelamento interrompe a análise em menos de 1 s (teste `test_cancel_is_fast`).

## Captura (MSS sob Xvfb, ritmo livre)

| Região | Frames entregues/s | Captura p50 / p95 (ms) |
|---|---|---|
| 320×320 | 971 | 0,66 / 1,03 |
| 640×640 | 427 | 2,24 / 2,62 |

O aplicativo limita a captura a 10–20 FPS (padrão 15). No E2E com a GUI, foram 15,0–20,0 FPS
estáveis, com p50 de 1,8–3,8 ms. Um display virtual não representa o DXcam no Windows.

## Laço de 100 partidas no laboratório

Configuração:
- O agente observa os pixels do tabuleiro renderizado.
- O Stockfish do agente tem 50 ms por lance.
- O adversário é o Stockfish com skill 3 e 20 ms por lance.
- As cores alternam a cada partida.

| Métrica | Valor |
|---|---|
| Partidas jogadas / concluídas | 100 / 100 (todas terminaram por mate) |
| Resultado do agente | 100 vitórias (50 de Brancas, 50 de Pretas) |
| Meios-lances totais / lances do agente | 6.350 / 3.200 |
| Lances confirmados visualmente | 3.100 (os 100 restantes são o lance de mate, que encerra a partida antes da verificação) |
| **Lances ilegais ou execuções falhas** | **0** |
| **Ações rejeitadas pelo tabuleiro** | **0** |
| Incidentes (dessincronia, oclusão, grade perdida, verificação) | 0 |
| Reconhecimento p50 / p95 / p99 | 11,4 / 16,2 / 22,9 ms |
| Frame estável → análise final p50 / p95 / p99 | 99 / 103 / 134 ms |
| Tempo total | 1.008 s |

Observação: durante esse laço rodaram também outros testes nesta máquina, o que pode ter inflado
um pouco os tempos. A rodada isolada de 4 partidas (`latest/report.json`) deu decisão p50 de
68 ms e p95 de 101 ms, com reconhecimento p50 de 11,0 ms.

## E2E com captura de tela real (Xvfb + MSS)

- `tests/e2e/gui_observe_region.py`:
  - seleção por arrasto: região física de 424×424;
  - captura a 15 FPS;
  - grade calibrada e posição inicial verificada;
  - lance externo e4 detectado e recomendação e7e5;
  - PARAR → estado `stopped`.
- `tests/e2e/gui_sandbox_screen_capture.py --move-window`:
  - partida de 65 meios-lances;
  - janela movida no 7º meio-lance, a região acompanhou e a grade recalibrou;
  - 0 ações rejeitadas.

## Força 0–100 calibrada contra o Maia

[benchmarks/bots/ladder.md](benchmarks/bots/ladder.md): com o modelo de erro ocasional, Força 30 ≈ Maia 1100,
Força 50 ≈ Maia 1500, e cada 10 pontos valem ~100–170 de Elo estimado (o mais forte faz ~65–75%).
Partidas bot × bot usam adjudicação (vantagem ≥ 7 peões por 6 lances ou ≈ 0 por 12 lances após o
lance 40), o que reduziu o tempo por partida de ~22 s para 4–10 s.

## Níveis do laboratório (round-robin motor × motor)

`uv run python scripts/strength_ladder.py --games 10 --time 0.05` — Stockfish 16, 1 thread, sem
visão (mede só a política de níveis; ADR 0007). Resultado completo em
[benchmarks/strength/ladder.md](benchmarks/strength/ladder.md).

| Nível | Pontuação (30 partidas) | Perda média por lance* |
|---|---|---|
| Iniciante | 0% | 43,8 cp |
| Convencional | 35% | 20,4 cp |
| Forte | 70% | 5,1 cp |
| Super inteligente | 95% | 0 |

\* em relação à melhor linha MultiPV que o próprio jogador viu (0,05 s); não é a perda medida por
uma análise independente mais profunda e **não é Elo**.

Leitura honesta: a ordem é estrita, mas a distância entre níveis vizinhos é grande (o nível de
cima venceu 9,5–10 de 10). Para partidas equilibradas — ganhar umas, perder outras — use o
**mesmo nível** para agente e adversário ou combine o agente com o *Skill Level* do Stockfish.

