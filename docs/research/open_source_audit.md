# Auditoria de projetos open source

Data: 2026-10-13. Método: clone raso do repositório (quando acessível pela rede do ambiente),
leitura de README, licença, código e testes. Infraestrutura de auditoria sem acesso ao
Hugging Face (bloqueado pela política de rede: HTTP 403 no proxy) — itens do HF ficaram
**não auditados** e por isso não foram adotados.

| # | Projeto | Versão/commit | Licença | Decisão | Justificativa |
|---|---|---|---|---|---|
| 1 | [Kizsler/chess-screen-analyzer](https://github.com/Kizsler/chess-screen-analyzer) | `f7ef707` (2026-02-03) | MIT | **Referência apenas** | Tkinter + heurísticas específicas do chess.com (`board_detector.py` lê cores de casas/peças). Útil como referência de fluxo (seleção → overlay → Stockfish); nenhum código copiado. A seleção de região aqui foi reimplementada em Qt com DPI por monitor. |
| 2 | [scoriiu/fenshot](https://github.com/scoriiu/fenshot) | `204f4ae` (2026-10-12) | MIT | **Adaptado (port com paridade)** | Pacote TypeScript, não importável em Python. Portamos `detect.ts` (localização da grade), `tiles.ts` (pré-processamento) e a lógica de `recognize.ts`/`fen.ts` para NumPy, e usamos o ONNX `chess-tiles-v2` (1,29 MB, entrada `[N,1024]`, saída `[N,13]`). **Paridade verificada**: cantos idênticos ao golden, tiles com erro médio 0,0079 / máx 0,229 (limites do teste upstream: 0,01 / 0,25), FEN do golden exato, e as 8 capturas reais do conjunto de teste upstream reproduzidas (7 acertos exatos + 1 rejeição por baixa confiança), igual à suíte TS. |
| 3 | [zealousMW/VisionChess](https://github.com/zealousMW/VisionChess) | `97429b0` (2025-11-09) | **Sem arquivo de licença** | **Rejeitado (código)** | Sem licença = todos os direitos reservados. Também inclui pesos `.h5` (Keras/pickle-like) e um binário Stockfish no repositório. Apenas leitura conceitual (calibração/execução por mouse); nada copiado. |
| 4 | [ra1nty/DXcam](https://github.com/ra1nty/DXcam) | `1e595ff` / PyPI ≥ 0.3.0 | MIT | **Adotado** (Windows) | Desktop Duplication, regiões relativas ao output; integração converte a região física do desktop virtual usando `DesktopCoordinates` do output DXGI. **Não validado em Windows nesta infraestrutura.** |
| 5 | [BoboTiG/python-mss](https://github.com/BoboTiG/python-mss) | 10.2.0 | MIT | **Adotado** (fallback e Linux/macOS) | Validado: captura real de região sob Xvfb a 20 FPS (p50 3,8 ms para 662×662). |
| 6 | [official-stockfish/Stockfish](https://github.com/official-stockfish/Stockfish) | testado 16 (pacote Ubuntu) | GPL-3.0 | **Adotado** (processo externo, UCI) | Não embutido no repositório; detecção por caminho configurado, `ARGUS_STOCKFISH`, `engines/`, PATH e locais comuns. |
| 7 | [python-chess](https://python-chess.readthedocs.io/) | 1.11.2 | **GPL-3.0-or-later** | **Adotado** | Regras, SAN/UCI, PGN, UCI assíncrono. Consequência: binários distribuídos sob GPL-3.0 (ver THIRD_PARTY_NOTICES). |
| 8 | [honi05/chess-piece-cnn](https://huggingface.co/honi05/chess-piece-cnn) | — | CC0 (declarado) | **Não auditado / não adotado** | Hugging Face bloqueado nesta infraestrutura. Pesos PyTorch exigiriam conversão para ONNX e testes de paridade; reavaliar quando houver acesso. |
| 9 | [honi05/chess-positions-cv](https://huggingface.co/datasets/honi05/chess-positions-cv) | — | CC0 (declarado) | **Não auditado** | Mesmo motivo. |
| 10 | [honi05/chess-piece-yolo](https://huggingface.co/honi05/chess-piece-yolo) | — | — | **Não avaliado** | Só seria avaliado se o classificador por célula falhasse — não falhou nos casos medidos. |
| 11 | [NAKSTStudio/yolov8m-chess-piece-detection](https://huggingface.co/NAKSTStudio/yolov8m-chess-piece-detection) | — | AGPL-3.0 | **Rejeitado por padrão** | Pesado (YOLOv8m) e AGPL; desnecessário para tabuleiros 2D alinhados. |
| 12 | [richardhbtz/chess-vision](https://github.com/richardhbtz/chess-vision) | `85570d7` (2026-02-19) | **Sem arquivo de licença** | **Referência conceitual apenas** | MobileNetV3-Small + export ONNX; sem licença, nada copiado. |

## Comparação de backends de reconhecimento

Medido (não estimado) em `docs/benchmarks.md`:

* **CNN ONNX fenshot v2** (padrão): generaliza entre temas e tamanhos sem calibração; ~10 ms por
  posição (64 casas num único batch) em CPU.
* **Template matching** (`argus.vision.templates`, implementação própria): calibrado numa posição
  conhecida; competitivo no mesmo tema, mas exige recalibração e degrada entre temas.
* **Método fenshot** = o próprio backend CNN acima (port fiel), incluindo detecção da grade.

Decisão: CNN ONNX como padrão; templates como baseline/alternativa leve para tabuleiros fixos.
Treinar um modelo novo **não** se justificou (ver `docs/training.md`).
