# Estado da implementação

Atualizado em 2026-10-17. Legenda: ✅ implementado e verificado aqui · 🟡 implementado, **não
validado** nesta infraestrutura (Linux, sem GPU, sem desktop Windows) · ⬜ não iniciado.
"Verificado" significa teste automatizado ou execução registrada — nunca suposição.

Infraestrutura de desenvolvimento: Linux x86-64, 4 vCPUs, Python 3.12, sem GPU. Display real
simulado com **Xvfb** para os E2E de captura de tela. Hugging Face bloqueado pela rede.

## Marcos

| Marco | Estado | Evidência |
|---|---|---|
| M0 scaffold/auditoria/CI | ✅ | `pyproject.toml` + `uv.lock`, `docs/research/open_source_audit.md`, `THIRD_PARTY_NOTICES.md`, workflows em `.github/workflows/` (não executados no GitHub nesta sessão) |
| M1 seleção/captura | ✅ Linux/Xvfb · 🟡 Windows/DXcam | `tests/e2e/gui_observe_region.py` (arrasto no overlay → MSS captura exatamente 424×424 a 15 FPS, p50 1,8 ms) |
| M2 reconhecimento | ✅ | paridade com goldens do fenshot; 8/8 capturas reais upstream; 100% por casa no benchmark sintético; 2 baselines comparados |
| M3 acompanhamento | ✅ | reconciliação legal (captura, roques, en passant, promoção/sub-promoção, 2 lances perdidos), replay documentado → PGN idêntico |
| M4 Stockfish | ✅ | MultiPV, perfis, cancelamento < 1 s, watchdog, reinício após `SIGKILL`, descarte de posição obsoleta |
| M5 laboratório/agente | ✅ | partidas completas via captura de tela real (MSS/Xvfb) e laço headless de 100 partidas — ver `docs/benchmarks.md` |
| M6 treinamento | ⬜ (decisão) | não justificado pela evidência — `docs/training.md` |
| Instalador completo com cache local (`install.cmd` / `scripts/install.ps1` / `scripts/install.sh`) | ✅ Linux (PowerShell 7.5.3 e bash) · 🟡 Windows (roda no CI `windows-latest` com PowerShell 5.1) | clone limpo: instalação completa em 36 s; 2ª execução 2 s sem downloads; `-Offline` com rede bloqueada reinstala em 5 s; 107 testes passando no ambiente instalado com Stockfish 17.1 |
| M7 distribuição | 🟡 | `packaging/argus.spec` validado gerando build **Linux** onedir (377 MB; `ARGUS --smoke-test` encontrou modelo com SHA256 ok, ativos e Stockfish); `.exe` Windows via `scripts/package.ps1`/`build-windows.yml` **não gerado aqui** |

## Funcionalidades

