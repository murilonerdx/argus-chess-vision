# Segurança, privacidade e fair play

## O que o ARGUS **não** faz (por projeto)

* **Não joga por você em partidas humanas online** e não automatiza a GUI de nenhum site ou
  aplicativo de terceiros. O único lugar com execução automática é o **Laboratório local**, um
  tabuleiro que pertence ao próprio ARGUS.
* Não oferece evasão de detecção, bypass de anti-cheat, cliques "humanizados" ou qualquer recurso
  para esconder automação.
* Não move o cursor do sistema: a execução no laboratório usa eventos sintéticos entregues apenas
  ao widget do app.
* Para bots no Lichess, o caminho correto é a **Bot API** com conta de bot — nunca cliques na GUI.
  Isso não está implementado neste MVP.

**Níveis de força e aprendizado** (Iniciante, Convencional, Forte, Super inteligente) existem só
no Laboratório, para o agente e o adversário do próprio app (ADR 0007). Eles escolhem entre as
linhas do Stockfish com uma regra de sorteio publicada no código; não há atraso artificial,
imitação de tempo de reflexão, nem ajuste contra métricas usadas por sistemas de detecção
(concordância com motor, padrões de tempo, dados comportamentais). Pedidos nesse sentido —
inclusive clicar sozinho na tela de outro jogo ou site — foram recusados por projeto.

As personalidades, o "jogo natural", o Maia, o relógio e o nivelamento (ADR 0010) também são só do
laboratório e do treino. Com relógio, os bots usam tempo de BUSCA real do motor (mais tempo = busca
mais funda); não existe espera artificial nem imitação de ritmo humano.

Para um bot no **seu próprio jogo**, o caminho é integrar pelo protocolo dele (API, socket, UCI),
com o bot identificado como bot — não por cliques na tela.

O modo **Monitor** apenas observa e analisa. Use-o em: análise de imagens/PGN, partidas já
finalizadas, seus próprios tabuleiros de treino e jogos locais contra motores. Usá-lo para obter
ajuda durante partidas valendo contra humanos viola as regras das plataformas e o espírito do jogo.

## Travas técnicas (testadas)

| Trava | Onde | Teste |
|---|---|---|
| Autoplay exige `LocalSandboxExecutor` | `SessionController.start` | `test_autoplay_requires_sandbox_executor` |
| Alvo precisa ser subclasse de `AuthorizedSandboxTarget` dos módulos do ARGUS | `is_authorized_target` | `test_arbitrary_targets_are_never_authorized` |
| `position_id` velho, turno errado, baixa confiança, metadados não verificados, lance ilegal, desarmado | `SafetyGuard.check` | `test_guard_blocks`, `test_disarmed_and_unverified_metadata_block` |
| Idempotência por `move_id` | `LocalSandboxExecutor` | `test_executes_once_and_is_idempotent` |
| STOP durante cálculo/inferência | `SessionController.stop` | `test_analysis_follows_position_and_stop_is_immediate`, `test_gui_autoplay_then_emergency_stop` |
| Lado da vez nunca inferido de pixels | `GameTracker`/controlador | `test_tracker_never_starts_from_non_start_image`, `test_midgame_start_requests_metadata_and_never_assumes` |

## Privacidade

* Nenhuma telemetria. Nenhum dado sai da máquina.
* Screenshots não vão para logs. Gravação de frames é **opt-in** (Configurações) e pode ser apagada
  na hora ("Apagar gravações agora").
* "Salvar exemplo" no Estúdio de visão é manual e local (`<dados>/dataset`).
* Atalho global de emergência: opt-in, registra **apenas** a combinação configurada via
  `RegisterHotKey` (não é um hook de teclado).

## Cadeia de suprimentos

* Modelo ONNX verificado por SHA256 do `models/manifest.json` a cada inicialização (hash divergente
  → modelo recusado e diagnóstico na Home).
* Fixtures externos baixados de commit fixo com SHA256.
* Nenhum `.pt`/`.h5`/pickle é carregado.
* `scripts/bootstrap.ps1 -InstallStockfish` baixa de URL oficial fixa e **mostra o SHA256** para
  conferência; nada é executado automaticamente após o download.
