"""Execução headless do laboratório: o agente joga partidas completas OBSERVANDO PIXELS.

A "tela" é a renderização do tabuleiro da sandbox (mesma função usada pelo widget).
O agente: captura -> portão de estabilidade -> CNN ONNX -> reconciliação legal ->
Stockfish -> executor local (cliques sintéticos no modelo) -> verificação visual.
Usado por testes E2E e por ``scripts/benchmark.ps1`` (laço de N partidas).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

import chess
import chess.pgn
import numpy as np

from argus.capture.replay_provider import CallableCapture
from argus.chess.analysis import AnalysisProfile
from argus.chess.stockfish_client import EngineOptions, StockfishClient
from argus.chess.strength import MovePolicy, level
from argus.domain.types import AppState, Orientation
from argus.execution.local_sandbox import HeadlessSandboxTarget, LocalSandboxExecutor
from argus.orchestrator.controller import ControllerConfig, SessionController, SessionMode
from argus.orchestrator.event_bus import ControllerListener
from argus.sandbox.game import SandboxBoardModel, SandboxGame
from argus.sandbox.opponent import StockfishOpponent
from argus.sandbox.render import render_board_rgb
from argus.storage.learning import LearningStore, agent_acpl
from argus.vision.onnx_classifier import OnnxTileClassifier
from argus.vision.recognizer import BoardRecognizer

log = logging.getLogger(__name__)


@dataclass
class GameReport:
    index: int
    agent_color: str
    result: str
    plies: int
    agent_moves: int
    duration_s: float
    pgn: str
    completed: bool
    reason: str = ""
    agent_acpl: float | None = None


@dataclass
class RunReport:
    games: list[GameReport] = field(default_factory=list)
    illegal_moves_sent: int = 0
    rejected_actions: int = 0
    verified_moves: int = 0
    incidents: dict[str, int] = field(default_factory=dict)
    decision_ms: list[float] = field(default_factory=list)
    recognition_ms: list[float] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class _Collector(ControllerListener):
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []
        self.states: list[AppState] = []

    def on_message(self, level: str, text: str) -> None:
        self.messages.append((level, text))
        log.debug("[%s] %s", level, text)

    def on_state(self, old: AppState, new: AppState, reason: str) -> None:
        self.states.append(new)


def run_sandbox_games(
    n_games: int = 1,
    board_px: int = 480,
    theme: str = "brown",
    agent_time_s: float = 0.05,
    opponent_time_s: float = 0.02,
    opponent_skill: int = 3,
    max_plies: int = 160,
    game_timeout_s: float = 240.0,
    fps: float = 30.0,
    stable_frames: int = 2,
    agent_level: str | None = None,
    opponent_level: str | None = None,
    learning: LearningStore | None = None,
    seed: int | None = None,
) -> RunReport:
    """Requer ``QGuiApplication`` (ou ``QApplication``) já criado (renderização SVG).

    ``agent_level``/``opponent_level``: níveis de ``argus.chess.strength`` (None = agente na melhor
    linha e adversário com ``opponent_skill``). ``learning``: registra cada partida e usa o
    histórico nas escolhas do agente.
    """
    report = RunReport()
    game = SandboxGame(chess.WHITE)
    model = SandboxBoardModel(game)
    margin = 24
    state = {"orientation": Orientation.WHITE_BOTTOM}
    frame_lock = threading.Lock()
    cache: dict[str, object] = {"version": -1, "img": None}

    def screen() -> np.ndarray:
        board, last, version = game.snapshot()
        with frame_lock:
            if cache["version"] != version:
                hl = (last.from_square, last.to_square) if last else ()
                cache["img"] = render_board_rgb(
                    board, board_px, state["orientation"], theme, margin=margin, highlights=hl
                )
                cache["version"] = version
            img = cache["img"]
        assert isinstance(img, np.ndarray)
        return img

    recognizer = BoardRecognizer(OnnxTileClassifier())
    engine = StockfishClient(options=EngineOptions(threads=1, hash_mb=32))
    opponent = StockfishOpponent(
        game,
        time_s=opponent_time_s,
        skill=opponent_skill,
        strength=level(opponent_level) if opponent_level else None,
        seed=None if seed is None else seed + 1,
    )
    target = HeadlessSandboxTarget(model)
    executor = LocalSandboxExecutor(target)
    policy = MovePolicy(level(agent_level), learning, seed) if agent_level else None
    cfg = ControllerConfig(
        stable_frames=stable_frames, profile=AnalysisProfile("bench", agent_time_s, 1), move_policy=policy
    )
    collector = _Collector()
    opponent.start()
    try:
        for i in range(n_games):
            agent = chess.WHITE if i % 2 == 0 else chess.BLACK
            state["orientation"] = (
                Orientation.WHITE_BOTTOM if agent == chess.WHITE else Orientation.BLACK_BOTTOM
            )
            opponent.set_enabled(False)
            game.new_game(agent)
            model.selected = None
            model.promotion = None
            controller = SessionController(recognizer, engine, executor, cfg)
            controller.add_listener(collector)
            capture = CallableCapture(screen, (board_px + 2 * margin, board_px + 2 * margin), target_fps=fps)
            t0 = time.monotonic()
            controller.start(capture, SessionMode.SANDBOX_AUTOPLAY, agent_color=agent)
            opponent.set_enabled(True)
            reason = ""
            while True:
                time.sleep(0.05)
                board, _, _ = game.snapshot()
                if game.is_over:
                    reason = "fim de jogo"
                    break
                if len(board.move_stack) >= max_plies:
                    reason = f"limite de {max_plies} meios-lances"
                    break
                if time.monotonic() - t0 > game_timeout_s:
                    reason = "timeout"
                    report.errors.append(f"jogo {i}: timeout no estado {controller.state}")
                    break
                if controller.state == AppState.ERROR and controller.incidents.get("verification_mismatch"):
                    reason = "erro de verificação"
                    report.errors.append(f"jogo {i}: {collector.messages[-1:]}")
                    break
            opponent.set_enabled(False)
            controller.stop()
            board, _, _ = game.snapshot()
            m = controller.metrics()
            for k, v in m.incidents.items():
                report.incidents[k] = report.incidents.get(k, 0) + v
            report.verified_moves += controller.verified_moves
            report.decision_ms.extend(controller.stats["decision"].values())
            report.recognition_ms.extend(controller.stats["recognition"].values())
            pgn_game = chess.pgn.Game.from_board(board)
            pgn_game.headers["Event"] = "ARGUS sandbox headless"
            pgn_game.headers["White"] = "ARGUS" if agent == chess.WHITE else "Stockfish-sandbox"
            pgn_game.headers["Black"] = "ARGUS" if agent == chess.BLACK else "Stockfish-sandbox"
            result = board.result(claim_draw=True)
            acpl = agent_acpl(controller.reviews, agent)
            if learning is not None and game.is_over:
                learning.record_game(
                    board, agent, agent_level or "super", opponent_level or f"skill {opponent_skill}", acpl
                )
            report.games.append(
                GameReport(
                    index=i,
                    agent_color="white" if agent == chess.WHITE else "black",
                    result=result,
                    plies=len(board.move_stack),
                    agent_moves=sum(
                        1 for j in range(len(board.move_stack)) if (j % 2 == 0) == (agent == chess.WHITE)
                    ),
                    duration_s=time.monotonic() - t0,
                    pgn=str(pgn_game),
                    completed=game.is_over or reason.startswith("limite"),
                    reason=reason,
                    agent_acpl=acpl,
                )
            )
        report.rejected_actions = game.stats.rejected_actions
        report.illegal_moves_sent = sum(1 for r in executor.log if r.status.value == "failed")
    finally:
        opponent.stop()
        engine.close()
    return report