| Área | Arquivo(s) | Estado | Evidência / observação | Próxima ação |
|---|---|---|---|---|
| Overlay de seleção (arrasto, handles, setas, crosshair, coordenadas físicas, M=monitor, botões ✔ Confirmar e iniciar / ✖ Cancelar) | `ui/components/region_overlay.py` | ✅ Xvfb · 🟡 Windows | E2E Xvfb confirmando **pelo botão** (inicia a análise sozinho); testes: botão sem teclado, Enter, cancelar, interior da seleção com alfa ≥ 1 (no Windows alfa 0 deixa o clique atravessar) | validar no Windows 125–200% e monitores com origem negativa |
| Seleção por janela (tecla W) | idem | 🟡 | Win32 `DwmGetWindowAttribute`; sem teste | validar no Windows |
| DPI por monitor / coordenadas negativas | `execution/coordinate_transform.py`, `capture/monitors.py` | ✅ lógica · 🟡 Windows real | testes unitários com dpr 1,5 e origem negativa | E2E no Windows multi-monitor |
| Captura MSS | `capture/mss_provider.py` | ✅ | E2E Xvfb 15–20 FPS | — |
| Captura DXcam | `capture/dxcam_provider.py` | 🟡 | lógica de output/coordenadas testada com DXcam **simulado**; fallback automático para MSS | executar `scripts\test.ps1` + `gui_observe_region.py` no Windows |
| Portão de estabilidade + descarte de frames obsoletos | `capture/change_detector.py`, `capture/base.py` | ✅ | testes unitários (`frames_dropped`, latest-only) | — |
| Detector de grade (port fenshot) | `vision/board_locator.py` | ✅ | cantos idênticos ao golden | — |
| CNN ONNX (fenshot v2) + manifesto SHA256 | `vision/onnx_classifier.py`, `models/` | ✅ | paridade + hash; modelo adulterado é recusado | avaliar honi05 quando o HF estiver acessível |
| Template matching (baseline) | `vision/templates.py` | ✅ | benchmark | — |
| Detector de oclusão | `vision/recognizer.py` | ✅ | ADR 0006 + teste | medir em capturas reais com cursor/setas |
| Orientação com confiança + correção manual | `chess/fen.py`, Monitor | ✅ | testes; botão "Inverter orientação" | — |
| **Modo treinador**: "Eu jogo de" Brancas/Pretas, "SUA VEZ — jogue X" com seta/plano/avaliação, vez do adversário com a resposta mais forte | `chess/coach.py`, `ui/pages/monitor_page.py` | ✅ | `tests/unit/test_coach.py`; E2E Xvfb `gui_observe_region.py` (SUA VEZ → vez do adversário → SUA VEZ com lances feitos em outra janela) | validar no Windows |
| **Lances candidatos**: V/E/D do Stockfish, pontuação esperada, tipos de jogada, opções Melhor/Mais seguro/Agressivo/Posicional, MultiPV 1–8 ao vivo | `chess/candidates.py`, `chess/move_tags.py`, `ui/components/candidates_panel.py` | ✅ | `tests/unit/test_candidates.py`, `test_wdl_and_candidates_from_real_engine`, `test_monitor_lists_candidates_and_follows_choice` (ADR 0008) | tipos são heurísticas (sem cravadas/raios-X) |
| Setas coloridas por candidato (cor + pontuação esperada) | `ui/components/chess_board_widget.py`, Monitor/Planejador | ✅ | `test_monitor_lists_candidates_and_follows_choice`, `test_planner_reviews_our_move_and_builds_plan` | — |
| Livro de aberturas (Lichess CC0): nome da abertura, "jogada encontrada", jogadas conhecidas | `chess/openings.py`, `assets/openings/` | ✅ | `tests/unit/test_plan_openings.py` (3.865 linhas, transposição, Najdorf B90) | nomes em inglês (fonte) |
| **Planejador** (suas jogadas, recálculo a cada lance, completar linha, gráfico) | `ui/pages/planner_page.py` | ✅ | `test_planner_reviews_our_move_and_builds_plan` | — |
| **Plano acompanhado** + gráfico "o plano ainda vale?" (seguindo / contra-jogada / você saiu) | `chess/plan.py`, `ui/components/eval_chart.py`, Monitor | ✅ | `tests/unit/test_plan_openings.py`, `test_monitor_tracks_plan_and_flags_counterplay` (ADR 0009) | validar no Windows com tabuleiro real |
| Força 0–100, jogo natural, 7 personalidades (inclui Rival), nivelamento automático | `chess/strength.py`, `chess/personality.py`, Laboratório | ✅ | `tests/unit/test_fun_core.py`, `tests/e2e/test_lab_fun.py` (ADR 0010) | medir mais partidas por par |
| Maia 1100/1500/1900 via lc0 (agente, adversário, torneio, "humanos jogam aqui") | `chess/maia.py`, instaladores | ✅ Linux (lc0 compilado da tag) · 🟡 Windows (`-WithMaia` usa o zip oficial; não executado aqui) | `tests/integration/test_maia_tournament.py`, `test_maia_agent_and_clock` | validar `-WithMaia` no Windows |
| Relógio, vantagem, Chess960 sem roque | `sandbox/clock.py`, `sandbox/game.py` | ✅ | `tests/unit/test_clock_starts.py`, `test_agent_plays_from_special_starts` | 960 com roque não suportado |
| Jogar & Treinar: torneio, rating local, conquistas, treino dos seus erros | `ui/pages/play_page.py`, `storage/progress.py`, `sandbox/tournament.py` | ✅ | `tests/e2e/test_play_page.py` | — |
| Adivinhe o lance, Desafio do plano, narração, resumo, animação | `chess/minigames.py`, `chess/narration.py`, `chess/summary.py` | ✅ | `test_minigames_sounds.py`, `test_planner_guess_mode_challenge_and_humans`, `test_monitor_narrates_and_summarizes` | — |
| Sons | `ui/sounds.py` | 🟡 | WAVs gerados verificados; tocar só no Windows (`winsound`), não executado aqui | validar no Windows |
| Laboratório "Você escolhe" + estilo do agente + chance de sorteio por lance | controlador (`choose_move`), `ui/pages/sandbox_page.py` | ✅ | `test_gui_you_choose_mode_executes_selected_candidate`, `test_choice_outside_waiting_position_is_ignored` | — |
| Avaliação de cada lance (melhor/boa/imprecisão/erro/erro grave) + PGN anotado | `chess/coach.py`, controlador | ✅ | `test_coach_reviews_every_move_live` (Qxf7+?? classificado como erro grave com Stockfish real) | — |
| Metadados manuais (lado/roque/ep), nunca inventados | `ui/dialogs/metadata_dialog.py`, `chess/game_tracker.py` | ✅ | testes negativos | — |
| Reconciliação legal / rastreamento / ressincronização | `chess/legal_reconciler.py`, `chess/game_tracker.py` | ✅ | 20+ casos | — |
| Stockfish UCI assíncrono | `chess/stockfish_client.py` | ✅ (Stockfish 16, Linux) | testes reais | testar Stockfish 17.x no Windows |
| PGN com tags e avaliações | `chess/pgn.py` | ✅ | replay → PGN → reimportação idêntica | — |
| Máquina de 12 estados | `orchestrator/state_machine.py` | ✅ | testes | — |
| Início/pausa/retomada/parada imediata | `orchestrator/controller.py` | ✅ | STOP durante cálculo de 20 s em < 1,5 s; F12 na GUI | — |
| Executor do laboratório + travas + idempotência | `execution/*` | ✅ | testes negativos (alvo arbitrário, position_id velho, turno, confiança…) | — |
| Verificação visual pós-lance | controlador | ✅ | "Lance … confirmado na tela em ~120 ms" | — |
| Laboratório (tabuleiro, adversário, promoção, contador, replay, export PGN) | `sandbox/*`, `ui/pages/sandbox_page.py` | ✅ | E2E | — |
| Níveis de força do agente e do adversário (Iniciante/Convencional/Forte/Super inteligente + Skill Level nativo) | `chess/strength.py`, `sandbox/opponent.py`, controlador | ✅ | `tests/unit/test_strength_learning.py`; GUI e headless em `tests/e2e/test_sandbox_e2e.py`; round-robin em `docs/benchmarks/strength/ladder.md` (ADR 0007) | não há medida de Elo — rótulos não prometem rating |
| Aprendizado do laboratório (resultado por posição/lance, placar e perda média por nível) | `storage/learning.py`, `ui/pages/sandbox_page.py` | ✅ | testes de SQLite/transposição/viés; partida por visão registrada | efeito do aprendizado na pontuação ainda **não medido** |
| Reposicionar captura se a janela do laboratório mover | `sandbox_page.py` (`eventFilter`) | ✅ (Xvfb) | `gui_sandbox_screen_capture.py --move-window`: janela movida no 7º meio-lance, região seguiu, partida concluída sem rejeições | validar no Windows com WM real |
| Atalho global de emergência | `ui/hotkeys.py` | 🟡 | parser testado; `RegisterHotKey` não executado (Linux) | validar no Windows |
| Estúdio de visão (top-2, patches, correção, comparar, salvar opt-in) | `ui/pages/vision_page.py` | ✅ | teste GUI offscreen | — |
| Benchmarks (página + CLI, JSON/CSV) | `observability/benchmarks.py` | ✅ | `docs/benchmarks/` | rodar no Windows-alvo |
| Histórico SQLite, preferências JSON, logs com rotação | `storage/*`, `observability/logger.py` | ✅ | testes | — |
| Tema claro | `ui/styles/theme.py` | ✅ (seleção em Configurações) | inspeção visual apenas | — |
| **Leitura da partida**: tendência da avaliação, projeção da linha do motor (manobras, trocas, rupturas, final resultante), abertura/saída da teoria, 10 estruturas de peões com planos típicos e "segue o padrão?", foco por ala, avalanche/roques opostos, colunas, casas fortes, segurança do rei, padrões e lances usados por cor | `chess/game_reading.py`, `chess/openings.py` (`lookup_epd`) | ✅ | `tests/unit/test_reading_structures.py`, `tests/unit/test_reading_flow.py` (FENs reais positivos/negativos; read_game 7,2 ms a frio / 4,7 ms a quente em 48 meios-lances) (ADR 0016) | regras, não compreensão: "seguindo" = lances-chave na janela, não qualidade; segurança do rei e casas fortes ignoram tática |
| Painel "Leitura da partida" no Monitor e no Planejador (seções recolhíveis, você/adversário, ~4×/s com parciais) | `ui/components/reading_panel.py`, `ui/pages/monitor_page.py`, `ui/pages/planner_page.py` | ✅ (offscreen) | `tests/e2e/test_reading_gui.py` | validar no Windows com partida real |
| Armadilhas práticas (busca) | src/argus/chess/traps.py | Implementado | tests/unit/test_traps_core.py (14 testes: esperança, p_error, is_trap, ordenação, cache, cancelamento, orçamento, fallback, mates, TrapService, política); tests/integration/test_traps_stockfish.py (Elefante com modelo fixo e Maia 1500; Blackburne Shilling: 4.Nxe5 punido com Qg5) | Calibrar a temperatura do fallback (100 cp, suposição) com dados reais |
| Personalidade Armadilheiro | src/argus/chess/personality.py, traps.TrapPolicy, src/argus/sandbox/opponent.py, tournament.py, bots.py, strength.py (extra_bonus/move_bonus) | Implementado | Integração: lances legais e dentro do teto do nível, adversário do laboratório e torneio; scripts/traps_bench.py: 25/123 lances-armadilha (20,3%) contra 13/127 (10,2%) do controle, ~0,74 s por lance | Medir força com mais partidas; o agente do laboratório (controlador) não suporta a busca |
| Painel "Armadilhas práticas" no Planejador | src/argus/ui/components/traps_panel.py, src/argus/ui/pages/planner_page.py | Implementado | tests/e2e/test_traps_planner.py (motor falso + Planejador real com o modelo "Você": thread, cancelamento, setas, cache); ~3,6 s por posição com Maia 1500 (docs/benchmarks/traps/traps.json) | Integrador: README/IMPLEMENTATION_STATUS e documentar as chaves traps_* de Settings.extra |
| Atalhos configuráveis | src/argus/ui/bindings.py, src/argus/ui/hotkeys.py, src/argus/ui/pages/other_pages.py | Implementado | tests/unit/test_binds_core.py (validação, conflitos, rebind ao vivo, global fora do Windows); tests/e2e/test_binds_gui.py (rebind e conflito pela tela de Configurações) | Validar atalhos globais (RegisterHotKey) em desktop Windows real |
| Paleta de comandos | src/argus/ui/components/command_palette.py, src/argus/ui/main_window.py | Implementado | test_binds_core.py (pontuação/ordem da busca); test_binds_gui.py (Ctrl+K abre e executa; Esc fecha) | — |
| Localizador de tabuleiros na tela | src/argus/capture/board_finder.py, scripts/bench_board_finder.py | Implementado e medido | test_binds_board_finder.py (IoU ≥ 0,9, 0 falso positivo, distratores, cortado, JPEG/escala, capturas reais); 1080p: 139/139, mediana 192 ms (ADR 0011) | Medir tabuleiros 3D/texturizados e casas hachuradas (hoje não detectadas) |
| Achar tabuleiro (Monitor) | src/argus/ui/board_scan.py, src/argus/ui/pages/monitor_page.py, src/argus/ui/main_window.py | Implementado | test_binds_gui.py (Ctrl+Shift+F numa tela falsa usa _region_selected; janela do ARGUS descartada; "nenhum achado") | Testar com MSS em desktop real com vários monitores e DPI misto |
| Modo vigia | src/argus/ui/board_scan.py (WatchMode/WatchLogic), monitor_page.py | Implementado (opt-in) | test_binds_core.py (2 varreduras, ignorar após parada); test_binds_gui.py (seleção, retomada, PARAR desliga) | — |
| PGN automático | src/argus/ui/session_manager.py, monitor_page.py | Implementado | test_binds_core.py::test_autosave_pgn_on_stop_and_game_end | — |
| Análise de partidas (núcleo) | `src/argus/analysis/game_report.py`, `batch.py`, `tactics.py` | Implementado | `tests/unit/test_analysis_core.py` (fases, perda efetiva, SEE, categorias, cache, cancelamento, variantes); `tests/integration/test_analysis_stockfish.py` (Stockfish real: 4.Qf3 = mate perdido, 2…Ng4 = peça pendurada; Parar em 0,40 s) | Validar as categorias em mais partidas reais e com mais tempo por lance |
| Plano de treino e exercícios | `src/argus/analysis/training.py` | Implementado | `tests/unit/test_analysis_report.py` (recomendações, exercícios no ProgressStore, idempotência, rating); integração com Maia real | Calibrar o rating estimado com taxas reais de acerto dos exercícios |
| Relatório Markdown/HTML | `src/argus/analysis/export.py` | Implementado | `tests/unit/test_analysis_report.py` (tabelas, HTML balanceado e escapado, SVG por partida) | — |
| Página Análise | `src/argus/ui/pages/analysis_page.py`, `src/argus/ui/main_window.py`, `src/argus/ui/icons.py` | Implementado | `tests/e2e/test_analysis_page.py` (importar, analisar, navegar, plano, exportar, Parar, histórico); `tests/e2e/test_gui_smoke.py` | Cache de análises persistente entre sessões (opcional) |
| Leitura da partida — revisão adversarial (13 achados) | src/argus/chess/game_reading.py, src/argus/ui/components/reading_panel.py, docs/decisions/0016-game-reading.md | Corrigido | tests/unit/test_reading_structures.py (NEGATIVES QGA/Eslava/Catalã/Nimzo/Inglesa simétrica e peões pendentes; planos sem avanços feitos ou bloqueados); tests/unit/test_reading_flow.py (plano só após a estrutura, qualidade cedida/sacrifício/entrega com tom, trocas na perspectiva de quem lê, ruptura no 1º lance, alvo de peças de longo alcance, finais, raiz no meio e reancoragem); tests/e2e/test_reading_gui.py ("desde o lance N") — 74 passed | Nenhuma obrigatória; opcional: detectar a estrutura no "trecho contínuo" com tolerância a trocas momentâneas |
| Leitura da partida — desempenho (cache do replay) | src/argus/chess/game_reading.py | Feito e medido | A 80 meios-lances, mesma pilha: 5,6 → 0,9 ms; lance novo: 4,5 → 0,8 ms; frio ~6 ms (igual). test_read_game_speed_long_game_with_replay_cache; test_replay_cache_reuses_prefix_and_matches_a_cold_replay; varredura de 2.488 posições sem diferença entre cache e frio | — |
| Repertório: núcleo | src/argus/chess/repertoire.py | Pronto | tests/unit/test_repertoire_core.py (13 testes: transposição, PGN com variações, buracos com modelo falso, geração com fakes, livro real) | — ("Adicionar ao repertório" no Planejador ligado: tests/e2e/test_planner_repertoire.py) |
| Repetição espaçada SM-2 | src/argus/chess/srs.py, src/argus/storage/repertoire_store.py | Pronto | tests/unit/test_repertoire_srs.py e test_repertoire_store.py (datas injetadas; tabelas rep_* no argus.sqlite3) | Ajustar um FSRS com o histórico rep_reviews quando houver dados |
| Treinador com adversário humano | src/argus/chess/repertoire_trainer.py | Pronto | tests/unit/test_repertoire_trainer.py (caminho, sorteio restrito, notas 5/3/1, set_model, fora do repertório) | — (adversários observados ligados: tests/unit/test_observation_integration.py) |
| Geração/buracos com motores reais | repertoire.py + Stockfish 16 + Maia 1500 | Pronto (medido) | tests/unit/test_repertoire_engine.py (stockfish); medição em 4 CPUs compartilhadas: Italiana 6,4 s, Najdorf 4,8 s (ADR 0014) | — |
| Página Repertório | src/argus/ui/pages/repertoire_page.py, main_window.py, icons.py | Pronto | tests/e2e/test_repertoire_gui.py (treino por cliques, sugestão do motor, PGN, buracos, geração, Ctrl+7) | — |
| Aprendizado por observação: estudo das partidas (MultiPV 20) e ajuste MAP de força + gostos no modelo dos bots, prior por validação cruzada | `chess/observation.py`, `storage/observation_store.py`, `ui/study_service.py` | ✅ | `tests/unit/test_observation_core.py` (equivalência < 1e-9 com `weigh_candidates` em 4 posições × 5 forças; recuperação de estilo sintético; sem estilo inventado); `tests/integration/test_observation_stockfish.py`; medição com bots conhecidos em `docs/benchmarks/observation/` (40→40, 40→34, 20→18, 65→64 com busca de 0,2 s) | medir com partidas humanas reais; preferências de risco (V/E/D) não são modeladas |
| Monitor e Laboratório gravam os dois lados (você + adversário pelo nome), estudo automático em segundo plano | `ui/session_manager.py`, `ui/pages/monitor_page.py`, `ui/pages/sandbox_page.py` | ✅ (offscreen) | `tests/unit/test_observation_integration.py` | validar no Windows com partida real |
| Espelho (bot que joga como o jogador observado) no Laboratório e nos torneios; modo "bots só com o que observaram" | `chess/observation.py` (`MirrorPolicy`, `ObservedBook`, `ObservedModel`), `sandbox/bots.py`, `sandbox/tournament.py` | ✅ | `tests/unit/test_observation_core.py`, `tests/e2e/test_learning_gui.py`, `tests/integration/test_observation_stockfish.py` (torneio com espelho) | — |
| Página Aprendizado (perfis, gostos, repertório observado, importar PGN, jogar contra o espelho) | `ui/pages/learning_page.py`, `ui/main_window.py` | ✅ (offscreen) | `tests/e2e/test_learning_gui.py` (estudo real com Stockfish em segundo plano) | — |
| Mistura de lances (muito bons + aprendidos + razoáveis) com experiência própria do laboratório | `chess/move_mix.py`, `sandbox/bots.py`, `ui/pages/sandbox_page.py` | ✅ | `tests/unit/test_move_mix.py` (fontes, redistribuição, frequências 50/30/20 ± 3%, razoável que vence vira aprendido); `tests/e2e/test_move_mix_lab.py`; `scripts/move_mix_eval.py` (`docs/benchmarks/move_mix/`) | a força passa a vir dos pesos, não do controle de força |
| Táticas de vários lances (unicidade, solução, temas, conferência funda dos candidatos) | `chess/tactics.py` | ✅ | `tests/unit/test_tactics_core.py` (motor falso: unicidade, mate × grande vantagem, posição já decidida, conferência que descarta/corta); `tests/integration/test_tactics_stockfish.py` (garfo Cf6+…Cxd7, mate em 2 de Légal) | medir a taxa de acerto real para validar a dificuldade estimada |
| Fábrica de exercícios | `chess/puzzle_factory.py` | ✅ | testes com Stockfish (slow); antes × depois da conferência nas mesmas partidas: ADR 0015 | — |
| Rating de táticas (Glicko-2) e seleção adaptativa | `chess/puzzle_rating.py`, `storage/progress.py` (bloco "táticas") | ✅ | `tests/unit/test_tactics_rating.py` (exemplo de Glickman; revisões 1/3/7 dias) | gráfico do histórico |
| Finais (catálogo, gerador, avaliador) | `chess/endgames.py` | ✅ | `tests/unit/test_tactics_endgames.py` (900 posições aleatórias legais) | tabelas Syzygy para B+C×R |
| Aba Táticas & Finais | `ui/pages/tactics_tab.py`, `ui/pages/play_page.py` | ✅ (offscreen) | `tests/e2e/test_tactics_gui.py`, `tests/e2e/test_play_page.py` | — |
| Repertório — revisão adversarial (13 achados: lc0 órfão, Parar treino, SM-2 por dia, rodízio, buracos, desempenho, textos) | `ui/pages/repertoire_page.py`, `chess/repertoire*.py`, `chess/srs.py`, `storage/repertoire_store.py` | ✅ | testes de regressão em `tests/unit/test_repertoire_*.py` e `tests/e2e/test_repertoire_gui.py`; scripts de reprodução reexecutados no branch principal | — |
| Mistura de lances — experiência por estrutura de peões (completa, c–f, d–e) | `storage/learning.py`, `chess/move_mix.py` | ✅ | `tests/unit/test_move_mix.py`; 80 partidas: "aprendido" 2,6% → 8,0% dos lances (ADR 0018) | — |
| QML / visual "produto final", animações | — | ⬜ | Widgets + QSS (ADR 0001) | iterar design |
| Lichess Bot API | — | ⬜ | fora do MVP | — |
| Notebooks Colab | — | ⬜ | não justificado (`docs/training.md`) | — |

