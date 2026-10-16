# ADR 0014 — Repertório de aberturas com repetição espaçada e adversário humano

**Status:** aceito · 2026-10-15 · revisado em 2026-10-16 (ver "Revisão" no fim)

**Contexto.** Pedido: um repertório de aberturas (Brancas e Pretas) que o usuário prepara, importa
ou gera, e treina com repetição espaçada contra um adversário que responde "como gente" — não como
o Stockfish. Já existiam o livro de aberturas nomeadas (`openings.py`), os modelos humanos com base
comum (`human_model.py`: Maia, livro, pessoal, mistura) e o tabuleiro interativo do Laboratório
(`SandboxGame` + `SandboxBoardModel` + `ChessBoardWidget`).

**Decisão.** Quatro módulos sem Qt e uma página:

| Módulo | Papel |
|---|---|
| `argus.chess.repertoire` | `Repertoire(nome, cor)`: grafo de posições, PGN, geração, buracos |
| `argus.chess.srs` | cartão SM-2 (`Card`, `sm2`, `Card.grade`, `due`) com tempo injetável |
| `argus.chess.repertoire_trainer` | `RepertoireTrainer`: fila, caminho, sorteio do adversário, notas |
| `argus.storage.repertoire_store` | SQLite no mesmo `argus.sqlite3`, tabelas próprias `rep_*` |
| `argus.ui.pages.repertoire_page` | página "Repertório" (tabuleiro, árvore, treino, ferramentas) |

## Modelo de dados

* **Nó = posição (EPD)**, como no livro de aberturas: transposições caem no mesmo nó e no mesmo
  cartão. O nó guarda a FEN da primeira vez que entrou (só para numerar os lances na exibição).
* **Na sua vez, um lance preparado** (`prepared_move`); na vez do adversário, **as respostas dele
  que você preparou** (arestas). Um repertório tem um lance por posição; uma linha nova com outro
  lance numa posição já preparada para ali e devolve o **conflito** (`replace=True` troca e
  descarta o que só se alcançava pelo lance antigo).
* **Raízes**: posições de partida das linhas (normalmente a inicial, sempre a primeira; `add_line`
  aceita qualquer FEN). Depois de remover/substituir, uma coleta descarta posições inalcançáveis —
  continuações compartilhadas por transposição sobrevivem.
* `lines()` percorre da raiz às folhas para exibir (uma transposição encerra a linha com "(transpõe)",
  a continuação aparece na primeira linha que chegou à posição). `merge()` junta outro repertório da
  mesma cor sem sobrescrever lances (usado pela geração em segundo plano).

**PGN.** `import_pgn` lê todas as partidas do texto (cabeçalho `FEN` vira raiz) e percorre as
variações recursivamente. Variações do adversário viram arestas; variações SUAS são alternativas —
como há um lance por posição, a primeira (linha principal) vence e as outras voltam como conflitos.
Erros de PGN (lance ilegal etc.) são informados, nunca levantam exceção. `export_pgn` faz o caminho
inverso (o teste de ida e volta confere nós, lances e respostas).

## Geração a partir de abertura

`generate_from_opening(nome ou ECO, engine, human_model, depth_my_moves=6, min_prob=0.12)`:

1. acha a linha no livro (`find_opening`: ECO, nome exato, rótulo "Nome (ECO)" ou trecho do nome; a
   mais curta entre as candidatas) e a acrescenta como está;
2. expande por **melhor primeiro**, ordenado pela probabilidade acumulada do caminho (heap): na vez
   do adversário, as respostas do modelo com probabilidade ≥ `min_prob` (a mais provável sempre;
   as outras só se o alcance do caminho continuar ≥ `min_reach` = 2%); na sua vez, o lance do motor
   (`suggest_move`, 0,15 s). Um lance já preparado (ex.: por transposição) é mantido;
3. `suggest_move` pede 3 linhas ao motor e, se o melhor lance não for teoria e houver um lance do
   livro a até 25 centipeões dele, prefere o mais popular desses (repertório mais "humano");
