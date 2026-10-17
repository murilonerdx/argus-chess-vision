# ADR 0015 — Táticas de vários lances, fábrica de exercícios, finais e rating de exercícios

**Status:** aceito · 2026-10-16

**Contexto.** A aba "Treino dos seus erros" (Jogar & Treinar) só tinha exercícios de UM lance, vindos
dos seus erros (Monitor/Laboratório) e da página Análise, sem dificuldade nem seleção. Pedido:
táticas de vários lances detectadas pelo motor, uma fábrica que gere exercícios sozinha, finais para
treinar contra o motor e um rating de táticas com seleção adaptativa.

**Decisão.**

| Peça | Onde | Reaproveita |
|---|---|---|
| Detecção e solução | `chess/tactics.py` (`find_tactic`, `harvest_game`, `tactic_themes`, `estimate_rating`) | `StockfishClient.analyse` (MultiPV 2), `strength.line_value`, `move_tags`, `analysis/tactics.py` (SEE, material) |
| Fábrica | `chess/puzzle_factory.py` (`PuzzleFactory`) | `sandbox/tournament.play_bot_game`, `_Policy`, `BotSpec`, `ProgressStore.add_puzzle`, `SessionStore` |
| Rating e seleção | `chess/puzzle_rating.py` (Glicko-2, revisões, `choose_puzzle`, `record_attempt`) | — |
| Persistência | `storage/progress.py`, bloco `# --- táticas ---` (só acréscimos, tabelas próprias) | tabelas `puzzles`, `ratings`, `rating_history` |
| Finais | `chess/endgames.py` (catálogo, gerador, `EndgameRun`) | `analysis/tactics.best_capture_see` |
| Interface | `ui/pages/tactics_tab.py`, aba "Táticas & Finais" de `play_page.py` | `SandboxGame`/`SandboxBoardModel`/`ChessBoardWidget` |

A fábrica ficou num módulo próprio para `tactics.py` não depender do laboratório (sandbox).

## 1. Tática = lance único, forçante, que deixa quem joga claramente melhor

Avaliações do ponto de vista de quem resolve, limitadas a ±10 peões antes de comparar (ADR 0013;
mate = ±`MATE_CP` ajustado). Uma posição é tática quando, numa análise MultiPV 2:

1. **lance único**: o melhor fica ≥ `gap_cp` (150) acima do 2º; com mate, é único se a alternativa
   não mantém mate (mate em 1 sempre conta: o exercício aceita qualquer mate imediato);
2. **vantagem**: depois do melhor lance quem joga está ≥ +2 (descarta lances "únicos" que só
   defendem, como a recaptura obrigatória);
3. **forçante ou material**: o lance tem etiqueta de captura, xeque, garfo, cravada, mate, sacrifício
   ou promoção, ou a linha do motor ganha ≥ 2 peões (`line_material_gain`);
4. **virada** (quando se sabe a avaliação antes do último lance do adversário, como ao varrer uma
   partida): a avaliação subiu ≥ `gap_cp` — a oportunidade nasceu do erro dele. Isso tira recapturas e
   posições que já estavam ganhas.

**Solução.** Lance do jogador → melhor resposta (a da linha principal; se faltar, uma análise curta)
→ próximo lance do jogador SÓ se também for único; senão a solução termina. Máximo
`max_solver_moves` (4) lances do jogador. Passos finais forçados (um só lance legal, sem ser mate) são
cortados. Mate em N maior que o limite vira solução truncada sem o tema "mate em N".

**Temas:** mate em N (a solução termina em mate), garfo, cravada, sacrifício (`move_tags`), peça
pendurada (1ª captura de peça com SEE = valor da peça), promoção, ataque descoberto (o lance abre a
linha de bispo/torre/dama contra rei ou peça), resultado ("ganho de material" ≥ 2 peões ao fim da
solução, senão "vantagem") e o tipo de final (regra de fase do ADR 0013: final de peões/torre/dama/
peças menores ou "final").

**`harvest_game`** analisa cada posição da partida uma vez (MultiPV 2); essa análise vira a 1ª da
detecção e a avaliação vira a "virada" da posição seguinte. Se a partida seguiu a solução de uma
tática achada, as posições do meio da combinação não viram exercícios repetidos.

## 2. Dificuldade estimada do exercício

* **Com Maia 1500** (lc0 + pesos): `p` = probabilidade da rede jogar um lance aceito no 1º passo;
  `rating = 1500 + 400·log10((1−p)/p)` limitado a 600–2600, **+150 por lance extra** do jogador.
* **Sem Maia**: heurística pelo tipo do 1º lance (mate em 1 900 < peça de graça 1000 < captura
  1250 < xeque 1400 < lance tranquilo 1650; +200 sacrifício, +100 lance "para trás") **+350**.
  O deslocamento foi medido: em 31 táticas de 18 partidas da fábrica, a heurística ficava em mediana
  361 abaixo da estimativa pela Maia (correlação de Pearson 0,69); com +350 o erro médio absoluto
  contra a Maia é 219. **Nenhuma das duas foi validada contra taxas reais de acerto de pessoas** —
  são o chute inicial que o rating Glicko-2 dos exercícios corrige com as tentativas.

## 3. Fábrica de exercícios

Thread daemon com Stockfish próprio (1 thread, 32 MB): partidas bot × bot entre personalidades sem
busca de armadilhas e sem o Rival, força sorteada em 35–60 (erram como gente), 0,05 s por lance,
adjudicação do torneio; cada partida é varrida (a partir da posição depois do 4º meio-lance) com 0,15 s por análise e
as táticas vão para `add_puzzle(..., source="fábrica")` (posição repetida é ignorada pelo banco).
Também varre as partidas salvas (`SessionStore` com PGN), cada uma uma vez (tabela
`tactics_harvested`). `stop` cancela a análise em andamento.

