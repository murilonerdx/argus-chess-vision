# Estado da implementação

Atualizado em 2026-10-14. Legenda: ✅ implementado e verificado aqui · 🟡 implementado, **não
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
