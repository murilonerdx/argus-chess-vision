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
  com gráfico; **conquistas**; **Táticas & Finais** (cada erro seu no Monitor ou no Laboratório
  vira um exercício).
* **Planejador**: **Adivinhe o lance** (3 pontos se for o melhor, 1 se estiver no top 3), **Desafio do
  plano** (o bot procura onde quebrar o seu plano) e "Humanos ~1500 jogam aqui" (Maia).

Medições: [docs/benchmarks/bots/ladder.md](docs/benchmarks/bots/ladder.md).

### Modo treinador: escolha sua cor e receba o lance a cada jogada

1. **Monitor → "Eu jogo de"**: o padrão **Automático** usa a cor que está embaixo na tela e acompanha
   quando o tabuleiro inverte numa partida nova; ou escolha Brancas/Pretas. Se o ARGUS perder lances
   (janela coberta, animação rápida), ele recupera até 4 meios-lances pela legalidade ou se
   **reancora** na posição da tela.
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
**Adicionar ao repertório** guarda a linha planejada na página Repertório.

### Leitura da partida: para onde a partida caminha

No Monitor (coluna do Stockfish) e no Planejador, o painel **Leitura da partida** descreve a partida
em tópicos curtos, por regras explicáveis (sem motor próprio; usa as análises já calculadas):

* **Rumo** — tendência da avaliação nos últimos lances ("Sua vantagem cresce: +0,3 → +1,4") e para
  onde leva a linha principal do motor: manobras ("Cavalo g1→f3→d4"), trocas, roques, rupturas e o
  final resultante ("leva a um final de torres com peão a mais para você").
* **Estrutura e planos** — abertura (ou "saiu da teoria no lance 9 com …Kh8; a teoria seguia
  …Na5/…Nb8/…Bb7"), estrutura de peões reconhecida (IQP, peões pendentes, Carlsbad, Maroczy,
  Siciliana aberta, cadeia da Francesa, Índia do Rei, Stonewall, centro aberto, simétrica), o plano
  típico de cada lado e se ele **está sendo seguido** ("seguindo (12.b4, 14.b5)", "desviando",
  "ainda não iniciado"); peões passados, isolados, atrasados, dobrados e ilhas.
* **Foco** — em que ala cada lado está jogando, avalanche de peões, roques opostos, colunas abertas,
  casas fortes e rei exposto.
* **Padrões** e **Lances usados** — fianchetto, ataque de minoria, sacrifício de qualidade, idas e
  voltas, garfos/cravadas e quantos lances de cada peça, capturas, xeques e quando cada lado rocou.

Com "Eu jogo de" definido, o painel fala em "você" e "adversário"; se o acompanhamento começou no
meio da partida, as contagens dizem "desde o lance N". As regras e os limites estão no
ADR 0016.

### Armadilhas práticas (Planejador e bot Armadilheiro)

O Stockfish supõe sempre a resposta perfeita. Pessoas erram. `argus.chess.traps.practical_chances` faz uma busca expectimax de 2 meios-lances contra um **modelo humano**: Maia 1100/1500/1900, os seus lances ("Você") ou o livro de aberturas. Para cada lance candidato ela calcula:
- o valor contra a melhor defesa e a esperança contra o modelo;
- a chance de erro (resposta que perde ≥ 1,5 peão);
- o erro mais provável e a punição.

Um lance é marcado ★ armadilha quando a chance de erro é ≥ 25%, o ganho esperado é ≥ 0,8 e o lance perde no máximo 0,5 para o melhor do motor.

- **Planejador → "Armadilhas práticas"**: escolha quem responde e quem arma ("Para mim" ou "Do adversário (contra mim)"). O cálculo roda em segundo plano com um Stockfish próprio e mostra frases como "Se ele jogar Nxd5 (45%), você ganha com Nxd5 (+3,5)". Clicar desenha as setas do lance e do erro provável. Mudar de posição cancela o cálculo.
- **Personalidade Armadilheiro** (adversário do Laboratório e torneios): entre os lances que o nível de força já aceita, prefere os de maior valor prático. Nunca passa do teto de perda do nível.
- Custo medido: ~3,6 s por posição no Planejador (55 avaliações a 60 ms) e ~0,74 s por lance no Armadilheiro. Detalhes, limitações e medições em `docs/decisions/0012-practical-chances-traps.md`.
- Nada disso aparece no Monitor (partidas ao vivo).

### Atalhos, paleta de comandos e "Achar tabuleiro"

