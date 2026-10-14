# ARGUS Chess Vision

Agente visual **local-first** para Windows: observa **somente** a região da tela que você
selecionar, reconstrói o tabuleiro com uma CNN ONNX em CPU, acompanha a partida com
`python-chess` validando cada transição por lances legais e consulta o **Stockfish** para
recomendações. A execução automática de lances existe **apenas no Laboratório local** — um
tabuleiro do próprio aplicativo — e cada lance executado é confirmado visualmente.

> Sem nuvem, sem conta, sem API paga, sem LLM no laço crítico, sem GPU obrigatória.
> **Não use para obter ajuda em partidas contra humanos.** Ver
> [docs/security_and_fair_play.md](docs/security_and_fair_play.md).

Estado detalhado (o que foi validado e o que não foi): [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).

---

## Instalação no Windows 10/11 (x64)

Pré-requisito: Git (ou baixe o ZIP do repositório). **Um único comando instala tudo:**

```powershell
git clone https://github.com/murilonerdx/eyedrex.git
cd eyedrex
install.cmd          # ou: powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Shortcut
```

Depois é só **`run.cmd`** (ou o atalho na Área de Trabalho criado com `-Shortcut`).

O instalador baixa **tudo de uma vez** e guarda em `vendor\`:

| Item | Destino | Verificação |
|---|---|---|
| uv 0.11.32 | `vendor\tools\uv\` | SHA256 fixo |
| Python 3.12 | `vendor\python\` | gerenciado pelo uv |
| Todas as dependências (`uv.lock`: PySide6, ONNX Runtime, OpenCV, python-chess, MSS, DXcam, testes) | `.venv\` (cache em `vendor\uv-cache\`) | hashes do `uv.lock` |
| Stockfish 17.1 oficial (testa AVX2 → SSE4.1 → x86-64 e fica com o que roda no seu CPU) | `engines\stockfish.exe` | SHA256 fixo |
| Capturas de teste do fenshot | `tests\fixtures\external\` | commit fixo + SHA256 |

* **Rodar de novo não baixa nada** que já esteja em `vendor\` com o hash certo (≈ 2 s).
* **Sem internet / outro PC:** copie a pasta do projeto inteira (com `vendor\`, ~0,9 GB) e rode
  `install.cmd -Offline` — reinstala tudo localmente.
* Opções: `-SkipStockfish`, `-SkipFixtures`, `-WithPackaging` (PyInstaller), `-Shortcut`, `-Offline`,
  `-WithMaia` (lc0 v0.31.2 oficial + redes Maia 1100/1500/1900, SHA256 fixo; no Linux,
  `scripts/install.sh --with-maia` compila o lc0 da tag oficial).
* Linux x86-64: `scripts/install.sh` (mesmas etapas, mesmo cache).

O Stockfish (GPLv3) é um programa separado, guardado em `engines\` com sua licença. O app procura,
nesta ordem: caminho configurado na página **Motor** → `ARGUS_STOCKFISH` → `engines\` → `PATH` →
`Program Files`.

## Executar

```powershell
run.cmd                         # abre o app (sem janela de console)
scripts\dev.ps1 -Page sandbox   # abre direto no Laboratório, com console/log
```

### Fluxo de 60 segundos (laboratório)

1. **Laboratório** (barra lateral) → escolha a cor do agente e o nível do adversário Stockfish.
2. Em *Observação*, mantenha **"Captura de tela desta região (DXcam/MSS)"** — o agente vai
   enxergar os pixels reais do tabuleiro na tela — ou use "Renderização interna" em VMs/RDP.
3. **Ativar agente**. Veja no **Monitor**: preview da captura com a grade, posição reconstruída
   com confiança por casa, FEN, avaliação/MultiPV, lances, FPS e latências.
4. O agente joga, cada lance aparece como *"Lance … confirmado na tela em N ms"*.
5. **PARAR** (botão vermelho sempre visível, **F12**, `Ctrl+Shift+X`, ou o atalho global
   opcional) interrompe captura, análise e autoplay imediatamente e devolve o tabuleiro a você.

### Níveis do agente e aprendizado (Laboratório)

* **Nível do agente** e **Nível do adversário**: *Iniciante*, *Convencional*, *Forte* e
  *Super inteligente* (sempre o melhor lance). Os níveis sorteiam entre as melhores linhas do
  Stockfish com teto de perda por lance — perdem e ganham partidas de verdade. O adversário também
  pode usar o *Skill Level* nativo do Stockfish (0–20).
* **Aprender com as partidas do laboratório**: cada partida guarda (SQLite local) o resultado de
  cada lance das aberturas jogadas; nas próximas, entre os lances aceitáveis do nível, o agente
  prefere os que levaram a vitórias e evita os que perderam. Não vale para o Super inteligente.
* **Você escolhe**: na vez do agente aparecem os candidatos (com as probabilidades e tipos acima)
  e ele executa o lance em que você clicar em **Jogar**.
* **Estilo do agente** (Equilibrado / Agressivo / Posicional) e, em cada candidato, a **chance de o
  nível sortear** aquele lance.
* **Desempenho por nível**: placar V/E/D, % de pontos e perda média por lance para cada par de
  níveis; botão para limpar.
* Medir os níveis entre si: `uv run python scripts/strength_ladder.py --games 10`
  (resultado em [docs/benchmarks/strength/ladder.md](docs/benchmarks/strength/ladder.md)).

Só no Laboratório: nada disso joga em telas de outros jogos/sites (ver
[docs/security_and_fair_play.md](docs/security_and_fair_play.md)).

### Jogar, treinar e se divertir

* **Força 0–100** (ou os presets) para o agente e para o adversário, **Maia 1100/1500/1900** (rede
  que joga como pessoas daquele rating, opcional: `install.cmd -WithMaia`) e **7 personalidades**:
  Equilibrado, Atacante, Muralha, Gambiteiro, Caótico, Posicional e **Rival** (estuda os SEUS lances e
  procura as posições onde você costuma errar).
* **Jogo natural**: erra pouco em lances óbvios (recapturas) e mais em posições complexas, táticas ou
  com pouco tempo. **Nivelamento automático**: a força se ajusta depois de cada partida para o placar
  ficar perto de 50%.
* **Relógio** (1+0, 3+2, 5+0, 10+5) com queda de bandeira; **início com vantagem** (o agente joga sem
  dama/torre/cavalo) ou **Chess960** (sem roque).
* **Ao vivo**: narração em português ("Garfo de cavalo!", "Peão passado avançando!"), resumo no fim
  com precisão de cada lado, momento decisivo e melhor momento; peças animadas e sons (Windows).
* **Jogar & Treinar**: torneio entre personalidades e Maia com classificação; seu **rating local**
  com gráfico; **conquistas**; **treino dos seus erros** (cada erro seu no Monitor ou no Laboratório
  vira um exercício).
* **Planejador**: **Adivinhe o lance** (3 pontos se for o melhor, 1 se estiver no top 3), **Desafio do
  plano** (o bot procura onde quebrar o seu plano) e "Humanos ~1500 jogam aqui" (Maia).

Medições: [docs/benchmarks/bots/ladder.md](docs/benchmarks/bots/ladder.md).

### Modo treinador: escolha sua cor e receba o lance a cada jogada

1. **Monitor → "Eu jogo de: Brancas/Pretas"** (deixe marcado "Minha cor está embaixo na tela").
2. **Selecionar região**: uma camada transparente cobre cada monitor; arraste sobre o tabuleiro,
   ajuste pelos *handles*/setas e clique em **✔ Confirmar e iniciar** (ou Enter / duplo clique;
   `M` = monitor inteiro, `W` = janela sob o cursor no Windows, `Esc`/clique direito cancela).
   Mantenha a janela do ARGUS **fora** da área do tabuleiro (o app avisa se ela estiver por cima).
3. A análise **começa sozinha** ao confirmar. A partir daí, em tempo real:
   * na sua vez: **"SUA VEZ — jogue Cf3 (g1 → f3)"**, seta no tabuleiro, plano dos próximos lances
     e avaliação do seu ponto de vista;
   * na vez do adversário: "Vez do adversário — aguardando", com a resposta mais forte dele;
   * **cada lance** (seu e do adversário) é avaliado: melhor lance · boa · imprecisão · erro ·
     erro grave, com o melhor lance alternativo; o PGN exportado sai anotado (`?!`, `?`, `??`).

**Suas opções de lance** (ao lado da instrução): até 8 candidatos do Stockfish (ajuste em
"Opções de lance"), cada um com avaliação, **pontuação esperada**, barra de **vitória/empate/derrota**
do modelo do Stockfish, qualidade, tipos (xeque, captura, sacrifício, ataque ao rei,
desenvolvimento, roque, peão passado, lance tranquilo…) e o plano. Botões **Melhor lance**,
**Mais seguro**, **Agressivo** e **Posicional** mostram uma opção de cada tipo; clicar num lance
troca a seta e o plano — você escolhe e joga.

* **Setas coloridas**: cada opção tem uma cor (a mesma da lista) e o rótulo com a pontuação
  esperada; a escolhida fica em destaque ("Setas: só a escolhida" mostra só ela).
* **Jogadas conhecidas / "jogada encontrada"**: o nome da abertura em andamento (livro do Lichess,
  3.865 linhas) e a lista de lances desta posição que seguem linhas nomeadas.
* **Acompanhar a opção escolhida**: vira um plano; o Monitor diz se ele está sendo seguido, se o
  adversário saiu dele (contra-jogada) ou você saiu, e o gráfico **"O plano ainda vale?"** mostra a
  avaliação a cada lance contra o valor que o plano prometia.

### Planejador: monte as suas próprias jogadas

Na página **Planejador** (ou "Abrir no Planejador" no Monitor) você move as peças dos dois lados
e o Stockfish recalcula a cada lance: avalia o seu lance, mostra a melhor resposta e a melhor
continuação a partir dele, as opções com setas coloridas, as jogadas conhecidas e o gráfico da
linha. **Jogar a melhor resposta**, **Completar a linha**, ◀ Voltar / Avançar ▶, FEN. **Usar como
plano no Monitor** faz o Monitor acompanhar essa linha na partida.

"Analisar os dois lados" mostra o melhor lance de quem estiver na vez. Use contra o computador,
em treino ou análise — em partidas contra pessoas as plataformas proíbem assistência de motor.

### Detalhes da observação Se a partida não estiver na posição inicial, o app pede lado a jogar, roques e en
passant — nada disso é inventado a partir da imagem. Orientação é detectada com confiança e pode
ser invertida no Monitor.

Outras entradas: **Abrir imagem** (Estúdio de visão: 64 predições com top-2, correção manual,
comparação CNN × templates, salvar exemplo opt-in) e **Importar PGN** (replay no laboratório).

## Testes, lint e benchmarks

```powershell
scripts\test.ps1             # ruff + mypy + pytest (offscreen)
scripts\test.ps1 -Fast       # sem as partidas completas
scripts\test.ps1 -Fixtures   # também baixa as capturas reais do fenshot (commit fixo + SHA256)
scripts\benchmark.ps1 -Games 100   # reconhecimento, motor, captura e laço de 100 partidas
scripts\package.ps1          # build PyInstaller onedir + zip + SHA256SUMS
```

Linux (desenvolvimento/CI): `uv sync && QT_QPA_PLATFORM=offscreen uv run pytest`; o E2E com
captura de tela real roda com `xvfb-run -a uv run python tests/e2e/gui_sandbox_screen_capture.py`.

Resultados medidos: [docs/benchmarks.md](docs/benchmarks.md).

## Como funciona

```
região da tela → DXcam/MSS (10–20 FPS, buffer de 2, descarta obsoletos)
 → portão de estabilidade (só reconhece após N frames sem mudança)
 → grade 8×8 (port do detector do fenshot) → 64 tiles → CNN ONNX (1 batch, ~10 ms)
 → detector de oclusão → reconciliação com sucessores legais (python-chess)
 → Stockfish (processo UCI, cancelável, MultiPV) → [laboratório] executor seguro → verificação visual
