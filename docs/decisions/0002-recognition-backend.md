# ADR 0002 — CNN ONNX do fenshot como backend padrão (port com paridade)

**Status:** aceito · 2026-10-13

**Contexto.** A spec prioriza o classificador de 13 classes por célula (candidato principal:
honi05/chess-piece-cnn no Hugging Face). O Hugging Face está bloqueado nesta infraestrutura (403),
logo não foi possível auditar nem medir esse modelo. O fenshot (MIT) fornece um ONNX de 1,3 MB com
pré-processamento documentado e goldens.

**Decisão.** Portar para NumPy o detector e o pré-processamento do fenshot e usar seu ONNX via
ONNX Runtime CPU. Paridade verificada contra os goldens e as 8 capturas reais upstream. Template
matching implementado como segundo baseline e medido.

**Consequências.** 100% de acerto por casa nos benchmarks do laboratório; ~10 ms/posição. Reavaliar
honi05 quando houver acesso (exige conversão PyTorch→ONNX e testes de paridade; nunca carregar
`.pt` de origem não verificada com desserialização insegura).
