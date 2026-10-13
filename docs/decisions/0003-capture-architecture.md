# ADR 0003 — Captura por região com thread própria, ring buffer de 2 e portão de estabilidade

**Status:** aceito · 2026-10-13

DXcam (Windows) e MSS compartilham `ThreadedCapture`: os handles nativos são criados na thread
de captura; o consumidor recebe sempre o frame mais novo; frames não consumidos são descartados e
contados (`frames_dropped`). Usamos `grab(region, new_frame_only=False)` do DXcam no nosso laço
(ritmo e métricas uniformes entre backends) em vez de `camera.start()`. Região que cruza monitores
é rejeitada com erro claro (DXGI captura por output); o overlay seleciona dentro de uma tela.
Inferência só ocorre após `stable_frames` sem mudança — captura contínua ≠ inferência contínua.
