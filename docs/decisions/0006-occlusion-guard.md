# ADR 0006 — Detector de oclusão para casas previstas vazias

**Status:** aceito · 2026-10-13

**Achado (teste de robustez).** Um disco cinza cobrindo uma casa inteira foi classificado pela
CNN como "vazia" com 96% de confiança: um classificador por casa não distingue um oclusor
uniforme de uma casa vazia. A leitura saía marcada como confiável.

**Decisão.** Para casas previstas vazias, comparar a cor média do centro com a dos quatro cantos
(mínimo das distâncias). Casas vazias e destaques são uniformes; rótulos de coordenada afetam no
máximo dois cantos; um objeto sobre o centro altera a relação com os quatro. Casas suspeitas têm
a distribuição achatada (a reconciliação legal passa a depender das demais casas) e a observação
é marcada `is_occluded` → o rastreador espera estabilizar.

**Evidência.** `tests/integration/test_recognition.py::test_occlusion_is_flagged_not_hallucinated`
(0 leituras erradas marcadas como confiáveis em 10 casos) e partidas do laboratório sem falsos
positivos (incidentes = 0).
