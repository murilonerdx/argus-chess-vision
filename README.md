# ARGUS Chess Vision

A **local-first** visual agent for Windows: it observes **only** the screen region you select, reconstructs the board using an ONNX CNN on the CPU, tracks the game with `python-chess` by validating every transition against legal moves, and queries **Stockfish** for recommendations. Automatic move execution is available **only in the local Lab** — a board belonging to the application itself — and every executed move is visually confirmed.

> No cloud, no account, no paid API, no LLM in the critical loop, no mandatory GPU.
> **Do not use this to get assistance in games against human opponents.** See
> [docs/security_and_fair_play.md](docs/security_and_fair_play.md).

Detailed status (what has and has not been validated): [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).

---

## Installation on Windows 10/11 (x64)

Prerequisite: Git (or download the repository ZIP). **One command installs everything:**

```powershell
git clone https://github.com/murilonerdx/eyedrex.git
cd eyedrex
install.cmd          # or: powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Shortcut
```

Then simply run **`run.cmd`** (or the Desktop shortcut created with `-Shortcut`).

The installer downloads **everything at once** and stores it in `vendor\`:

| Item | Destination | Verification |
|---|---|---|
| uv 0.11.32 | `vendor\tools\uv\` | Pinned SHA256 |
| Python 3.12 | `vendor\python\` | Managed by uv |
| All dependencies (`uv.lock`: PySide6, ONNX Runtime, OpenCV, python-chess, MSS, DXcam, tests) | `.venv\` (cache in `vendor\uv-cache\`) | `uv.lock` hashes |
| Official Stockfish 17.1 (tests AVX2 → SSE4.1 → x86-64 and keeps the build supported by your CPU) | `engines\stockfish.exe` | Pinned SHA256 |
| fenshot test captures | `tests\fixtures\external\` | Pinned commit + SHA256 |

* Running it again does not download anything already in `vendor\` with a valid hash (≈ 2 s).
* **No internet / another PC:** copy the entire project folder (including `vendor\`, ~0.9 GB) and run
  `install.cmd -Offline` — everything is reinstalled locally.
* Options: `-SkipStockfish`, `-SkipFixtures`, `-WithPackaging` (PyInstaller), `-Shortcut`, `-Offline`,
  `-WithMaia` (official lc0 v0.31.2 + Maia 1100/1500/1900 networks, pinned SHA256; on Linux,
  `scripts/install.sh --with-maia` builds lc0 from the official tag).
* Linux x86-64: `scripts/install.sh` (same steps, same cache).

Stockfish (GPLv3) is a separate program, stored in `engines\` with its license. The app looks for it
in this order: path configured on the **Engine** page → `ARGUS_STOCKFISH` → `engines\` → `PATH` →
`Program Files`.

## Running

```powershell
run.cmd                         # opens the app (without a console window)
scripts\dev.ps1 -Page sandbox   # opens directly in the Lab, with console/log
```

### 60-second workflow (Lab)

1. **Lab** (sidebar) → choose the agent's color and the Stockfish opponent's level.
2. Under *Observation*, keep **"Capture this screen region (DXcam/MSS)"** — the agent will
   see the actual board pixels on the screen — or use "Internal rendering" in VMs/RDP.
3. Click **Activate agent**. In the **Monitor**, inspect the capture preview with its grid, the
   reconstructed position with per-square confidence, FEN, evaluation/MultiPV, moves, FPS, and latencies.
4. The agent plays; each move appears as *"Move … confirmed on screen in N ms"*.
5. **STOP** (always-visible red button, **F12**, `Ctrl+Shift+X`, or the optional global
   shortcut) immediately stops capture, analysis, and autoplay, and returns the board to you.

### Agent levels and learning (Lab)

* **Agent level** and **Opponent level**: *Beginner*, *Conventional*, *Strong*, and
  *Super intelligent* (always the best move). The levels randomly choose among Stockfish's best
  lines, subject to a maximum centipawn-loss limit per move — they win and lose actual games. The
  opponent can also use Stockfish's native *Skill Level* (0–20).
* **Learn from Lab games**: each game stores (in local SQLite) the result of each move in the
  openings played. In future games, among the acceptable moves for that level, the agent prefers
  moves that led to wins and avoids those that led to losses. This does not apply to Super intelligent.
* **You choose**: when it is the agent's turn, candidate moves appear (with their probabilities and
  types above), and the agent executes the move you click **Play** on.
* **Agent style** (Balanced / Aggressive / Positional) and, for each candidate, the **chance that
  the level will select** that move.
* **Performance by level**: W/D/L score, points percentage, and average centipawn loss per move for
  each pair of levels; includes a clear button.
* Measure levels against each other: `uv run python scripts/strength_ladder.py --games 10`
  (results in [docs/benchmarks/strength/ladder.md](docs/benchmarks/strength/ladder.md)).

Only in the Lab: none of this plays on screens belonging to other games or websites (see
[docs/security_and_fair_play.md](docs/security_and_fair_play.md)).

### Play, train, and have fun

* **Strength 0–100** (or presets) for both the agent and opponent, **Maia 1100/1500/1900** (a network
  that plays like people at those ratings, optional: `install.cmd -WithMaia`) and **7 personalities**:
  Balanced, Attacker, Fortress, Gambit Player, Chaotic, Positional, and **Rival** (studies YOUR moves
  and looks for positions where you tend to make mistakes).
* **Natural play**: makes few mistakes in obvious moves (recaptures) and more in complex, tactical
  positions or when low on time. **Automatic leveling**: strength adjusts after each game to keep
  the score near 50%.
* **Clock** (1+0, 3+2, 5+0, 10+5) with flag fall; **starting advantage** (the agent plays without a
  queen/rook/knight) or **Chess960** (no castling).
* **Live commentary** in Portuguese ("Knight fork!", "Passed pawn advancing!"), endgame summary
  with each side's accuracy, decisive moment, and best moment; animated pieces and sounds (Windows).
* **Play & Train**: tournament between personalities and Maia with standings; your **local rating**
  with a chart; **achievements**; **Tactics & Endgames** (each of your mistakes in the Monitor or Lab
  becomes an exercise).
* **Planner**: **Guess the move** (3 points for the best move, 1 if it is in the top 3), **Plan
  challenge** (the bot looks for a way to break your plan), and "Humans ~1500 play here" (Maia).

Measurements: [docs/benchmarks/bots/ladder.md](docs/benchmarks/bots/ladder.md).

### Coach mode: choose your color and receive the move on every turn

1. **Monitor → "I play as"**: the default **Automatic** uses the color at the bottom of the screen
   and follows the board when it flips in a new game; or choose White/Black. If ARGUS misses moves
   (covered window, fast animation), it recovers up to 4 half-moves by checking legality or
   **re-anchors** to the position on screen.
2. **Select region**: a transparent overlay covers each monitor; drag over the board, adjust using
   the *handles*/arrows, and click **✔ Confirm and start** (or press Enter / double-click;
   `M` = entire monitor, `W` = window under cursor on Windows, `Esc`/right-click cancels).
   Keep the ARGUS window **outside** the board area (the app warns you if it overlaps).
3. Analysis **starts automatically** when you confirm. From then on, in real time:
   * on your turn: **"YOUR TURN — play Nf3 (g1 → f3)"**, an arrow on the board, a plan for the next
     moves, and an evaluation from your point of view;
   * on the opponent's turn: "Opponent's turn — waiting", with their strongest response;
   * **every move** (yours and the opponent's) is evaluated: best move · good · inaccuracy · mistake ·
     blunder, with the best alternative move; the exported PGN is annotated (`?!`, `?`, `??`).

**Your move options** (beside the instruction): up to 8 Stockfish candidates (adjust under
"Move options"), each with evaluation, **expected score**, the Stockfish model's **win/draw/loss**
bar, quality, types (check, capture, sacrifice, king attack, development, castling, passed pawn,
quiet move…), and the plan. The **Best move**, **Safest**, **Aggressive**, and **Positional** buttons
show one option of each type; clicking a move changes the arrow and plan — you choose and play.

* **Colored arrows**: each option has a color (matching the list) and a label with its expected
  score; the selected option is highlighted ("Arrows: selected only" shows only that one).
* **Known moves / "move found"**: the name of the opening being played (from the Lichess book,
  3,865 lines) and the list of moves in this position that follow named lines.
* **Track the selected option**: it becomes a plan. The Monitor tells you whether it is being
  followed, whether the opponent deviated from it (a counter-move), or whether you deviated; the
  **"Is the plan still valid?"** chart shows the evaluation after each move against the value the
  plan promised.

### Planner: build your own moves

On the **Planner** page (or **Open in Planner** in the Monitor), move pieces for both sides and
Stockfish recalculates after every move: it evaluates your move, shows the best response and the
best continuation from it, the options with colored arrows, known moves, and the line chart.
**Play best response**, **Complete line**, ◀ Back / Forward ▶, FEN. **Use as plan in Monitor**
makes the Monitor track that line during the game.

**Analyze both sides** shows the best move for whoever is to move. Use it against the computer,
for training, or for analysis — platforms prohibit engine assistance in games against people.
**Add to repertoire** saves the planned line on the Repertoire page.

### Game reading: where the game is heading

In the Monitor (Stockfish column) and Planner, the **Game reading** panel describes the game
through short, explainable rules (it has no separate engine; it uses analyses already calculated):

* **Direction** — evaluation trend over recent moves ("Your advantage is growing: +0.3 → +1.4")
  and where the engine's principal variation leads: maneuvers ("Knight g1→f3→d4"), exchanges,
  castling, pawn breaks, and the resulting endgame ("leads to a rook endgame with an extra pawn for you").
* **Structure and plans** — opening (or "left theory on move 9 with …Kh8; theory continued
  …Na5/…Nb8/…Bb7"), recognized pawn structure (IQP, hanging pawns, Carlsbad, Maroczy,
  Open Sicilian, French chain, King's Indian, Stonewall, open center, symmetrical), each side's
  typical plan and whether it **is being followed** ("following (12.b4, 14.b5)", "deviating",
  "not started yet"); passed, isolated, backward, doubled pawns, and pawn islands.
* **Focus** — which wing each side is playing on, pawn storms, opposite-side castling, open files,
  strong squares, and exposed king.
* **Patterns** and **Moves played** — fianchetto, minority attack, exchange sacrifice, piece
  maneuvers back and forth, forks/pins, and counts of moves by each piece, captures, checks, and
  when each side castled.

When **I play as** is set, the panel uses "you" and "opponent"; if tracking began in the middle of
the game, counts say "since move N". Rules and limits are documented in ADR 0016.

### Practical traps (Planner and Trapper bot)

Stockfish always assumes the perfect response. People make mistakes. `argus.chess.traps.practical_chances`
runs a 2-ply expectimax search against a **human model**: Maia 1100/1500/1900, your moves ("You"),
or the opening book. For each candidate move, it calculates:
- the value against the best defense and the expected value against the model;
- the chance of an error (a response that loses ≥ 1.5 pawns);
- the most likely error and how to punish it.

A move is marked ★ trap when the error probability is ≥ 25%, the expected gain is ≥ 0.8, and the
move loses no more than 0.5 compared with the engine's best move.

- **Planner → "Practical traps"**: choose who responds and who sets the trap ("For me" or
  "Opponent (against me)"). The calculation runs in the background with its own Stockfish instance
  and displays messages such as "If they play Nxd5 (45%), you win with Nxd5 (+3.5)". Clicking draws
  arrows for the move and the likely mistake. Changing the position cancels the calculation.
- **Trapper personality** (Lab opponent and tournaments): among moves already allowed by the
  strength level, it prefers those with the highest practical value. It never exceeds the level's
  centipawn-loss limit.
- Measured cost: ~3.6 s per position in the Planner (55 evaluations at 60 ms) and ~0.74 s per move
  for Trapper. Details, limitations, and measurements in `docs/decisions/0012-practical-chances-traps.md`.
- None of this appears in the Monitor (live games).

### Shortcuts, command palette, and "Find board"

- **Command palette (Ctrl+K):** type part of any action or page name (without accents; words must
  remain in order — "new game" finds "New game in Lab"); use arrows to select, Enter to run, Esc to close.
- **Configurable shortcuts:** Settings → *Shortcuts*. Defaults: Ctrl+R region · Ctrl+Shift+F find
  board · Ctrl+Return start/stop · Ctrl+P pause · Ctrl+I flip · Ctrl+L Planner · Ctrl+N Lab game ·
  Ctrl+E PGN · Ctrl+Shift+V watch mode. Conflicts (including with STOP F12/Ctrl+Shift+X/Ctrl+. and
  Ctrl+1..9) are highlighted; changes take effect immediately. "Global" (Windows only) triggers the
  action while ARGUS is in the background — always an action belonging to ARGUS itself.
- **Find board (Monitor or Ctrl+Shift+F):** searches the entire screen (all monitors, ~0.2 s at
  1080p) for an 8×8 board and starts observing it, as if you had selected the region. Boards beneath
  the ARGUS window are ignored.
- **Watch mode (opt-in, Monitor):** while the Monitor is idle, searches every 3 s; the same board
  found twice in a row in the same location starts observation. If you stop, it waits for that board
  to leave the screen; STOP disables watch mode. No images are saved.
- **Automatic PGN:** Monitor games are saved to `<data>/pgn/YYYY-MM-DD_HHMMSS.pgn` when the game
  ends or you stop (can be disabled in Settings).
- Details, algorithm, and measurements: `docs/decisions/0011-binds-command-palette-board-finder.md`.

### Automatic game analysis and training plan

The **Analysis** page (right after *Play & Train*): import a PGN (file, pasted text, or games from
local history), choose the player (header name or color), and set the time per move. Stockfish runs
in the background (**Stop** button), and each move receives an evaluation, loss, quality, phase,
and error category — *missed mate*, *missed tactic*, *hanging piece*, *opening error*, *endgame
error*, or *positional inaccuracy* (rules in `docs/decisions/0013-automatic-game-analysis.md`).

- Results: average accuracy and trend, major mistakes, tables by phase, category, and opening, and
  the worst moments; for each game, an evaluation chart, moves color-coded by quality, and a board
  with the best-move arrow.
- **Create training plan**: recommendations with metrics (weakest phase, most frequent error,
  opening to review) and exercises from your mistakes of ≥ 1.5 pawns in *Play & Train › Tactics &
  Endgames* (difficulty estimated by the Maia network, if installed; otherwise by centipawn loss —
  an estimate, not a measurement).
- **Export report**: self-contained Markdown or HTML.
- In code: `argus.analysis.analyze_pgn_file(path, StockfishClient(), player_name="Player")` and
  `training_plan(report, ProgressStore())`.
- Measured on this machine: 0.104 s per position with 0.1 s/move (5 games, 318 positions, 33 s);
  the same analysis using the cache took 0.41 s.

### Tactics & Endgames (Play & Train)

* **Multi-move exercises**: you play, the opponent responds automatically (~0.4 s), and the next
  move is accepted as part of the solution only if it is also forced. Hint (highlights the piece),
  filter by theme (fork, pin, mate in N, sacrifice, rook endgame…) and by source (your mistakes,
  Analysis, factory).
* **Tactics rating (Glicko-2)**: "You (tactics)" goes up or down on the first attempt at each
  exercise, and each exercise has its own rating; the next exercises stay near your level (±150),
  while incorrect ones return after 1, 3, and 7 days.
* **Exercise factory**: Lab bots (strength 35–60) play each other using their own Stockfish instance
  and the resulting tactics become exercises; it also scans your saved games. Each candidate is
  checked with a 1 s analysis before being added (short analysis fluctuates and produced exercises
  without a unique move).
* **Estimated difficulty** using the Maia 1500 network when installed, otherwise a heuristic
  calibrated against it — neither has been validated against people; each exercise's rating adjusts
  based on attempts.
* **Endgames**: catalog (queen vs. king, rook vs. king, won and drawn pawn vs. king, Lucena,
  Philidor, bishop + knight vs. king) or random positions by material, against Stockfish at maximum
  strength. Decision and measurements: `docs/decisions/0015-tactics-endgames-puzzle-factory.md`.

### Opening repertoire (spaced repetition)

The **Repertoire** page (Ctrl+7) stores your White and Black openings as a tree of positions:
transpositions count as the same position. Each of your positions has a prepared move; on the
opponent's turn, the responses you prepared are available.

* **Build**: play on the board and click *Add line from board*, use *Import PGN…*
  (with variations), *Generate from opening…* (book + human model for likely responses +
  Stockfish for your moves), or **Add to repertoire** in the Planner.
* **Train (R reviews + N new)**: ARGUS selects the due line, samples the opponent's responses from
  the ones you prepared (weighted by a human model), and you play your move. A first-try correct
  answer is worth 5 points, after a hint 3, and an incorrect answer 1, using the SM-2 algorithm.
* **Gaps**: common human responses (≥ 10%) without one of your moves, sorted by the chance of
  encountering them, with an engine suggestion.
* **Statistics**: learned cards, completed today, new, 30-day retention, and "leeches"
  (moves forgotten 4 times or more). Decision: `docs/decisions/0014-opening-repertoire-spaced-repetition.md`.
* **Build from your games**: lines using only what ARGUS observed — your most-played move in each
  position and the responses actual opponents have played. Training opponent: Maia, book, or
  **real opponents (observed moves only)**.

### Learning by observation: it learns by watching you and your opponent play

* At the end of each game in the **Monitor** ("Learn from game", enabled by default), ARGUS stores
  the moves from **both sides**: yours ("You") and the opponent's (enter their name in the Monitor;
  blank = "Opponents"). In the **Lab**, it stores your moves against bots. On the **Learning** page,
  you can **import PGNs** and choose whom to observe.
* In the background, a dedicated Stockfish instance **studies** each move (the available options and
  the one selected) and adjusts a **profile**: estimated strength (on the bots' scale), mistakes by
  phase, **preferences** (types of moves the person prefers or avoids: checks, exchanges, castling,
  sacrifices…), and the observed **repertoire**. The adjustment uses the SAME move-selection model
  as the bots, so the profile becomes a bot; style only appears after ~120 studied moves and when
  cross-validation shows it predicts moves not seen by the profile.
* **Mirror**: in the Lab (and tournaments), "Mirror: <player>" plays like that person — repeats their
  openings and chooses among engine lines using the learned strength and preferences. **Play against
  the mirror** on the Learning page puts the mirror in the agent's place, and you play the other side.
* **Bots use only what they observed**: the bots' opening book becomes the one from observed games,
  and Trapper predicts YOUR observed moves instead of using the Maia network. In the Planner,
  "<player> (observed only)" responds in traps; in Repertoire, training can sample responses from
  your real opponents, and **Build from your games** creates lines from what you actually play.
* Measured with players whose parameters were known
  ([docs/benchmarks/observation/](docs/benchmarks/observation/README.md)):
  recovered strength 40 → 40 (Attacker), 40 → 34 (Fortress), 20 → 18 (Balanced), and 65 → 64
  (Balanced with a 0.2 s search); Attacker preferences came out as check +22, sacrifice +32,
  king attack +26, and fork +24 cp (actual values: 25, 45, 35, 30). Limits in ADR 0017.
* Fair play: the opponent's mirror is for training in the Lab (like studying their games);
  nothing learned appears in the Monitor during a game.

### Move mixing: very good + learned + reasonable

In the Lab, **Mix moves** (Stockfish agent and opponent) makes the bot randomly choose a SOURCE
and then a move on every turn: **very good** (loses ≤ 0.25 compared with the engine's best move),
**learned** (seen in observed games — yours and your opponents' — or that has already won/drawn in
the Lab itself; never a blunder), or **reasonable** (loses 0.25–1.5: this is how the bot experiments
with new moves; the result is added to its experience, and successful moves become "learned").
You set the weights (default 50/30/20); if a source has no move in the position, its weight is
redistributed among the others. Commentary shows "[learned move]", etc., and the game summary
counts how many moves came from each source.

With mixing enabled, strength comes from the weights (the worst possible move is "reasonable"):
measured at 0.03 s per move, 50/30/20 scored 96.9% against Strength 75, 65.6% against Strength 85,
and 6.2% against Strength 95; 20/20/60 scored 68.8% against Strength 60 and 15.6% against
Strength 75 (16 games each; [ADR 0018](docs/decisions/0018-move-mix.md)).
More "reasonable" moves = a weaker bot. Experience generalizes by **pawn structure** (complete,
c–f center, and d–e center, with lower weights than the exact position): in a series of 80 games,
"learned" moves increased from 2.6% to 8.0% of all moves (with exact positions alone they stayed
around 1%), without losing strength. Each game summary shows the effective mix.

### Observation details

If the game is not in the starting position, the app asks for side to move, castling rights, and
en passant — none of these are inferred from the image. Orientation is detected with confidence
and can be flipped in the Monitor.

Other inputs: **Open image** (Vision Studio: 64 predictions with top-2, manual correction,
CNN × template comparison, save example opt-in) and **Import PGN** (replay in the Lab).

## Tests, lint, and benchmarks

```powershell
scripts\test.ps1             # ruff + mypy + pytest (offscreen)
scripts\test.ps1 -Fast       # without the full games
scripts\test.ps1 -Fixtures   # also downloads real fenshot captures (pinned commit + SHA256)
scripts\benchmark.ps1 -Games 100   # recognition, engine, capture, and 100-game loop
scripts\package.ps1          # PyInstaller onedir build + zip + SHA256SUMS
```

Linux (development/CI): `uv sync && QT_QPA_PLATFORM=offscreen uv run pytest`; the E2E test with
real screen capture runs using
`xvfb-run -a uv run python tests/e2e/gui_sandbox_screen_capture.py`.

Measured results: [docs/benchmarks.md](docs/benchmarks.md).

## How it works

```
screen region → DXcam/MSS (10–20 FPS, 2-frame buffer, drops stale frames)
 → stability gate (recognizes only after N unchanged frames)
 → 8×8 grid (fenshot detector port) → 64 tiles → ONNX CNN (1 batch, ~10 ms)
 → occlusion detector → reconciliation against legal successors (python-chess)
 → Stockfish (UCI process, cancellable, MultiPV) → [Lab] safe executor → visual verification
```

Details: [docs/architecture.md](docs/architecture.md) · decisions in [docs/decisions/](docs/decisions/)
· project audit: [docs/research/open_source_audit.md](docs/research/open_source_audit.md).

## Structure

```
src/argus/   app, bootstrap, domain, capture, vision, chess, execution, orchestrator,
             sandbox, observability, storage, ui
models/      chess-tiles-v2.onnx (fenshot, MIT) + manifest.json (SHA256)
assets/      cburnett SVG pieces
tests/       unit, integration, e2e (+ fixtures)
scripts/     bootstrap/dev/test/benchmark/package (.ps1), fetch_fixtures, sandbox_loop
docs/        architecture, ADRs, audit, benchmarks, security, training
```

Local data (preferences, SQLite history, logs, opt-in recordings) is stored in
`%LOCALAPPDATA%\argus\ARGUS Chess Vision` (override with `ARGUS_DATA_DIR`).

## License

ARGUS code: MIT. Note: the app imports **python-chess (GPL-3.0)**, so **distributed binaries**
are GPL-3.0; PySide6 is LGPL-3.0; Stockfish is GPL-3.0 and is not bundled. See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Pieces: Colin M. L. Burnett (BSD).
