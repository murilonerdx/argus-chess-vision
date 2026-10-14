"""Maia (CSSLab, GPL-3.0) via lc0: lances "humanos" de um nível de rating.

As redes Maia foram treinadas para PREVER o lance que pessoas de ~1100/1500/1900 de rating jogam
no Lichess. Com ``nodes=1`` o lc0 devolve só a rede (sem busca) e, com ``VerboseMoveStats``, a
probabilidade de cada lance (``P: xx%``). ``MaiaPolicy`` sorteia por essa distribuição — erra como
gente do nível, não por sorteio uniforme.

Uso: laboratório, Planejador e torneio do próprio ARGUS. Opcional: requer ``lc0`` e os pesos
(``scripts/install.ps1 -WithMaia`` / ``scripts/install.sh --with-maia``).
"""

from __future__ import annotations

import logging
import os
import random
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.engine

from argus.chess.strength import MoveChoice, StrengthLevel, line_value
from argus.domain.types import EngineAnalysis

log = logging.getLogger(__name__)

MAIA_RATINGS = (1100, 1500, 1900)
_POLICY_RE = re.compile(r"^(\S+)\s+\(.*?\(P:\s*([\d.]+)%\)")


class MaiaUnavailableError(RuntimeError):
    pass


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def find_lc0() -> Path | None:
    exe = "lc0.exe" if sys.platform == "win32" else "lc0"
    cands: list[Path] = []
    env = os.environ.get("ARGUS_LC0")
    if env:
        cands.append(Path(env))
    from argus.storage.settings import app_data_dir

    for base in (app_data_dir() / "engines", _repo_root() / "engines"):
        cands += [base / "lc0" / exe, base / exe]
    which = shutil.which(exe)
    if which:
        cands.append(Path(which))
    for p in cands:
        if p.is_file() and (sys.platform == "win32" or os.access(p, os.X_OK)):
            return p
    return None


def find_maia_weights(rating: int) -> Path | None:
    names = [f"maia-{rating}.pb.gz", f"maia-{rating}.pb"]
    dirs: list[Path] = []
    env = os.environ.get("ARGUS_MAIA_DIR")
    if env:
        dirs.append(Path(env))
    from argus.storage.settings import app_data_dir

    dirs += [app_data_dir() / "engines" / "maia", _repo_root() / "engines" / "maia"]
    for d in dirs:
        for n in names:
            if (d / n).is_file():
                return d / n
    return None


def available_ratings() -> list[int]:
    if find_lc0() is None:
        return []
    return [r for r in MAIA_RATINGS if find_maia_weights(r) is not None]


class MaiaClient:
    """Um processo lc0 com uma rede Maia. ``policy`` é thread-safe e bloqueante (~50–100 ms)."""

    def __init__(self, rating: int) -> None:
        lc0 = find_lc0()
        weights = find_maia_weights(rating)
        if lc0 is None or weights is None:
            raise MaiaUnavailableError(
                "Maia indisponível: instale com scripts\\install.ps1 -WithMaia (lc0 + pesos maia-1100/1500/1900)"
            )
        self.rating = rating
        self.lc0 = lc0
        self.weights = weights
        self._engine: chess.engine.SimpleEngine | None = None
        self._lock = threading.Lock()

    def _start(self) -> chess.engine.SimpleEngine:
        if self._engine is None:
            self._engine = chess.engine.SimpleEngine.popen_uci(
                [str(self.lc0), f"--weights={self.weights}"],
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            opts = {"VerboseMoveStats": True}
            if "Threads" in self._engine.options:
                opts["Threads"] = 1  # type: ignore[assignment]
            self._engine.configure(opts)
        return self._engine

    def policy(self, board: chess.Board) -> dict[str, float]:
        """Probabilidade (0–1) de cada lance legal segundo a rede (somente lances com P > 0)."""
        if board.is_game_over():
            return {}
        with self._lock:
            engine = self._start()
            probs: dict[str, float] = {}
            with engine.analysis(board, chess.engine.Limit(nodes=1), info=chess.engine.INFO_ALL) as an:
                for info in an:
                    s = info.get("string")
                    if not s:
                        continue
                    m = _POLICY_RE.match(s)
                    if m and m.group(1) != "node":
                        probs[m.group(1)] = float(m.group(2)) / 100.0
        legal = {mv.uci() for mv in board.legal_moves}
        probs = {u: p for u, p in probs.items() if u in legal}
        total = sum(probs.values())
        return {u: p / total for u, p in probs.items()} if total > 0 else {}

    def close(self) -> None:
        with self._lock:
            eng, self._engine = self._engine, None
        if eng is not None:
            try:
                eng.quit()
            except Exception:
                log.debug("Falha ao encerrar lc0", exc_info=True)


def maia_level(rating: int) -> StrengthLevel:
    return StrengthLevel(
        f"maia-{rating}",
        f"Maia {rating} (humano)",
        f"Joga como pessoas de ~{rating} no Lichess (rede Maia via lc0).",
        4,  # linhas do Stockfish usadas só para medir a perda do lance escolhido
        0.0,
        10_000,
        0.0,
    )


@dataclass
class _Cand:
    move_uci: str
    loss_cp: int
    learned_bonus_cp: float
    weight: float


class MaiaPolicy:
    """Política com a mesma interface de ``MovePolicy`` (``strength``, ``label``, ``choose``)."""

    def __init__(
        self, client: MaiaClient, temperature: float = 1.0, top_p: float = 0.95, seed: int | None = None
    ):
        self.client = client
        self.strength = maia_level(client.rating)
        self.temperature = temperature
        self.top_p = top_p
        self.rng = random.Random(seed)
        self.last_choice: MoveChoice | None = None
        self.last_policy: dict[str, float] = {}
        self.personality = None

    @property
    def label(self) -> str:
        return self.strength.label

    def sample(self, policy: dict[str, float]) -> str | None:
        if not policy:
            return None
        ordered = sorted(policy.items(), key=lambda kv: -kv[1])
        kept: list[tuple[str, float]] = []
        acc = 0.0
        for u, p in ordered:
            kept.append((u, p))
            acc += p
            if acc >= self.top_p:
                break
        if self.temperature <= 0:
            return kept[0][0]
        weights = [p ** (1.0 / self.temperature) for _, p in kept]
        r = self.rng.random() * sum(weights)
        for (u, _), w in zip(kept, weights, strict=True):
            r -= w
            if r <= 0:
                return u
        return kept[-1][0]

    def choose(self, board: chess.Board, analysis: EngineAnalysis | None = None) -> MoveChoice | None:
        policy = self.client.policy(board)
        self.last_policy = policy
        uci = self.sample(policy)
        if uci is None:
            return None
        loss = -1  # desconhecida se o lance não estiver nas linhas do Stockfish
        if analysis is not None and analysis.lines:
            vals = {
                ln.moves_uci[0]: v
                for ln in analysis.lines
                if ln.moves_uci and (v := line_value(ln, board.turn)) is not None
            }
            if vals and uci in vals:
                loss = max(vals.values()) - vals[uci]
        cands = tuple(_Cand(u, 0, 0.0, p) for u, p in sorted(policy.items(), key=lambda kv: -kv[1])[:8])
        choice = MoveChoice(chess.Move.from_uci(uci), loss, cands, False)  # type: ignore[arg-type]
        self.last_choice = choice
        return choice
