# ADR 0011 — Atalhos configuráveis, paleta de comandos, achar tabuleiro e modo vigia

**Status:** aceito · 2026-10-14

**Contexto.** Pedido: menos cliques para começar a observar um tabuleiro. Antes, o único caminho
era "Selecionar região" (arrastar um retângulo sobre a tela) e os únicos atalhos eram PARAR
(F12, Ctrl+Shift+X, Ctrl+.) e Ctrl+1..9 das páginas. Também se pediu salvar o PGN do Monitor
sem depender de "Exportar PGN…".

**Decisão.**

| Recurso | Onde | Como |
|---|---|---|
| Registro de ações | `ui/bindings.py::ACTIONS` | id estável, rótulo, atalho padrão, se pode ser global, palavras-chave da paleta |
| Atalhos padrão | idem | Ctrl+R região · Ctrl+Shift+F achar tabuleiro · Ctrl+Return iniciar/parar · Ctrl+P pausar · Ctrl+I inverter · Ctrl+L Planejador · Ctrl+N partida no Laboratório · Ctrl+K paleta · Ctrl+E PGN · Ctrl+Shift+V vigia. PARAR e Ctrl+1..9 continuam fixos e contam como conflito |
| Preferências | `settings.extra["bindings"]` | `{id: {"seq": "Ctrl+…", "global": bool}}`, só o que difere do padrão; nenhum campo novo na dataclass `Settings` |
| Rebind ao vivo | `ShortcutManager.apply` | recria os `QShortcut` (contexto de aplicativo) a cada "Aplicar atalhos"/"Salvar"; inválido ou em conflito fica desativado, com log + aviso (toast e tabela) |
| Validação | `bindings.normalize/problems` | rejeita texto que o Qt não entende, mais de um acorde e tecla sem Ctrl/Alt/Meta (Shift+A impediria digitar "A"); F1–F35, Pause e Print valem sozinhas. Em conflito, a 1ª ação na ordem do registro mantém o atalho |
| Atalhos globais | `hotkeys.GlobalHotkey` | opt-in por ação (só as que fazem sentido fora do app: região, achar, iniciar/parar, pausar, vigia); `RegisterHotKey` com id único por registro; fora do Windows o atalho interno vale e aparece o aviso "apenas no Windows". O disparo chega à UI por sinal enfileirado |
| Tela de configuração | `SettingsPage` (grupo "Atalhos") | tabela ação → `QKeySequenceEdit` + "global"; conflitos destacados enquanto se digita; "Aplicar atalhos" e "Restaurar padrões" |
| Paleta de comandos | `ui/components/command_palette.py` | popup sem moldura; busca por subsequência sem acento/maiúscula; DP O(\|consulta\|·\|texto\|) com bônus de início do texto (6), início de palavra (4), contiguidade (4,5) e penalidade por buraco (0,2/char); destaca as letras casadas; ações + páginas + PARAR; setas, PgUp/PgDn, Enter, Esc |
| Achar tabuleiro | `capture/board_finder.py` | algoritmo abaixo; `find_on_screen()` varre cada monitor via MSS (retângulos físicos de `list_monitors`) e devolve `Region` física com 4% de margem presa ao monitor |
| Botão/atalho no Monitor | `MonitorPage.find_btn`, `MainWindow.find_board` | varredura em thread daemon (`ui/board_scan.py::BoardScanner`) → sinal Qt → `MainWindow._region_selected` (o MESMO caminho de "Confirmar e iniciar": salva a região, avisa se a janela cobre, inicia a observação) |
| Janela do próprio ARGUS | `board_scan.drop_covered` | tabuleiros com > 25% da área sob uma janela visível do ARGUS (Monitor, Laboratório e Planejador desenham tabuleiros) são descartados e a mensagem diz isso |
| Modo vigia | `board_scan.WatchMode/WatchLogic`, `settings.extra["watch_mode"]` (desligado por padrão), `["watch_interval_s"]` (3 s) | com o Monitor ocioso, varre a cada N s; mesmo tabuleiro em 2 varreduras SEGUIDAS no mesmo lugar (IoU ≥ 0,85) → seleciona e observa; sessão rodando ou seleção manual aberta → não varre; status no Monitor ("Vigiando a tela…") |
| PGN automático | `SessionManager.autosave_pgn`, `settings.extra["autosave_pgn"]` (padrão ligado) | `app_data_dir()/pgn/AAAA-MM-DD_HHMMSS.pgn` no fim da partida (Monitor) e ao parar uma sessão do Monitor com lances; não repete o mesmo conteúdo (sessão + nº de lances) |

**Algoritmo do localizador (`find_boards`).** Próprio; NumPy/OpenCV na CPU; quadros só em memória.

1. *Varredura grossa:* para cada tamanho de casa (progressão de 6% de ~14 px até o menor lado
   da tela / 8) a tela em cinza é reduzida para a casa virar 8 px; com a imagem integral, a soma
   alternada `(-1)^(i+j)` das 64 médias de casa dá `d` = média das casas pares − ímpares em todas
   as posições (passo de 1/4 de casa). `z = |d| / (2·desvio das 64 médias)`: 1,0 num tabuleiro
   vazio, 0,77–0,91 com 30–32 peças (posição inicial e uma Italiana, 4 temas; medido), ~0 em texto,
   gradiente, listras e planilhas. Normalizar pelo desvio dos PIXELS dava 0,45–0,66 com peças e
   perdia tabuleiros do tema azul — trocado. Máximos locais com `z ≥ 0,4`, supressão por escala e
   global (até 16 candidatos).