- **Paleta de comandos (Ctrl+K):** digite parte do nome de qualquer ação ou página (sem acento, fora de ordem não; "nova part" acha "Nova partida no Laboratório"); setas escolhem, Enter executa, Esc fecha.
- **Atalhos configuráveis:** Configurações → *Atalhos*. Padrões: Ctrl+R região · Ctrl+Shift+F achar tabuleiro · Ctrl+Return iniciar/parar · Ctrl+P pausar · Ctrl+I inverter · Ctrl+L Planejador · Ctrl+N partida no Laboratório · Ctrl+E PGN · Ctrl+Shift+V vigia. Conflitos (inclusive com PARAR F12/Ctrl+Shift+X/Ctrl+. e Ctrl+1..9) são destacados; a mudança vale na hora. "Global" (só Windows) dispara a ação com o ARGUS em segundo plano — sempre uma ação do próprio ARGUS.
- **Achar tabuleiro (Monitor ou Ctrl+Shift+F):** procura um tabuleiro 8x8 na tela inteira (todos os monitores, ~0,2 s em 1080p) e começa a observar, como se você tivesse selecionado a região. Tabuleiros sob a janela do ARGUS são ignorados.
- **Modo vigia (opt-in, Monitor):** com o Monitor ocioso, procura a cada 3 s; o mesmo tabuleiro duas vezes seguidas no mesmo lugar → começa a observar. Se você parar, ele espera esse tabuleiro sair da tela; PARAR desliga o vigia. Nenhuma imagem é gravada.
- **PGN automático:** partidas do Monitor são salvas em `<dados>/pgn/AAAA-MM-DD_HHMMSS.pgn` ao fim da partida ou ao parar (desligável em Configurações).
- Detalhes, algoritmo e medições: `docs/decisions/0011-binds-command-palette-board-finder.md`.

### Análise automática de partidas e plano de treino

Página **Análise** (logo após *Jogar & Treinar*): importe PGN (arquivo, texto colado ou partidas do histórico local), escolha o jogador (nome dos cabeçalhos ou cor) e o tempo por lance. O Stockfish roda em segundo plano (botão **Parar**) e cada lance recebe avaliação, perda, qualidade, fase e categoria de erro — *mate perdido*, *tática perdida*, *peça pendurada*, *erro de abertura*, *erro de final* ou *imprecisão posicional* (regras em `docs/decisions/0013-automatic-game-analysis.md`).

- Resultado: precisão média e tendência, erros graves, tabelas por fase, categoria e abertura e os piores momentos; por partida, gráfico de avaliação, lances coloridos por qualidade e tabuleiro com a seta do melhor lance.
- **Criar plano de treino**: recomendações com números (fase mais fraca, erro mais frequente, abertura a revisar) e exercícios dos seus erros de ≥ 1,5 peão em *Jogar & Treinar › Táticas & Finais* (dificuldade estimada pela rede Maia, se instalada; senão pela perda — estimativa, não medição).
- **Exportar relatório**: Markdown ou HTML autocontido.
- Em código: `argus.analysis.analyze_pgn_file(caminho, StockfishClient(), player_name="Fulano")` e `training_plan(relatorio, ProgressStore())`.
- Medido nesta máquina: 0,104 s por posição com 0,1 s/lance (5 partidas, 318 posições, 33 s); a mesma análise pelo cache levou 0,41 s.

### Táticas & Finais (Jogar & Treinar)

* **Exercícios de vários lances**: você joga, o adversário responde sozinho (~0,4 s) e o próximo lance
  só entra na solução se também for único. Dica (destaca a peça), filtro por tema (garfo, cravada,
  mate em N, sacrifício, final de torre…) e por origem (seus erros, Análise, fábrica).
* **Rating de táticas (Glicko-2)**: "Você (táticas)" sobe ou desce na 1ª tentativa de cada exercício
  e cada exercício tem rating próprio; os próximos ficam perto do seu nível (±150) e os errados voltam
  após 1, 3 e 7 dias.
* **Fábrica de exercícios**: bots do Laboratório (força 35–60) jogam entre si num Stockfish próprio e
  as táticas viram exercícios; também varre as suas partidas salvas. Cada candidato é conferido com
  uma análise de 1 s antes de entrar (a análise curta oscila e gerava exercícios sem lance único).
* **Dificuldade estimada** pela rede Maia 1500 quando instalada, senão por uma heurística calibrada
  contra ela — nenhuma das duas validada contra pessoas; o rating de cada exercício se ajusta com as
  tentativas.
* **Finais**: catálogo (dama × rei, torre × rei, peão × rei ganho e empatado, Lucena, Philidor,
  bispo + cavalo × rei) ou posições aleatórias por material, contra o Stockfish em força máxima.
  Decisão e medições: `docs/decisions/0015-tactics-endgames-puzzle-factory.md`.

### Repertório de aberturas (repetição espaçada)

A página **Repertório** (Ctrl+7) guarda as suas aberturas de Brancas e de Pretas como uma árvore de
posições: transposições contam como a mesma posição. Em cada posição sua há um lance preparado; na
vez do adversário ficam as respostas que você preparou.

* **Montar**: jogue no tabuleiro e clique em *Adicionar linha do tabuleiro*, use *Importar PGN…*
  (com variações), *Gerar a partir de abertura…* (livro + modelo humano para as respostas prováveis +
  Stockfish para os seus lances) ou **Adicionar ao repertório** no Planejador.