4. cada caminho ganha até `depth_my_moves` lances seus; `max_positions` (120) limita as posições do
   adversário expandidas; um `threading.Event` cancela. Se o modelo não conhecer a posição, supõe a
   melhor resposta do motor (contada em `fallback_replies`).

## Buracos

`holes(human_model, min_prob=0.1, max_depth=24)`: respostas humanas comuns (≥ `min_prob`) depois das
quais você não tem lance preparado. Percorre o grafo em ordem topológica propagando o **alcance**
(probabilidade de a partida passar pela posição com você seguindo o repertório): o seu lance passa
100%, a resposta do adversário passa a probabilidade do modelo, e caminhos diferentes até a mesma
posição **somam**. Um buraco alcançado por vários caminhos aparece uma vez, com o caminho mais
provável para exibição. Ordem: alcance (maior primeiro). Se o modelo não conhecer uma posição, as
respostas já preparadas dividem a probabilidade por igual (então "resposta preparada sem lance seu"
também aparece). `include_line_ends=False` ignora o fim das linhas; com `engine`, os primeiros
buracos ganham uma sugestão de lance (`suggest_move`).

## Repetição espaçada: SM-2

Um cartão por **(posição, seu lance)**. Escolhemos o **SM-2** (Woźniak) em vez de um FSRS
simplificado porque:

* o FSRS só mostra vantagem com pesos ajustados ao histórico de revisões do próprio usuário; no
  início não há histórico, e os pesos padrão vêm de cartões de memorização de outro domínio — não
  teríamos como verificar que funcionam para lances de xadrez. Um "FSRS simplificado" sem ajuste
  seria uma heurística nova sem validação;
* a escala 0–5 do SM-2 recebe direto a regra pedida (5 de primeira, 3 após dica, 1 erro), e o
  agendamento é determinístico e explicável (intervalo e facilidade aparecem como números);
* a tabela `rep_reviews` guarda nota, instante, repetições anteriores, intervalo e facilidade de
  cada revisão — o necessário para ajustar um FSRS no futuro sem perder nada.

Regras (`argus.chess.srs`), na variante usual do SM-2:

* nota ≥ 3: repetições + 1; intervalo 1 dia, 6 dias e depois `⌈intervalo × facilidade⌉` (com a
  facilidade de ANTES da revisão);
* nota < 3: repetições voltam a 0 e o intervalo a 1 dia;
* facilidade `EF ← EF + 0,1 − (5 − q)(0,08 + (5 − q)·0,02)`, mínimo 1,3, atualizada em TODA nota. A
  descrição original manda não mudar a facilidade quando q < 3; aplicar sempre (como nas descrições
  usuais) faz um lance esquecido repetidas vezes ter intervalos menores depois de reaprendido;
* **lapso** = nota < 3 num cartão **aprendido** (repetições ≥ 1), como no Anki: o primeiro contato
  com um lance novo não conta, e errar de novo antes de reaprender também não; **sanguessuga** = 4
  lapsos ou mais (marcada na árvore e nas estatísticas);
* "vencido" é por **dia do calendário local** (como no Anki): um cartão que vence hoje às 18 h já
  aparece de manhã. O vencimento soma **dias do calendário** (mesma hora, N dias depois), não
  N × 24 h — num dia de 23 h ou 25 h (horário de verão) o cartão continua vencendo no dia certo. O
  tempo entra sempre como parâmetro (`now`), então os testes usam datas fixas.

Estatísticas (`RepertoireStore.stats`): cartões, novos, **aprendidos** (repetições ≥ 1), maduros
(intervalo ≥ 21 dias), **vencidos hoje** (revisões, sem os novos), sanguessugas e **retenção** =
acertos (nota ≥ 3) / revisões de cartões já aprendidos nos últimos 30 dias.

## Treinador