```

Detalhes: [docs/architecture.md](docs/architecture.md) · decisões em [docs/decisions/](docs/decisions/)
· auditoria de projetos em [docs/research/open_source_audit.md](docs/research/open_source_audit.md).

## Estrutura

```
src/argus/   app, bootstrap, domain, capture, vision, chess, execution, orchestrator,
             sandbox, observability, storage, ui
models/      chess-tiles-v2.onnx (fenshot, MIT) + manifest.json (SHA256)
assets/      peças SVG cburnett
tests/       unit, integration, e2e (+ fixtures)
scripts/     bootstrap/dev/test/benchmark/package (.ps1), fetch_fixtures, sandbox_loop
docs/        arquitetura, ADRs, auditoria, benchmarks, segurança, treinamento
```

Dados locais (preferências, histórico SQLite, logs, gravações opt-in) ficam em
`%LOCALAPPDATA%\argus\ARGUS Chess Vision` (sobrescreva com `ARGUS_DATA_DIR`).

## Licença

Código do ARGUS: MIT. Atenção: o app importa **python-chess (GPL-3.0)**, então **binários
distribuídos** são GPL-3.0; PySide6 é LGPL-3.0; Stockfish é GPL-3.0 e não é embutido. Ver
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Peças: Colin M.L. Burnett (BSD).