* **Treinar (R revisões + N novos)**: o ARGUS escolhe a linha vencida, sorteia as respostas do adversário entre
  as que você preparou (pesos de um modelo humano) e você joga o seu lance. Acerto de primeira vale
  5, depois de dica 3 e erro 1, no algoritmo SM-2.
* **Buracos**: respostas humanas comuns (≥ 10%) sem lance seu, ordenadas pela chance de cair nelas,
  com sugestão do motor.
* **Estatísticas**: cartões aprendidos, vencidos hoje, novos, retenção em 30 dias e "sanguessugas"
  (lances esquecidos 4 vezes ou mais). Decisão: `docs/decisions/0014-opening-repertoire-spaced-repetition.md`.
* **Montar com as suas partidas**: linhas só com o que o ARGUS observou — o seu lance mais jogado em
  cada posição e as respostas que adversários reais já deram. Adversário do treino: Maia, livro ou
  **adversários reais (só o observado)**.

### Aprendizado por observação: ele aprende vendo você e o adversário jogarem

* Ao fim de cada partida no **Monitor** ("Aprender com a partida", ligado por padrão), o ARGUS
  guarda os lances dos **dois lados**: os seus ("Você") e os do adversário (digite o nome dele no
  Monitor; vazio = "Adversários"). No **Laboratório**, os seus lances contra os bots. Na página
  **Aprendizado** dá para **importar PGNs** e escolher quem observar.
* Em segundo plano, um Stockfish próprio **estuda** cada lance (as opções que havia e a escolhida) e
  ajusta um **perfil**: força estimada (na escala dos bots), erros por fase, **gostos** (tipos de lance
  que a pessoa prefere ou evita: xeques, trocas, roque, sacrifícios…) e o **repertório** observado. O
  ajuste usa o MESMO modelo de escolha dos bots, então o perfil vira um bot; o estilo só aparece
  a partir de ~120 lances estudados e quando a validação cruzada mostra que ele prevê lances que o
  perfil não viu.
* **Espelho**: no Laboratório (e nos torneios), "Espelho: <jogador>" joga como aquela pessoa — repete
  as aberturas dela e escolhe entre as linhas do motor com a força e os gostos aprendidos. "Jogar
  contra o espelho" na página Aprendizado põe o espelho no lugar do agente e você joga o outro lado.
* **Bots usam só o que observaram**: o livro de aberturas dos bots vira o das partidas observadas e o
  Armadilheiro prevê os SEUS lances observados em vez da rede Maia. No Planejador, "<jogador> (só o
  observado)" responde nas armadilhas; no Repertório, o treino pode sortear as respostas dos seus
  adversários reais e **Montar com as suas partidas** cria linhas com o que você realmente joga.
* Medido com jogadores de parâmetros conhecidos ([docs/benchmarks/observation/](docs/benchmarks/observation/README.md)):
  força recuperada 40 → 40 (Atacante), 40 → 34 (Muralha), 20 → 18 (Equilibrado) e 65 → 64
  (Equilibrado com busca de 0,2 s); os gostos do Atacante saíram xeque +22, sacrifício +32, ataque
  ao rei +26 e garfo +24 cp (verdadeiros: 25, 45, 35, 30). Limites no ADR 0017.
* Fair play: o espelho do adversário é para treinar no Laboratório (como estudar as partidas dele);
  nada aprendido aparece no Monitor durante a partida.

### Mistura de lances: muito bons + aprendidos + razoáveis

No Laboratório, **Misturar lances** (agente e adversário Stockfish) faz o bot sortear a cada lance
a FONTE e depois o lance: **muito bom** (perde ≤ 0,25 para o melhor do motor), **aprendido** (visto
em partidas observadas — suas e dos adversários — ou que já venceu/empatou no próprio laboratório;
nunca um erro grave) ou **razoável** (perde 0,25–1,5: é assim que o bot experimenta lances novos; o
resultado entra na experiência e os que funcionam viram "aprendidos"). Os pesos são seus (padrão
50/30/20); uma fonte sem lance na posição cede o peso às outras. A narração mostra "[lance
aprendido]" etc. e o resumo da partida conta quantos lances de cada fonte.

Com a mistura ligada, a força vem dos pesos (o pior lance possível é um "razoável"): medido com 0,03 s
por lance, 50/30/20 fez 96,9% contra Força 75, 65,6% contra Força 85 e 6,2% contra Força 95; 20/20/60 fez
68,8% contra Força 60 e 15,6% contra Força 75 (16 partidas cada; [ADR 0018](docs/decisions/0018-move-mix.md)).
Mais "razoáveis" = bot mais fraco. A experiência
generaliza pela **estrutura de peões** (completa, centro c–f e centro d–e, com pesos menores que a
posição exata): numa série de 80 partidas os lances "aprendidos" subiram de 2,6% para 8,0% dos lances
(só com a posição exata ficavam em ~1%), sem perder força. O resumo de cada partida mostra a mistura
efetiva.

### Detalhes da observação

Se a partida não estiver na posição inicial, o app pede lado a jogar, roques e en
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