* **Alvo**: o cartão vencido mais atrasado (revisões antes de novos; novos do mais raso para o mais
  fundo, no máximo `repertoire.new_per_day` = 20 por dia, o padrão do Anki). Sem vencidos: repete
  hoje o que ficou abaixo de 4 (passo 7 do SM-2, sem mexer no agendamento) e, por fim, adianta o
  mais próximo de vencer, em rodízio (só erros são registrados).
* **Caminho**: da raiz até o alvo pelo menor número de lances; o seu lance é o preparado, a
  resposta do ADVERSÁRIO é sorteada pelo `HumanModel` **restrito às arestas do repertório** que
  levam ao alvo (pesos do modelo; **uniforme** se ele não souber a posição), então transposições
  variam a linha. Depois do alvo, continua sorteando entre as respostas preparadas por até 6 lances
  seus.
* **Notas**: de primeira = 5; após dica (ou lance novo mostrado antes) = 3; erro = 1 (registrado uma
  vez; você joga o lance certo para continuar). Acertos só entram no SM-2 em cartões vencidos/novos;
  erros entram sempre (menos no reforço do dia). **No máximo uma nota SM-2 por cartão por dia**; o
  que vem depois é gravado como treino sem agendamento (`rep_practice`).
* **Fora do repertório**: se o sorteio cai numa resposta preparada sem lance seu, a sessão termina
  em "você ainda não preparou isto" e a página pede a sugestão do motor (com botão para adicionar).
* **Adversário trocável**: `RepertoireTrainer(model=None)` usa `human_model.default_model()` (Maia do
  rating + livro); `trainer.set_model(m)` / `RepertoirePage.set_human_model(m)` trocam em tempo de
  execução (vale na próxima linha sorteada) — o ponto de ligação para um modelo aprendido observando
  adversários. Quem passa o modelo continua dono dele (o treinador só fecha o padrão que criou).

## Persistência

Tabelas `rep_repertoires` (nome, cor; único por nome+cor), `rep_roots`, `rep_nodes` (EPD, FEN, lance
preparado, respostas em JSON), `rep_cards` (SM-2), `rep_reviews` (histórico) e `rep_practice`
(treinos que não mexem no agendamento: reforço, adiantado, já revisado hoje), no mesmo
`argus.sqlite3` do resto do app. `save()` sincroniza os cartões com o grafo: posição nova → cartão
novo; lance preparado trocado → o cartão recomeça; posição removida → cartão apagado. O relógio do
store é injetável.

## Interface

Página **Repertório** (ícone de livro aberto) na barra lateral **depois de "Análise"** — e portanto
depois de "Jogar & Treinar": o teste da página Análise exige Análise logo após Jogar & Treinar.
Fica com Ctrl+7 (Ctrl+1..9 continuam = as 9 primeiras páginas; os `QShortcut` passaram a ser criados
só para essas 9, como em `fixed_shortcuts`). Como no Laboratório, só o painel lateral rola; o
tabuleiro fica sempre visível.

* Seletor de repertórios (Brancas e Pretas criados na primeira abertura; "Novo…" cria outros).
* Tabuleiro: seta verde = seu lance preparado, azuis = respostas preparadas; lances feitos nos dois
  lados viram linha com "Adicionar linha do tabuleiro"; Início/Voltar/Avançar/Inverter.
* Árvore das linhas em SAN (seus lances em verde, com "hoje", "em N d", "novo" ou "sanguessuga").
* **Treinar (R revisões + N novos)**, Dica, Parar; escolha do adversário (Maia + livro por rating,
  livro, ou só o observado: "Adversários reais" = quem jogou contra você).
* **Importar PGN…**, Exportar PGN…, **Gerar a partir de abertura…** (busca no livro com
  autocompletar), **Buracos** (lista clicável com a sugestão do motor) e **Remover**.
* Estatísticas: aprendidos, vencidos hoje, novos, retenção, sanguessugas.
* `RepertoirePage.add_line(start_fen, moves_uci, color)` é a entrada pública para o Planejador.