## Testes executados nesta infraestrutura

* `pytest`: 177 testes (unitários, integração, E2E offscreen, desempenho) — todos passando em 3 execuções seguidas.
* `ruff check`, `ruff format --check`, `mypy` — sem erros.
* `xvfb-run … tests/e2e/gui_sandbox_screen_capture.py` — partida completa observando a tela real via MSS.
* `xvfb-run … tests/e2e/gui_observe_region.py` — seleção por arrasto, captura, reconhecimento, análise, lance externo detectado, PARAR.
* `scripts/sandbox_loop.py --games 100` — 100/100 partidas concluídas, 0 lances ilegais, 0 incidentes (`docs/benchmarks.md`).

## Pendente por falta de desktop Windows (como reproduzir)

```powershell
scripts\bootstrap.ps1 -InstallStockfish
scripts\test.ps1 -Fixtures
uv run python tests\e2e\gui_observe_region.py       # mantenha a tela livre; usa DXcam
uv run python tests\e2e\gui_sandbox_screen_capture.py
scripts\benchmark.ps1 -Games 100
scripts\package.ps1; dist\ARGUS\ARGUS.exe --smoke-test
```

Verificar: escalas 100/125/150/200%, monitor secundário à esquerda/acima (origem negativa),
seleção que cruza monitores (deve ser recusada com mensagem), atalho global, DXcam vs MSS.

