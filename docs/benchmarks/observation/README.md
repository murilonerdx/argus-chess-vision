# Aprendizado por observação — medição com jogadores conhecidos

Gerado por `scripts/observation_eval.py --games 24` (lance dos bots 0.03s, estudo 0.05s MultiPV 20; Stockfish 16, 1 thread). Cada alvo joga contra o Equilibrado da mesma força; 75% das partidas treinam, 25% testam (por partida).

| Alvo | Força real | Força ajustada | Lances treino/teste | LL/lance espelho | LL/lance só força | 1º palpite espelho | 1º palpite só força | 1º palpite = melhor do motor |
|---|---|---|---|---|---|---|---|---|
| Atacante 40 | 40 | 40 | 756/257 | -2.704 | -2.724 | 28.4% | 25.7% | 27.2% |
| Muralha 40 | 40 | 34 | 759/254 | -2.502 | -2.509 | 28.0% | 28.0% | 28.3% |
| Posicional 65 | 65 | 44 | 748/216 | -2.567 | -2.563 | 25.0% | 25.0% | 27.3% |
| Equilibrado 20 | 20 | 18 | 752/215 | -3.058 | -3.060 | 24.2% | 23.3% | 24.6% |

Gostos aprendidos (cp, |valor| ≥ 5; a interface só mostra ≥ 10) × personalidade verdadeira:

* **Atacante 40** — aprendido: `{'xeque': 21.8, 'captura': -5.9, 'sacrifício': 32.1, 'ataque ao rei': 25.9, 'desenvolvimento': 8.4, 'lance tranquilo': -20.3, 'garfo': 23.6, 'cravada': 20.7}` · verdadeiro: `{'xeque': 25, 'sacrifício': 45, 'ataque ao rei': 35, 'garfo': 30, 'captura': 10, 'xeque-mate': 100}`
* **Muralha 40** — aprendido: `{'captura': -11.2, 'troca': 5.8, 'sacrifício': -5.0, 'lance tranquilo': -7.3}` · verdadeiro: `{'roque': 25, 'lance tranquilo': 10}`
* **Posicional 65** — aprendido: `{'xeque': -30.1, 'troca': -6.2, 'sacrifício': -8.5, 'promoção': 9.4, 'roque': 5.7, 'desenvolvimento': 39.3, 'avanço de peão': 23.0, 'peão passado': 28.1, 'garfo': 9.2, 'cravada': -12.3}` · verdadeiro: `{'lance tranquilo': 20, 'desenvolvimento': 25, 'roque': 30, 'peão passado': 25, 'avanço de peão': 10}`
* **Equilibrado 20** — aprendido: `{'xeque': 5.6, 'ataque ao rei': 7.7, 'desenvolvimento': -7.2, 'lance tranquilo': -8.9}` · verdadeiro: `{}`

Observações: os bots têm termos que o perfil não representa (risco V/E/D do Muralha e do Atacante,
trocas quando à frente), então o ajuste é deliberadamente *mal especificado*, como seria com uma
pessoa. LL = log-verossimilhança média por lance (nats; maior é melhor).

## Por que o Posicional 65 saiu 44? (experimentos, 12 partidas cada)

| Alvo | Lance do bot | Estudo | Força ajustada | Perda média (cp) |
|---|---|---|---|---|
| Posicional 65 | 0,03 s | 0,05 s | 44 | 70 |
| Posicional 65 (mesmas partidas) | 0,03 s | 0,3 s | 44 | 78 |
| Equilibrado 65 (sem estilo) | 0,03 s | 0,2 s | 44 | 71 |
| Equilibrado 65 | 0,2 s | 0,2 s | **64** | 55 |
| Posicional 65 | 0,2 s | 0,2 s | **62** | 53 |

* Reestudar as mesmas partidas mais fundo não muda a força: não é ruído do estudo.
* Um bot sem estilo de força 65 também sai 44 quando pensa 0,03 s por lance: não é o estilo.
* Com 0,2 s por lance o mesmo bot sai 64 (e o Posicional, 62): a busca rasa do bot faz ele jogar,
  de fato, como uma força ~44. O ajuste mede o jogo real, não o número configurado.

Dados: `experiments.json`. Comandos: `scripts/observation_eval.py --games 12 --targets posicional:65
--study-time 0.3 --cache <pasta>` (reaproveita as partidas) e `--play-time 0.2`.