Motor e lc0 (Maia) rodam em threads daemon (sorteio da linha, geração, buracos, sugestão, importação
de PGN); o resultado volta por sinal Qt e é
descartado se o repertório foi trocado no meio. O lance do adversário é agendado com `QTimer`, sem
`sleep` na interface. A geração trabalha numa cópia e é **juntada** (`merge`) ao repertório atual,
então o que foi editado durante a geração não se perde. Motores são fechados depois de cada tarefa.

## Medição

Script de medição (não faz parte da suíte) com os padrões da página — Stockfish 16, 0,15 s por
lance, `default_model(1500)` = Maia 1500 + livro 30%, `depth_my_moves=6`, `min_prob=0.12` — numa
máquina de 4 CPUs compartilhada com outros processos (carga média ≈ 2,5–3,5 durante a medição):

| Abertura | Tempo | Posições expandidas | Lances seus | Respostas | Cartões | Buracos (≥ 10%) |
|---|---|---|---|---|---|---|
| Italian Game (C50), Brancas | 6,4 s | 27 | 33 | 33 | 36 | 50 (limite) em 1,2 s |
| Sicilian Defense: Najdorf Variation (B90), Pretas | 4,8 s | 25 | 29 | 30 | 34 | 50 (limite) em 1,0 s |

Nenhuma posição precisou do substituto "melhor resposta do motor" e o limite de 120 posições não foi
atingido (quem limitou foi `min_reach` + profundidade). Os buracos mais importantes depois da geração
são fins de linha (a profundidade acabou), o que é esperado; a lista marca "fim da linha".

## Fair play

Material de estudo do próprio ARGUS: o treino acontece no tabuleiro da página, contra respostas
sorteadas pelo app. Nada é clicado, digitado ou mostrado em janelas de terceiros e nenhuma dica é dada
sobre partidas ao vivo (ver `docs/security_and_fair_play.md`).

## Alternativas consideradas

* **Árvore por sequência de lances** (sem EPD): transposições virariam cartões duplicados e buracos
  contados duas vezes. Rejeitada.
* **Vários lances seus por posição**: complica a nota ("qual dos dois?") e o sorteio; o PGN informa
  as alternativas como conflito e `replace` troca o lance.
* **Adversário livre (fora do repertório)**: o pedido restringe o sorteio às arestas preparadas; o
  "fora do repertório" surge quando uma resposta preparada não tem continuação sua, e os Buracos
  cobrem as respostas comuns que você ainda nem listou.

## Limitações

* O SM-2 não usa o atraso real da revisão (revisar 10 dias depois do vencimento conta igual).
* A linha do treino é sorteada no início da sessão; trocar o modelo vale a partir da próxima.
* Lances novos que aparecem na continuação depois do alvo também são apresentados (mostrados
  antes, nota 3), então num dia o total de novos pode passar um pouco do limite diário.
* A importância dos buracos depende do modelo: com o livro (sem Maia), posições fora da teoria
  usam a divisão uniforme entre as respostas preparadas.
* A preferência por lances de livro usa a contagem de linhas nomeadas, não estatísticas de partidas.

## Revisão (2026-10-16)

Uma revisão adversarial achou 13 problemas confirmados (scripts de reprodução fora da suíte); todos
foram corrigidos, cada um com teste de regressão determinístico (modelos com "portão" em vez de
`sleep`, relógio e fuso injetados).