## Problemas conhecidos / limitações honestas

* **Falha intermitente — causa encontrada e corrigida:** logo após a calibração o mesmo frame era
  reconhecido de novo e o estado voltava a "observando" com o Stockfish ainda calculando
  (reproduzido 4/12; após a correção 0/12). Testes que dependiam da força do motor em 0,1 s foram
  trocados por casos inequívocos.
* **Falha intermitente ainda sem causa identificada (2026-10-14):** depois de adicionar o
  Planejador, a suíte completa falhou 2 vezes. A 1ª foi em `test_planner_reviews_our_move_and_builds_plan`;
  a causa provável (a linha principal do Stockfish pode vir com 1 lance só e o teste exigia 2) foi
  corrigida no teste. A 2ª, numa execução seguinte, **não foi identificada**: só a última linha do
  log foi guardada. Depois disso, 40 execuções completas seguidas passaram (15 delas com 3 suítes em
  paralelo). Se aparecer de novo, rodar `pytest -rf --tb=short` e registrar aqui.
* Lances muito rápidos (antes de o motor terminar a posição anterior) podem sair como
  "sem análise" — por projeto, nunca se inventa avaliação.

* A CNN classifica casa a casa; um oclusor que cubra a casa inteira de forma uniforme e
  idêntica ao fundo seria indistinguível — a reconciliação legal impede ações nesse caso.
* Temas/peças muito diferentes dos vistos no treino do fenshot (ex.: conjunto "horsey") são
  **rejeitados** por baixa confiança em vez de lidos errado; não há modelo próprio ainda.
* Tabuleiros 3D/perspectiva não são suportados (sem retificação por homografia).
* Promoção ambígua com probabilidades divididas fica "incerta" até estabilizar (por projeto).
* O laboratório com captura de tela exige o tabuleiro inteiramente visível (o agente se recusa a
  iniciar caso contrário); outra janela cobrindo o tabuleiro suspende as sugestões até ele voltar.
