# Arquitetura

Processo desktop único, modular, com o motor em subprocesso. Sem servidor, sem nuvem, sem
GPU obrigatória.

```text
[UI Qt (thread principal)]  ←sinais enfileirados—  QtControllerBridge
   │ select_region / start / pause / resume / stop          ▲ eventos tipados (snapshots imutáveis)
   ▼                                                         │
SessionController ── thread "argus-orchestrator" (dono único do estado)
   │  get_frame() sempre o MAIS NOVO (ring buffer 2, descarta obsoletos)
   │      ▲
   │  ThreadedCapture ── thread "argus-capture-*": DXcam | MSS | replay | interno (10–20 FPS)
   ▼
StabilityGate (miniatura 64×64, diff por célula, N frames estáveis) ── só então:
   ▼
BoardRecognizer: rgb→cinza ITU-601 → recorte bilinear 256² → 64 tiles 32² → ONNX (1 batch)
   │              + detector de oclusão (centro × cantos) + orientação com confiança
   ▼
GameTracker + LegalReconciler: sucessores legais (prof. 1 e 2) × probabilidades por casa
   │   UNCHANGED | MOVES | UNCERTAIN (sem margem) | NO_MATCH (→ LOST, executor desarmado)
   ▼
AnalysisService (thread "argus-engine", fila de tamanho 1) → StockfishClient (subprocesso UCI)
   │   nova posição cancela a anterior; resultados de position_id antigo são descartados
   ▼
[somente SANDBOX_AUTOPLAY] LocalSandboxExecutor → SafetyGuard → cliques sintéticos no widget
   ▼
Verificação: o próximo frame estável precisa mostrar o lance (timeout → ERRO, desarma)
```

## Pacotes (`src/argus`)

| Pacote | Responsabilidade |
|---|---|
| `domain/types.py` | `Region`, `CapturedFrame`, `ObservedSquare`, `BoardObservation`, `ChessPosition`, `EngineAnalysis`, `AppState` — todos `frozen` |
| `capture/` | `CaptureProvider` (`start/stop/set_region/get_frame/get_metrics`), DXcam, MSS, replay/interno, monitores físicos, portão de estabilidade |
| `vision/` | port do fenshot (`board_locator`, `grid`), `OnnxTileClassifier` (manifesto + SHA256), `TemplateMatchClassifier`, `BoardRecognizer` |
| `chess/` | FEN/orientação/restrições, `LegalReconciler`, `GameTracker`, `StockfishClient`/`AnalysisService`, perfis, PGN, treinador (`coach.py`: instrução por cor e avaliação de cada lance) |
| `execution/` | `ActionExecutor`, `NoOpExecutor` (padrão), `LocalSandboxExecutor`, `SafetyGuard`, transformações de coordenadas |
| `orchestrator/` | `SessionController`, `StateMachine` (12 estados da spec), eventos |
| `sandbox/` | tabuleiro do laboratório (modelo clique-clique, render SVG, adversário Stockfish, runner headless) |
| `observability/` | métricas (p50/p95/p99, CPU/RAM), logs com rotação, benchmarks |
| `storage/` | preferências JSON, histórico SQLite |
| `ui/` | janela, páginas, componentes, overlay de região, ponte Qt, atalho global |

## Referenciais de coordenadas

1. **Físico do desktop** (DXcam/MSS, `Region`; origem pode ser negativa).
2. **Lógico Qt** por tela (`QScreen.geometry`), convertido por `ScreenMapping` ancorado na origem
   física real do monitor (Windows: `EnumDisplayMonitors` casado por nome `\\.\DISPLAYn`).
3. **Imagem** (pixels do frame; (0,0) = canto da região).
4. **Grade** (casas a1..h8 canônicas, `BoardGeometry` com orientação).

Qt 6 já declara *Per-Monitor DPI Aware v2* no Windows; `ensure_dpi_awareness()` cobre o caso sem Qt.

## Estados

`idle → calibrating → watching ⇄ recognizing → syncing → thinking → proposing → (executing-local →
verifying)`; `paused`, `error`, `stopped` alcançáveis a partir de estados ativos. Execução só a
partir de `proposing`. Transições inválidas lançam erro (testado).

## Garantias de segurança implementadas

* Autoplay só existe com `LocalSandboxExecutor` + alvo `AuthorizedSandboxTarget` definido nos
  módulos do ARGUS; o `SessionController` recusa `SANDBOX_AUTOPLAY` com outro executor.
* Antes de cada execução: armado, alvo autorizado, `position_id` atual, confiança ≥ 0,7,
  metadados verificados, vez do agente, lance legal, partida em andamento; idempotência por
  `move_id`, marcado ANTES do clique.
* `abort()` consultado antes de CADA clique, na thread que clica.
* STOP: desarma executor, cancela análise (`stop` UCI), para captura e encerra a thread — testado
  durante cálculo de 20 s (< 1,5 s).