2. *Refino:* busca (casas inteiras → sub-casa → 1 px) de posição e lado que maximizam `|d|` em
   resolução cheia. Como `|d|` às vezes prefere uma janela deslocada de uma casa (troca uma coluna
   cheia de peças por uma de fundo), a escolha entre deslocamentos inteiros usa a cor de cada casa
   (mediana do anel interno, imune às peças).
3. *Ajuste às linhas:* cada uma das 7+7 linhas internas é localizada pelo degrau de cor entre
   casas vizinhas (mediana de 40 pontos, longe dos cantos; centróide subpixel) e a grade regular é
   ajustada por mínimos quadrados. Toda linha precisa de degrau ≥ 25% do contraste e resíduo
   ≤ max(2 px, 4% da casa): uma grade comprimida (tabuleiro cortado pela borda da tela) é descartada.
   Se falhar, `vision/board_locator.py` dá uma segunda proposta no recorte.
4. *Verificação RGB:* dois grupos de cor separados (≥ 18), ≥ 58/64 casas no grupo da sua
   paridade, nenhuma borda com 5+ casas fora do padrão, casas uniformes e padrão que NÃO continua
   além das 8 casas (fundo de transparência de editores, tabuleiro de damas 10x10).

**Medições** (`python scripts/bench_board_finder.py`, CPU x86_64 com 4 núcleos, 2026-10-14, com
outros processos rodando; sementes diferentes das usadas para ajustar os limiares):

| Tela | Telas com tabuleiro | Tabuleiros achados (IoU ≥ 0,9) | IoU médio | Detecções extras | Falsos positivos (telas sem tabuleiro) | Tempo mediana / p95 / máx |
|---|---|---|---|---|---|---|
| 1920×1080 | 100 | 139/139 | 0,999 | 0 | 0 em 40 | 192 / 226 / 262 ms |
| 2560×1440 | 30 | 41/41 | 0,999 | 0 | 0 em 10 | 358 / 407 / 467 ms |
| 3840×2160 | 20 | 30/30 | 0,998 | 0 | 0 em 8 | 921 / 1154 / 1189 ms |

Telas sintéticas: gradiente + ruído, 14 painéis com texto, planilha (zebrada ou não), grade de
células quadradas sem alternância, 1–2 tabuleiros de 120–1000 px (temas brown/green/blue/slate,
orientação, coordenadas internas, moldura com coordenadas externas, destaque do último lance,
posições aleatórias). Capturas reais do fenshot (`scripts/fetch_fixtures.py`; testadas com
`--real`): chess.com, lichess (3 temas, incluindo mármore), Reddit (foto com sombra) e um site
azul — IoU ≥ 0,996 com a caixa de referência anotada pelos pixels (`REAL_TRUTH` no teste) em
todas; o tabuleiro cortado pela borda de cima em `whole-screen-two-boards.png` NÃO é oferecido e
o outro é achado; nenhuma detecção na página sem tabuleiro; ~90–230 ms por imagem. A meta (< 1,5 s numa tela 1920×1080 em CPU) é coberta por
`test_full_hd_scan_is_fast`.

**Custo do vigia.** Uma varredura a cada 3 s numa tela 1080p ≈ 0,2 s de CPU de um núcleo
(~7%), só enquanto o Monitor está ocioso; nada é gravado em disco.

**Escopo e fair play.** "Achar tabuleiro" e o vigia apenas escolhem a REGIÃO que o próprio
ARGUS captura (equivalente a arrastar o retângulo à mão) e iniciam a observação. Nada é
clicado, digitado ou desenhado sobre outras janelas; não há sobreposição de dicas em
tabuleiros online; autoplay continua exclusivo do Laboratório. Atalhos globais só disparam
ações do ARGUS e o registro é por combinação (não há captura de teclado). PARAR também desliga
o vigia (toda automação para). Quando o usuário para uma sessão, o vigia volta, mas ignora o
tabuleiro naquele lugar até ele sumir da tela — senão a observação recomeçaria sozinha segundos
depois de o usuário pará-la.

**Limitações.** Só tabuleiros alinhados aos eixos (sem perspectiva/rotação), de 120 px ou mais,
inteiros e sem janela por cima; casas hachuradas (impressão, `fen2image-italian.png`) não são
detectadas; texturas fortes além do mármore do lichess, tabuleiros 3D e temas com cores de
mesma luminância não foram medidos. Atalhos globais não foram testados em desktop Windows nesta
infraestrutura (o caminho fora do Windows é testado). A varredura usa MSS também no Windows
(uma captura por monitor, sem DXcam).

**Alternativas consideradas.** Rodar apenas `board_locator` na tela inteira: ele assume UM
tabuleiro dominante e projeta gradientes da imagem toda (a planilha e o texto competem); serve
bem no recorte, por isso virou a segunda opinião. Cantos-X (detector de sela + reticulado):
mais caro e frágil com peças grandes sobre os cantos. Template matching por tema: não generaliza.

**Evidência.** `tests/unit/test_binds_board_finder.py` (telas sintéticas com IoU ≥ 0,9, todos os
temas/orientações, zero falso positivo, distratores, tabuleiro cortado, JPEG e escala 0,8,
capturas reais, tempo, `find_on_screen` com captura injetada), `tests/unit/test_binds_core.py`
(busca da paleta, validação/conflitos/rebind, global fora do Windows, lógica do vigia, PGN
automático), `tests/e2e/test_binds_gui.py` (offscreen: Ctrl+K abre a paleta e executa; rebind
ao vivo; conflito destacado e atalho desativado; Ctrl+Shift+F numa tela falsa usa o caminho de
confirmação; janela do ARGUS descartada; vigia seleciona após 2 varreduras, respeita a parada do
usuário e PARAR o desliga).
