# Treinamento (M6) — decisão: **não treinar agora**

A spec manda treinar somente se os testes de generalização ou latência justificarem.

Evidência atual (`docs/benchmarks.md`):

* Tabuleiro do laboratório (peças cburnett, 4 temas, 3 tamanhos, orientações alternadas, destaques e
  coordenadas): **100% de acerto por casa** com a CNN existente.
* Capturas reais do conjunto de teste do fenshot: 7/7 exatas + 1 rejeição correta por baixa confiança.
* Latência ~10 ms/posição em CPU (bem abaixo da meta de 150 ms p95).

Logo os notebooks Colab (`00…04`) **não foram criados**: seria trabalho especulativo. Gatilhos para
retomar: (1) conjunto de avaliação real do usuário (Estúdio de visão → "Salvar exemplo") com taxa de
acerto exata < 95%; (2) novo estilo de peça/tema recorrente com falhas; (3) necessidade de reduzir
latência em hardware fraco. Pipeline previsto: corpus sintético renderizado com `argus.sandbox.render`
(zero desvio treino/produção, como no fenshot), CNN pequena vs. MobileNetV3-Small, export ONNX com
teste de paridade, e só adotar se vencer o modelo atual neste mesmo benchmark.