Medido nesta máquina (4 CPUs, outros processos rodando): 18 partidas → 31 exercícios em 287 s
(15,9 s e 1,7 exercício por partida; 4,5 posições/s); soluções: 20 de 1 lance, 6 de 2, 2 de 3 e 3 de
4 lances do jogador. Parar a fábrica no meio de uma partida: 4–22 ms até a thread terminar (3 medições).

## 4. Rating de táticas: Glicko-2

Escolhido em vez de Elo com K por incerteza porque o RD de Glicko **é** esse K, com regra publicada:
cai com as tentativas, cresce com os dias sem treinar, e os exercícios também têm RD (um exercício
novo, com estimativa ruim, se ajusta rápido; você quase não se move contra ele). Implementação:
algoritmo completo de Glickman (2013), volatilidade pelo método de Illinois, conferido com o exemplo
do artigo (1464,06 / 151,52 / 0,05999 — teste unitário). Simplificações:

* cada tentativa é um período com uma "partida": você × exercício (1 = resolveu, 0,5 = com dica,
  0 = errou ou viu a solução) e o exercício × você (placar oposto);
* **só a 1ª tentativa de cada exercício mexe nos ratings** (repetir um exercício conhecido não rende
  pontos); volatilidade dos exercícios fixa (0,06); RD com piso (45 você, 60 exercícios) e teto 350;
  dias parados inflam o RD como períodos vazios;
* "Você (táticas)" fica em `tactics_players` (rating, RD, vol, última atualização) e é espelhado na
  tabela de ratings e no histórico.

**Seleção adaptativa** (`choose_puzzle`, tempo injetável): primeiro as revisões vencidas (a mais
antiga); depois, entre os não resolvidos fora da fila, o de rating mais próximo do seu dentro de
±150 (se nenhum, o mais próximo de todos). Errou (ou usou dica) → volta em 1 dia; acertou a revisão →
3 dias; de novo → 7 dias; acertou a de 7 → sai da fila. Tudo resolvido no filtro → repetição livre
(sem rating).

## 5. Finais

Catálogo: dama × rei, torre × rei, peão × rei ganho e empatado, Lucena, Philidor, bispo + cavalo × rei
(opcional). Objetivos: **vença** = mate, ou promover com avaliação ≥ +5; falha se a avaliação cair
abaixo de +1 ou houver empate de regra. **Empate** = segurar N lances (15/20) sem cair abaixo de −3;
um empate de regra antes disso também é sucesso. O usuário joga contra o Stockfish em força máxima
(sem Skill Level, 0,4 s por lance, motor próprio numa thread); a análise que escolhe o lance do motor
também dá a avaliação usada no veredito. Progresso: lances segurados / N; no "vença", distância de
mate em relação à maior vista, ou avanço do peão mais adiantado.

Gerador: posições legais aleatórias por assinatura (`KRPvKR`, lado forte primeiro): peões fora da
1ª/8ª fileira, `is_valid` (reis não colados, sem xeque para quem não joga), sem mate/afogamento,
"calmas" (quem joga não está em xeque e não tem captura que ganhe material). O motor classifica:
≥ +4 = vitória, |v| ≤ 0,8 = empate, o resto é descartado. Teste com Stockfish: todas as posições do
catálogo, exceto B + C, têm a classificação do objetivo; em B + C × rei o Stockfish sem tabelas dá
só ≈ +2,9 em 0,3 s (não vê o mate), por isso ela é "opcional".

## Fair play

Tudo acontece dentro do app: bots contra bots na fábrica e você contra o motor nos finais. Nada lê ou
joga em janelas de terceiros e nada dá dicas de partidas ao vivo.

## Consequências e limites

* A busca usa 0,15–0,2 s por posição: táticas profundas podem escapar. Os candidatos achados são
  conferidos com 1 s (``verify_time_s``) antes de virar exercício — ver "Revisão" abaixo.
* "Ataque descoberto" e "sacrifício" são heurísticas de etiqueta, não prova; temas como espeto,
  desvio ou xeque duplo não existem.
* Exercícios de vários lances só aceitam a linha do motor (e qualquer mate imediato); uma alternativa
  equivalente no meio da solução conta como erro.
* As avaliações de final sem tabelas (sobretudo T+P × T e B+C × R) são do Stockfish em pouco tempo.

## Revisão adversarial (2026-10-17)

Achado confirmado: com só a análise curta, parte dos exercícios da fábrica não tinha lance único numa
análise longa — "mate contra +12" contava como único (o ramo de mate ignorava o gap limitado) e a
"virada" passava em posições que já estavam decididas antes do lance do adversário. Correções:

1. no ramo de mate, a alternativa precisa ficar `gap_cp` atrás pelo valor limitado (mate = +10);
2. posição ≥ +5 antes do lance do adversário (`DECIDED_CP`) não vira exercício;
3. cada candidato é conferido com análise de 1 s: o 1º lance precisa continuar o melhor e único, e a
   solução é cortada no primeiro passo que deixa de ser único.

Medição nas MESMAS partidas salvas pelo revisor (3 sementes da fábrica), cada passo dos exercícios
reconferido de forma independente com 2 s MultiPV 2:

| Versão | Exercícios | Falham na conferência de 2 s | Tempo da colheita |
|---|---|---|---|
| só 1 e 2 (sem conferência funda) | 16 | 4 (25%) | 192 s |
| 1 + 2 + 3 (atual, padrão da fábrica) | 13 | **0** | 229 s (+19%) |
