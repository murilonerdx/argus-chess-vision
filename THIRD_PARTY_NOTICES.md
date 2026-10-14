# Avisos de terceiros (THIRD_PARTY_NOTICES)

Auditoria feita em 2026-10-13 a partir do código-fonte/metadados de cada projeto (detalhes em
`docs/research/open_source_audit.md`). **Revisão jurídica é necessária antes de qualquer
distribuição pública.**

## Resumo da situação de licença do produto

* O **código-fonte do ARGUS** é MIT (`LICENSE`).
* O aplicativo **importa python-chess (GPL-3.0-or-later)** em processo. Portanto qualquer
  **binário distribuído** (ex.: pacote PyInstaller) é uma obra combinada que deve ser
  distribuída sob **GPL-3.0**, com oferta do código-fonte correspondente. O MIT é compatível
  com a GPL, então o código do ARGUS pode compor essa obra.
* O **Stockfish (GPL-3.0)** roda como processo separado via UCI e **não é embutido** nos
  pacotes por padrão. Se for redistribuído junto, acompanhe o binário com a licença GPLv3 e
  link/cópia do código-fonte exato da versão distribuída. Separar processos **não** é
  presumido como solução automática de licenciamento.
* **PySide6/Qt** é usado sob LGPL-3.0: distribuir as bibliotecas Qt como DLLs/so
  substituíveis (modo `onedir` do PyInstaller), incluir textos de licença e permitir
  substituição pelo usuário.

## Dependências de execução

| Componente | Versão verificada | Licença | Uso | Obrigações |
|---|---|---|---|---|
| PySide6-Essentials / Qt 6 | 6.10.3 | LGPL-3.0 (ou GPL/comercial) | GUI, renderização SVG | Linkagem dinâmica, textos de licença, permitir troca das libs |
| python-chess (`chess`) | 1.11.2 | GPL-3.0-or-later | regras, FEN/PGN, UCI | Binários distribuídos sob GPL-3.0 + código-fonte |
| ONNX Runtime | 1.31.0 | MIT | inferência CPU | Aviso de copyright |
| NumPy | 2.5.4 | BSD-3-Clause | arrays | Aviso de copyright |
| OpenCV (headless) | 4.14.0.94 | Apache-2.0 | redimensionamento/cor | Aviso + NOTICE |
| python-mss | 10.2.0 | MIT | captura multiplataforma | Aviso de copyright |
| DXcam (Windows) | ≥ 0.3.0 | MIT | captura Desktop Duplication | Aviso de copyright |
| comtypes (dep. do DXcam) | — | MIT | COM | Aviso |
| psutil | 7.2.2 | BSD-3-Clause | CPU/RAM | Aviso |
| platformdirs | 4.13.0 | MIT | diretórios de dados | Aviso |
| Stockfish (externo) | 16 testado (Linux); 17.x recomendado no Windows | GPL-3.0 | motor UCI | Ver acima |

## Modelos e ativos incluídos no repositório

| Arquivo | Origem | Licença | Notas |
|---|---|---|---|
| `models/fenshot/chess-tiles-v2.onnx` (SHA256 `883f6a8e…248d`) | [scoriiu/fenshot @204f4ae](https://github.com/scoriiu/fenshot/tree/204f4ae8603530b1c32eaafdf77f4af20a8a9af9) | MIT (© 2026 SORTINO LABS S.R.L.) | Segundo o README upstream, o corpus de treino incluiu temas de terceiros apenas como entrada; somente os pesos são redistribuídos. Cópia da licença em `models/fenshot/LICENSE`. |
| `tests/fixtures/fenshot_golden/*` | fenshot (derivado de Elucidation/tensorflow_chessbot, MIT) | MIT | Goldens de paridade do pré-processamento. |
| `assets/pieces/cburnett/*.svg` | Colin M.L. Burnett, via lichess-org/lila (cópia do fenshot) | Multi-licença GPL/BSD/GFDL — usamos sob a opção BSD com atribuição | Atribuição: "Chess pieces by Colin M.L. Burnett". |
| lc0 v0.31.2 (opcional, `engines/lc0/`) | [LeelaChessZero/lc0](https://github.com/LeelaChessZero/lc0) — binário oficial (Windows, com `dnnl.dll`/mimalloc) ou compilado da tag | GPL-3.0 (oneDNN: Apache-2.0; mimalloc: MIT) | Processo separado, baixado só com `-WithMaia`; não é distribuído com o app. |
| Redes Maia 1100/1500/1900 (opcional, `engines/maia/`) | [CSSLab/maia-chess v1.0](https://github.com/CSSLab/maia-chess) | GPL-3.0 | Baixadas com SHA256 fixo só com `-WithMaia`. |
| Eigen 3.4.0 (só para compilar o lc0 no Linux) | gitlab.com/libeigen/eigen | MPL-2.0 | Não é distribuído. |
| `assets/openings/*.tsv` | lichess-org/chess-openings @a6189a3 | domínio público / CC0 1.0 | Nomes e lances de 3.865 aberturas (ECO); ver `assets/openings/README.md`. |
| Ícones em `src/argus/ui/icons.py` | Desenhados para este projeto | MIT | — |

## Não incluídos / apenas baixados para teste

* Capturas de tela de teste do fenshot (`scripts/fetch_fixtures.py`): baixadas sob demanda
  num commit fixo com verificação SHA256; **não versionadas** aqui porque retratam interfaces
  de sites de terceiros.
* Modelos honi05 (Hugging Face, CC0) e NAKSTStudio YOLOv8m (AGPL-3.0): **não utilizados** —
  ver auditoria.