| Achado | O que estava errado | Correção |
|---|---|---|
| M1 | Trocar adversário/repertório com o sorteio da linha rodando fechava a Maia em uso (a interface esperava o lc0) e a consulta seguinte reabria um lc0 órfão | A página só fecha um modelo trocado no fim da tarefa de fundo (`_on_done`); `MaiaModel.close` é definitivo (a consulta inteira roda sob o lock, então nada reabre o lc0 depois) |
| M2 | "Parar treino" não cancelava o sorteio da próxima linha | Cada pedido de linha leva um número; parar o invalida e o resultado velho é descartado. "Parar" fica disponível durante o sorteio |
| M3 | Várias notas SM-2 no mesmo dia por cartão: um dia ruim virava 4 lapsos (sanguessuga) | No máximo uma nota SM-2 por cartão por dia (o resto vai para `rep_practice`); lapso só em cartão aprendido |
| M4 | Sem vencidos, "Próxima linha" adiantava sempre o mesmo alvo; o reforço do dia sumia ao trocar de repertório | Rodízio no adiantado; o reforço do dia é derivado do banco (`relearn_keys`: última nota de hoje < 4, contando `rep_reviews` e `rep_practice`) |
| M5 | "Montar com as suas partidas": o limite de 40 linhas em profundidade-primeiro deixava de fora respostas frequentes | `observed_lines` expande por frequência (melhor primeiro pelo alcance do caminho) |
| M6 | "Substituir pelo lance novo?" apagava a continuação e o progresso SM-2 sem dizer quanto | A pergunta simula numa cópia e diz quantas posições e cartões (com progresso) somem; conflito no 1º lance diz "Linha não adicionada" |
| L7 | Cancelar "Buracos" dizia "Nenhum buraco" | `hole_report` devolve `stopped`; a página diz "cancelada — resultado parcial" |
| L8 | "Adversários reais" contava qualquer jogador observado (um PGN de mestre virava adversário) | `obs_games.opponent` (migração preenche pelos cabeçalhos do PGN); só conta quem jogou contra "Você". A mensagem não sugere mais PGN |
| L9 | Vencimento em `now + N × 86 400 s` caía no mesmo dia num dia de 25 h | Vencimento por dias do calendário local (`srs.add_days`) |
| L10 | Buracos: uma raiz também alcançada desde outra recebia 100% + o que vinha pelos pais | Só raízes sem pai "para a frente" (na ordem topológica) começam com 100% |
| L11 | Cada acerto no treino recalculava a profundidade de todas as posições (tabuleiro por posição) na thread da interface | Cache (posição, lance) → posição (função pura, nunca invalidada); `due_counts` conta sem ordenar; árvore sem `board.epd()` por item; importação de PGN em segundo plano |
| L12 | Combo de adversários observados montado só na criação da página | `refresh()` (ao abrir a página) remonta, mantendo a escolha |
| L13 | "Treinar (5 vencidos)" contava novos como vencidos, "(1 vencidos)"; depois de "Linha concluída" a sessão seguia ativa e a árvore/Voltar/Remover/Buracos não respondiam | "Treinar (R revisões + N novos)" com singular/plural; ao concluir a linha a página volta ao modo edição |

**Medição (L11)**, repertório de ~4000 posições (1547 cartões) importado por PGN, mesma máquina
compartilhada da medição acima:

| Operação | Antes | Depois |
|---|---|---|
| Contagem a cada acerto (`_refresh_stats`) | 0,50 s | 0,01 s |
| `refresh()` (abrir a página / fim de linha) | 1,26 s | 0,24 s |
| Importar o PGN (total; antes inteiro na thread da interface) | 2,72 s | 0,67 s (análise em segundo plano) |

**Decisões da revisão.**

* **Lapso sem exigir "vencido".** A sugestão era contar lapso só em cartão vencido e aprendido; ficou
  só "aprendido". Errar um lance aprendido antes do vencimento (treino adiantado, ou no caminho até
  outro alvo) também é esquecer, e com uma nota por dia um dia ruim conta no máximo um lapso por
  cartão — que era o problema.
* **Rodízio do adiantado só em memória.** O treino adiantado não muda o agendamento; trocar de
  repertório recomeça o rodízio pelo mais próximo de vencer, o que é inofensivo. O reforço do dia,
  que é passo do SM-2, é que precisava sobreviver — e vem do banco.
* **Os combos não são travados durante tarefas de fundo**: adiar o fechamento do modelo resolve a
  causa (fechar um modelo em uso) sem tirar a liberdade de trocar de repertório no meio de uma
  geração longa (o resultado é descartado, como antes).
* **`ObservationStore.moves_except` fica** (API genérica), mas a página usa `moves_against`.
