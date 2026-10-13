# ADR 0004 — Execução no laboratório por cliques sintéticos no próprio widget

**Status:** aceito · 2026-10-13

O executor não move o cursor do sistema nem injeta entrada no SO. Ele envia `QMouseEvent`
somente ao `ChessBoardWidget` do laboratório (`QApplication.sendEvent`), exercitando o mesmo
caminho de clique-clique e seletor de promoção usado pelo usuário. Assim (a) é impossível agir
fora do app, (b) o usuário mantém o mouse livre e (c) a percepção continua honesta: o agente
decide apenas pelo que é capturado da tela (ou pela renderização interna, quando escolhida) e
verifica o resultado no frame seguinte. Alvos aceitos: subclasses de `AuthorizedSandboxTarget`
definidas nos módulos do ARGUS (teste negativo cobre subclasses externas e objetos arbitrários).
