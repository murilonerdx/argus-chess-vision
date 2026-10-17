"""``SessionController``: orquestra captura -> portão de mudança -> reconhecimento -> rastreamento
-> Stockfish -> (somente laboratório) execução -> verificação.

Threads:
* captura (do provedor) produz frames num ring buffer de 2;
* orquestrador (``argus-orchestrator``) consome SEMPRE o frame mais novo, processa
  comandos e resultados do motor numa fila própria — um único dono do estado;
* motor (``AnalysisService``) em processo separado, cancelável.

Toda API pública é idempotente e pode ser chamada de qualquer thread (inclusive da UI).
``stop()`` funciona mesmo durante inferência ou cálculo do motor: desarma o executor,
cancela a análise e encerra a captura sem esperar o fim do trabalho em andamento.
"""

from __future__ import annotations

import dataclasses
import enum
import logging
import queue
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import chess

from argus.capture.base import ThreadedCapture
from argus.capture.change_detector import GateDecision, StabilityGate
from argus.chess.analysis import PROFILES, AnalysisProfile
from argus.chess.coach import MoveReview, review_move
from argus.chess.fen import START_PLACEMENT, FenMetadata, rotate_placement
from argus.chess.game_tracker import GameTracker, SyncStatus, TrackerEvent
from argus.chess.legal_reconciler import LegalReconciler
from argus.chess.stockfish_client import AnalysisService, StockfishClient
from argus.chess.strength import MovePolicy
from argus.domain.types import (
    AppState,
    BoardCorners,
    BoardObservation,
    CapturedFrame,
    ChessPosition,
    EngineAnalysis,
    Orientation,
    Region,
)
from argus.execution.base import ActionExecutor, ExecutionRequest, ExecutionStatus
from argus.execution.no_op import NoOpExecutor
from argus.observability.metrics import ResourceMonitor, RollingStats
from argus.orchestrator.event_bus import ControllerListener, ListenerFanout, MetricsSnapshot
from argus.orchestrator.state_machine import StateMachine
from argus.vision.recognizer import BoardRecognizer

log = logging.getLogger(__name__)


def _other(orient: Orientation) -> Orientation:
    return Orientation.BLACK_BOTTOM if orient == Orientation.WHITE_BOTTOM else Orientation.WHITE_BOTTOM


# estimativa da tela (peças/peões) confiante o bastante para inverter a orientação travada antes de
# reancorar numa posição desconhecida (no meio-jogo ela passa de 0,9; finais ficam abaixo)
SCREEN_FLIP_CONFIDENCE = 0.85


class SessionMode(enum.StrEnum):
    OBSERVE = "observe"  # análise apenas (padrão; qualquer fonte autorizada pelo usuário)
    SANDBOX_AUTOPLAY = "sandbox-autoplay"  # somente com alvo do laboratório local


@dataclass
class ControllerConfig:
    stable_frames: int = 3
    change_threshold: float = 6.0
    profile: AnalysisProfile = field(default_factory=lambda: PROFILES["instantaneo"])
    verify_timeout_s: float = 6.0
    lost_grid_after: int = 3  # observações ruins seguidas antes de re-detectar
    min_grid_mean_confidence: float = 0.6
    orientation_lock_confidence: float = 0.75
    preview_every_n: int = 1
    record_dir: Path | None = None  # gravação opt-in de frames estáveis
    # Nível de força do agente no LABORATÓRIO (None = sempre a melhor linha). Só é usado no
    # modo SANDBOX_AUTOPLAY; a observação/treinador sempre mostra a melhor linha.
    move_policy: MovePolicy | None = None
    # Laboratório, modo "Você escolhe": o agente espera ``choose_move`` com um dos candidatos.
    manual_choice: bool = False


@dataclass
class _Pending:
    move: chess.Move
    position_id: str
    deadline: float
    t0: float


class SessionController:
    def __init__(
        self,
        recognizer: BoardRecognizer,
        engine: StockfishClient | None = None,
        executor: ActionExecutor | None = None,
        config: ControllerConfig | None = None,
    ) -> None:
        self.recognizer = recognizer
        self.engine = engine
        self.executor: ActionExecutor = executor or NoOpExecutor()
        self.config = config or ControllerConfig()
        self.events = ListenerFanout()
        self.sm = StateMachine(self._on_state_change)
        self.tracker = GameTracker()
        self.gate = StabilityGate(self.config.stable_frames, self.config.change_threshold)
        self.mode = SessionMode.OBSERVE
        self.agent_color: chess.Color = chess.WHITE
        self.capture: ThreadedCapture | None = None
        self.corners: BoardCorners | None = None
        self.orientation: Orientation | None = None  # None = automática até travar
        self._commands: queue.Queue[tuple[str, object]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self._paused = threading.Event()
        self._analysis_service: AnalysisService | None = None
        self._last_obs: BoardObservation | None = None
        self._last_analysis: EngineAnalysis | None = None
        self._analysed_ids: set[str] = set()
        self._pending: _Pending | None = None
        self._bad_grid = 0
        self._calib_warned = False
        self._metadata_requested_for: str | None = None
        self._stable_t0: float | None = None
        self._frames_seen = 0
        self.incidents: Counter[str] = Counter()
        self.stats = {
            k: RollingStats(200)
            for k in ("recognition", "inference", "reconcile", "engine", "decision", "execute")
        }
        self.recognitions = 0
        self.verified_moves = 0
        self._resources: ResourceMonitor | None = None
        self._last_metrics = 0.0
        self.analysis_history: dict[int, EngineAnalysis] = {}  # ply -> análise final (para PGN)
        self.finished_games: list[chess.Board] = []
        self.my_color: chess.Color | None = None
        self.reviews: dict[int, MoveReview] = {}  # ply -> avaliação do lance daquele ply
        self._review_pending: set[int] = set()
        self._pid_by_ply: dict[int, str] = {}
        self._latest_by_pid: dict[str, EngineAnalysis] = {}
        self._awaiting: tuple[EngineAnalysis, ChessPosition] | None = None

    # ================================================================ API pública
    def add_listener(self, listener: ControllerListener) -> None:
        self.events.add(listener)

    @property
    def state(self) -> AppState:
        return self.sm.state

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def select_region(self, region: Region) -> None:
        """Troca a região capturada; força nova calibração da grade."""
        if self.capture is not None:
            self.capture.set_region(region)
        self._commands.put(("recalibrate", None))

    def update_calibration(
        self,
        corners: BoardCorners | None = None,
        orientation: Orientation | None = None,
        auto_orientation: bool = False,
    ) -> None:
        self._commands.put(("calibration", (corners, orientation, auto_orientation)))

    def set_initial_position(self, placement: str, meta: FenMetadata) -> None:
        """Resposta do usuário ao pedido de metadados (lado da vez, roque, en passant)."""
        self._commands.put(("initial", (placement, meta)))

    def reset_to_start_position(self) -> None:
        self._commands.put(("initial", (START_PLACEMENT, None)))

    def choose_move(self, move_uci: str) -> None:
        """Modo "Você escolhe" do laboratório: lance escolhido pelo usuário para o agente executar."""
        self._commands.put(("choose", move_uci))

    @property
    def awaiting_choice_position_id(self) -> str | None:
        aw = self._awaiting
        return aw[1].position_id if aw is not None else None

    def set_profile(self, profile: AnalysisProfile) -> None:
        self.config.profile = profile
        if self._analysis_service is not None:
            self._analysis_service.profile = self._effective_profile()

    def _effective_profile(self) -> AnalysisProfile:
        """Perfil do motor; no laboratório garante as linhas MultiPV que o nível precisa."""
        p = self.config.profile
        policy = self.config.move_policy
        if (
            self.mode == SessionMode.SANDBOX_AUTOPLAY
            and policy is not None
            and policy.strength.multipv > p.multipv
        ):
            p = dataclasses.replace(p, multipv=policy.strength.multipv)
        return p

    def start(
        self,
        capture: ThreadedCapture,
        mode: SessionMode = SessionMode.OBSERVE,
        agent_color: chess.Color = chess.WHITE,
        corners: BoardCorners | None = None,
        orientation: Orientation | None = None,
        my_color: chess.Color | None = None,
        my_color_is_bottom: bool = False,
    ) -> None:
        """``my_color``: cor do usuário no modo treinador (None = analisar os dois lados).

        ``my_color_is_bottom``: a cor do usuário é a que está EMBAIXO na tela (padrão das plataformas).
        Se a orientação for detectada ou mudar (ex.: partida nova com a outra cor), ``my_color`` acompanha.
        """
        if self.running:
            raise RuntimeError("Sessão já em execução; chame stop() antes")
        if mode == SessionMode.SANDBOX_AUTOPLAY and self.executor.name != "local-sandbox":
            raise PermissionError("Autoplay exige o executor do laboratório local")
        self.mode = mode
        self.agent_color = agent_color
        self.my_color = my_color
        self.my_color_is_bottom = my_color_is_bottom
        if my_color_is_bottom and orientation is not None:
            self.my_color = chess.WHITE if orientation == Orientation.WHITE_BOTTOM else chess.BLACK
        self._orient_votes: list[Orientation] = []
        self._lost_seen: tuple[str, int] = ("", 0)
        self._reset_reviews()
        self.capture = capture
        self.corners = corners
        self.orientation = orientation
        self.gate = StabilityGate(self.config.stable_frames, self.config.change_threshold)
        self.gate.corners = corners
        self.tracker = GameTracker()
        self._pending = None
        self._awaiting = None
        self._analysed_ids.clear()
        self._metadata_requested_for = None
        self._stop_evt.clear()
        self._paused.clear()
        self._drain_commands()
        if self.sm.state == AppState.ERROR:
            self.sm.to(AppState.IDLE, "reinício")
        if self.sm.state == AppState.STOPPED:
            self.sm.to(AppState.IDLE, "reinício")
        if self.engine is not None:
            self._analysis_service = AnalysisService(
                self.engine, self._on_engine_result, self._effective_profile()
            )
            self._analysis_service.start()
        self._arm_executor(mode == SessionMode.SANDBOX_AUTOPLAY)
        capture.start()
        try:
            self._resources = ResourceMonitor()
        except Exception:
            self._resources = None
        self.sm.to(AppState.CALIBRATING if corners is None else AppState.WATCHING, "início")
        self._thread = threading.Thread(target=self._run, name="argus-orchestrator", daemon=True)
        self._thread.start()

    def pause(self) -> None:
        if not self.running or self._paused.is_set():
            return
        self._paused.set()
        self._arm_executor(False)
        if self._analysis_service is not None:
            self._analysis_service.set_paused(True)
        self._pending = None
        self._awaiting = None
        self.sm.try_to(AppState.PAUSED, "pausa do usuário")

    def resume(self) -> None:
        if not self.running or not self._paused.is_set():
            return
        self._paused.clear()
        if self._analysis_service is not None:
            self._analysis_service.set_paused(False)
        self.gate.force_recognition()
        self._analysed_ids.clear()
        self._arm_executor(self.mode == SessionMode.SANDBOX_AUTOPLAY)
        self.sm.try_to(AppState.CALIBRATING if self.corners is None else AppState.WATCHING, "retomada")
        self._commands.put(("wake", None))

    def stop(self, timeout: float = 1.5) -> None:
        """Interrupção imediata e idempotente."""
        self._stop_evt.set()
        self._awaiting = None
        self._arm_executor(False)
        try:
            self.executor.cancel()
        except Exception:
            log.exception("cancel do executor falhou")
        if self._analysis_service is not None:
            self._analysis_service.stop(timeout=timeout)
            self._analysis_service = None
        if self.capture is not None:
            self.capture.stop(timeout=timeout)
        self._commands.put(("wake", None))
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout)
        self._thread = None
        self._pending = None
        self.sm.try_to(AppState.STOPPED, "parada")

    # ============================================================ thread principal
    def _run(self) -> None:
        try:
            while not self._stop_evt.is_set():
                self._process_commands()
                if self._paused.is_set():
                    self._wait_command(0.1)
                    continue
                self._check_verification_timeout()
                cap = self.capture
                if cap is None:
                    break
                frame = cap.get_frame(timeout=0.05)
                if frame is None:
                    if not cap.running and not self._stop_evt.is_set():
                        self._fail("captura encerrada: " + (cap.get_metrics().last_error or "fim da fonte"))
                        break
                    self._maybe_metrics()
                    continue
                self._handle_frame(frame)
                self._maybe_metrics()
        except Exception as exc:
            log.exception("Falha no orquestrador")
            self._fail(f"erro interno: {type(exc).__name__}: {exc}")

    def _wait_command(self, timeout: float) -> None:
        try:
            cmd = self._commands.get(timeout=timeout)
        except queue.Empty:
            return
        self._commands.put(cmd)

    def _drain_commands(self) -> None:
        while True:
            try:
                self._commands.get_nowait()
            except queue.Empty:
                return

    def _process_commands(self) -> None:
        while True:
            try:
                name, payload = self._commands.get_nowait()
            except queue.Empty:
                return
            try:
                self._apply_command(name, payload)
            except Exception as exc:
                log.exception("Comando %s falhou", name)
                self.events.on_message("error", f"Comando {name} falhou: {exc}")

    def _apply_command(self, name: str, payload: object) -> None:
        if name == "wake":
            return
        if name == "recalibrate":
            self.corners = None
            if self.tracker.status == SyncStatus.UNSYNCED:
                self.orientation = None  # partida em andamento mantém a orientação já travada
            self.gate.corners = None
            self.gate.reset()
            self.sm.try_to(AppState.CALIBRATING, "nova região")
        elif name == "calibration":
            corners: BoardCorners | None
            orientation: Orientation | None
            auto: bool
            corners, orientation, auto = payload  # type: ignore[misc]
            if corners is not None:
                self.corners = corners
                self.gate.corners = corners
            if orientation is not None or auto:
                self.orientation = orientation
                if self.tracker.status != SyncStatus.UNSYNCED:
                    self.tracker = GameTracker()  # orientação mudou: estado precisa ser refeito
                    self._metadata_requested_for = None
            self.gate.reset()
            self.gate.force_recognition()
        elif name == "initial":
            placement: str
            meta: FenMetadata | None
            placement, meta = payload  # type: ignore[misc]
            if meta is None:
                pos = self.tracker.reset_to_start()
            else:
                pos = self.tracker.reset_from_placement(placement, meta)
            self._metadata_requested_for = None
            self.analysis_history.clear()
            self._reset_reviews()
            self._on_new_position(pos, None)
        elif name == "choose":
            aw = self._awaiting
            current = self.tracker.position()
            if (
                aw is None
                or current is None
                or aw[1].position_id != current.position_id
                or self._paused.is_set()
            ):
                self.events.on_message(
                    "warning", "Escolha ignorada: o agente não está aguardando nesta posição"
                )
                return
            self._awaiting = None
            self._execute(aw[0], current, chess.Move.from_uci(str(payload)))
        elif name == "engine_result":
            assert isinstance(payload, EngineAnalysis)
            self._handle_final_analysis(payload)

    # ============================================================== frames
    def _handle_frame(self, frame: CapturedFrame) -> None:
        self._frames_seen += 1
        if self._frames_seen % max(1, self.config.preview_every_n) == 0:
            self.events.on_frame(frame)
        gate = self.gate.feed(frame.rgb)
        if gate.decision == GateDecision.CHANGING:
            if self._stable_t0 is None:
                self._stable_t0 = time.perf_counter()
            return
        if gate.decision == GateDecision.IDLE:
            self._stable_t0 = None
            return
        t_stable = time.perf_counter()
        self._stable_t0 = None
        if self.config.record_dir is not None:
            self._record(frame)
        if self.corners is None:
            self._calibrate(frame)
            if self.corners is None:
                return
        self.sm.try_to(AppState.RECOGNIZING, "frame estável")
        obs = self.recognizer.observe(frame.rgb, frame.frame_id, self.corners, self.orientation)
        if obs is None:
            return
        self.recognitions += 1
        timings = dict(obs.timings_ms)
        self.stats["recognition"].add(timings.get("total_ms", 0.0))
        self.stats["inference"].add(timings.get("inference_ms", 0.0))
        self._last_obs = obs
        self.events.on_observation(obs)
        if not self._grid_ok(obs, frame):
            return
        self._maybe_lock_orientation(obs)
        self._sync(obs, t_stable)

    def _calibrate(self, frame: CapturedFrame) -> None:
        self.sm.try_to(AppState.CALIBRATING, "localizando tabuleiro")
        from argus.vision.grid import rgb_to_gray

        det = self.recognizer.detect(rgb_to_gray(frame.rgb))
        if det is None or not det.plausible or det.min_confidence < 0.5:
            self.incidents["calibration_failed"] += 1
            if not self._calib_warned:  # avisa uma vez por episódio (evita inundar a UI)
                self._calib_warned = True
                self.events.on_message("warning", "Tabuleiro não encontrado na região; ajuste a seleção")
            self.gate.force_recognition()
            return
        self._calib_warned = False
        self.corners = det.corners
        self.gate.corners = det.corners
        self.gate.reset()
        self.gate.force_recognition()
        self.events.on_message(
            "info",
            "Grade 8x8 encontrada em "
            f"({det.corners.x0:.0f},{det.corners.y0:.0f})-({det.corners.x1:.0f},{det.corners.y1:.0f}), "
            f"confiança média {det.mean_confidence:.2f}",
        )
        self.sm.try_to(AppState.WATCHING, "calibrado")

    def _grid_ok(self, obs: BoardObservation, frame: CapturedFrame) -> bool:
        plausible = not any("rei" in w for w in obs.warnings)
        if obs.mean_confidence >= self.config.min_grid_mean_confidence and plausible:
            if self._bad_grid >= self.config.lost_grid_after:
                self.events.on_message("info", "Tabuleiro reencontrado")
                self.sm.try_to(AppState.WATCHING, "grade recuperada")
            self._bad_grid = 0
            return True
        self._bad_grid += 1
        self.incidents["bad_observation"] += 1
        if self._bad_grid >= self.config.lost_grid_after:
            self.incidents["grid_lost"] += 1
            self._arm_executor(False)
            self._pending = None
            self.corners = None
            self.gate.corners = None
            self.sm.try_to(AppState.ERROR, "tabuleiro perdido; tentando recalibrar")
            self.events.on_message(
                "error", "Tabuleiro perdido ou ocluído — sugestões suspensas; recalibrando"
            )
            self._calibrate(frame)
        else:
            self.gate.force_recognition()
        return False

    def _maybe_lock_orientation(self, obs: BoardObservation) -> None:
        """Trava a orientação automática. Na posição inicial (lida direta ou girada) é imediato;
        no meio da partida exige a mesma estimativa confiante em 3 observações seguidas, para uma
        leitura isolada (peças que mudam de lado no final) não travar errado."""
        if self.orientation is not None:
            return
        start_seen = obs.raw_piece_placement == START_PLACEMENT or (
            obs.reliable and rotate_placement(obs.raw_piece_placement) == START_PLACEMENT
        )
        if start_seen:
            orient = obs.orientation
            if obs.raw_piece_placement != START_PLACEMENT:
                orient = _other(obs.orientation)
            self._set_orientation(orient, "posição inicial")
            return
        if self.my_color_is_bottom and obs.orientation_confidence > 0.5:
            # enquanto não trava, a sua cor já acompanha a melhor estimativa de quem está embaixo
            guess = chess.WHITE if obs.orientation == Orientation.WHITE_BOTTOM else chess.BLACK
            if guess != self.my_color:
                self.my_color = guess
                self.events.on_orientation(obs.orientation, self.my_color)
        if obs.orientation_confidence < self.config.orientation_lock_confidence:
            self._orient_votes.clear()
            return
        self._orient_votes.append(obs.orientation)
        self._orient_votes = self._orient_votes[-3:]
        if len(self._orient_votes) == 3 and len(set(self._orient_votes)) == 1:
            self._set_orientation(
                obs.orientation, f"peças e peões (confiança {obs.orientation_confidence:.2f})"
            )

    def _set_orientation(self, orient: Orientation, reason: str, new_game: bool = True) -> None:
        """Define a orientação; com ``my_color_is_bottom`` a cor do usuário é SEMPRE a de baixo (partida
        nova, tabuleiro girado na tela ou orientação corrigida — ``new_game`` só muda a mensagem)."""
        self.orientation = orient
        self._orient_votes.clear()
        bottom = chess.WHITE if orient == Orientation.WHITE_BOTTOM else chess.BLACK
        if self.my_color_is_bottom:
            self.my_color = bottom
        who = "Brancas" if bottom == chess.WHITE else "Pretas"
        mine = ""
        if self.my_color is not None:
            mine = f"; você joga de {'Brancas' if self.my_color == chess.WHITE else 'Pretas'}"
        self.events.on_message("info", f"Orientação: {who} embaixo ({reason}){mine}")
        self.events.on_orientation(orient, self.my_color)
        self.gate.force_recognition()  # relê o mesmo quadro já na orientação certa

    def _check_flip(self, obs: BoardObservation) -> bool:
        """Tabuleiro girado na tela? (partida nova com a outra cor ou "virar tabuleiro" no site).

        Lê a observação girada 180°: se for a posição inicial → partida nova invertida (a cor do
        usuário acompanha); se for a posição que já acompanhamos → só a vista girou (mesma partida).
        """
        if self.orientation is None or not obs.reliable:
            return False
        rotated = rotate_placement(obs.raw_piece_placement)
        if rotated == obs.raw_piece_placement:
            return False
        board = self.tracker.board
        if rotated == START_PLACEMENT and obs.raw_piece_placement != START_PLACEMENT:
            self._set_orientation(
                _other(self.orientation), "tabuleiro invertido: partida nova", new_game=True
            )
            return True
        if board is not None and rotated == board.board_fen():
            self._set_orientation(_other(self.orientation), "o tabuleiro foi girado na tela", new_game=False)
            return True
        return False

    def _screen_disagrees(self, obs: BoardObservation) -> bool:
        """A própria imagem diz, com confiança, que o outro lado está embaixo."""
        return (
            self.orientation is not None
            and obs.reliable
            and obs.screen_orientation is not None
            and obs.screen_orientation != self.orientation
            and obs.screen_orientation_confidence >= SCREEN_FLIP_CONFIDENCE
        )

    def _flip_by_legality(self, obs: BoardObservation) -> bool:
        """A leitura não segue a partida, mas GIRADA 180° segue (mesma posição ou até 4 meios-lances
        legais adiante): o lado de baixo mudou na tela. Inverte a orientação (a sua cor acompanha) e relê."""
        board = self.tracker.board
        if self.orientation is None or board is None or not obs.reliable:
            return False
        rotated = rotate_placement(obs.raw_piece_placement)
        if rotated == obs.raw_piece_placement:
            return False
        if rotated != board.board_fen() and LegalReconciler.find_path(board, rotated, 4) is None:
            return False
        self.incidents["orientation_flip"] += 1
        self._set_orientation(_other(self.orientation), "a leitura girada segue a partida", new_game=False)
        return True

    def _try_reanchor(self, obs: BoardObservation, t_stable: float) -> bool:
        """Depois de LOST: a mesma colocação confiável por 3 leituras → adota a tela (metadados deduzidos).

        Antes, confere quem está embaixo pela própria imagem: se a estimativa da tela discorda da
        orientação travada com confiança, o certo é inverter — não adotar o tabuleiro de cabeça para baixo."""
        if self._screen_disagrees(obs):
            assert obs.screen_orientation is not None
            self._lost_seen = ("", 0)
            self.incidents["orientation_flip"] += 1
            self._set_orientation(obs.screen_orientation, "peças e peões da tela", new_game=False)
            return True
        placement, count = self._lost_seen
        count = count + 1 if placement == obs.raw_piece_placement else 1
        self._lost_seen = (obs.raw_piece_placement, count)
        if count < 3 or not obs.reliable:
            self.gate.force_recognition()  # a tela parada não gera nova leitura sozinha
            return False
        pos = self.tracker.reanchor(obs.raw_piece_placement)
        if pos is None:
            if self._metadata_requested_for != obs.raw_piece_placement:
                self._metadata_requested_for = obs.raw_piece_placement
                self.events.on_needs_metadata(obs)
            return False
        self._lost_seen = ("", 0)
        self.incidents["reanchor"] += 1
        turn = "Brancas" if " w " in pos.fen else "Pretas"
        self.events.on_message(
            "warning",
            f"Reancorado na posição da tela (vez das {turn}, deduzida); confira o lado da vez se precisar",
        )
        self._on_new_position(pos, t_stable)
        return True

    def _sync(self, obs: BoardObservation, t_stable: float) -> None:
        self.sm.try_to(AppState.SYNCING, "reconciliando")
        if self._check_flip(obs):
            return
        if self.tracker.status == SyncStatus.UNSYNCED:
            if self._screen_disagrees(obs):
                # começo no meio da partida com a orientação errada: inverte antes de pedir os metadados
                self.incidents["orientation_flip"] += 1
                assert obs.screen_orientation is not None
                self._set_orientation(obs.screen_orientation, "peças e peões da tela", new_game=False)
                return
            if obs.raw_piece_placement == START_PLACEMENT and obs.reliable and self.orientation is not None:
                pos = self.tracker.reset_to_start()
                self.events.on_message("info", "Posição inicial reconhecida: estado completo verificado")
                self._on_new_position(pos, t_stable)
            else:
                if self._metadata_requested_for != obs.raw_piece_placement:
                    self._metadata_requested_for = obs.raw_piece_placement
                    self.events.on_needs_metadata(obs)
                self.sm.try_to(AppState.WATCHING, "aguardando metadados")
            return
        current_board = self.tracker.board
        if (
            obs.raw_piece_placement == START_PLACEMENT
            and obs.reliable
            and current_board is not None
            and current_board.board_fen() != START_PLACEMENT
        ):
            # Nenhuma sequência legal volta à posição inicial: é uma nova partida.
            self.finished_games.append(current_board)
            self.analysis_history.clear()
            self._reset_reviews()
            pos = self.tracker.reset_to_start()
            self._pending = None
            self.events.on_message("info", "Nova partida detectada (posição inicial)")
            self._on_new_position(pos, t_stable)
            return
        t0 = time.perf_counter()
        ev = self.tracker.update(obs)
        self.stats["reconcile"].add((time.perf_counter() - t0) * 1000)
        self.events.on_tracker(ev)
        if ev.status == SyncStatus.LOST:
            if self._flip_by_legality(obs):
                return
            self.incidents["desync"] += 1
            self._arm_executor(False)
            self._pending = None
            if self.mode == SessionMode.OBSERVE and self._try_reanchor(obs, t_stable):
                return
            self.sm.try_to(AppState.ERROR, ev.message)
            if self._lost_seen[1] <= 1:
                self.events.on_message("error", ev.message)
            return
        self._lost_seen = ("", 0)
        if ev.message and ev.new_moves_uci:
            self.incidents["recovered_moves"] += 1
            self.events.on_message("info", ev.message[0].upper() + ev.message[1:])
        if ev.status == SyncStatus.UNCERTAIN:
            self.incidents["uncertain"] += 1
            self.gate.force_recognition()
            self.sm.try_to(AppState.WATCHING, "observação incerta")
            return
        if self.sm.state == AppState.ERROR:
            self._arm_executor(self.mode == SessionMode.SANDBOX_AUTOPLAY and not self._paused.is_set())
        if ev.new_moves_uci:
            self._verify_pending(ev)
            assert ev.position is not None
            tracked = self.tracker.board
            if tracked is not None:
                n = len(tracked.move_stack)
                self._review_pending.update(range(n - len(ev.new_moves_uci) + 1, n + 1))
            self._on_new_position(ev.position, t_stable)
        else:
            same = ev.position
            if same is not None and same.position_id not in self._analysed_ids:
                self._on_new_position(same, t_stable)
            elif (
                same is not None
                and self._analysis_service is not None
                and not self._has_final(same.position_id)
            ):
                self.sm.try_to(AppState.THINKING, "sem mudança; análise em andamento")
            else:
                self.sm.try_to(AppState.WATCHING, "sem mudança")

    # ============================================================ motor
    def _on_new_position(self, pos: ChessPosition, t_stable: float | None) -> None:
        self._awaiting = None
        self.events.on_position(pos)
        board = self.tracker.board
        if board is None:
            return
        self._pid_by_ply[len(board.move_stack)] = pos.position_id
        self._resolve_reviews()
        if board.is_game_over(claim_draw=False):
            self.sm.try_to(AppState.WATCHING, "partida encerrada")
            self.events.on_message("info", f"Partida encerrada: {board.result(claim_draw=True)}")
            return
        if self._analysis_service is None:
            self.sm.try_to(AppState.WATCHING, "sem motor")
            return
        self._analysed_ids.add(pos.position_id)
        self._decision_t0 = t_stable if t_stable is not None else time.perf_counter()
        self._analysis_service.submit(pos.position_id, board)
        self.sm.try_to(AppState.THINKING, "analisando")

    def _has_final(self, position_id: str) -> bool:
        return any(a.position_id == position_id for a in self.analysis_history.values())

    def _on_engine_result(self, analysis: EngineAnalysis) -> None:
        """Chamado na thread do motor: parciais vão direto à UI; finais passam pelo orquestrador."""
        current = self.tracker.position()
        if current is None or analysis.position_id != current.position_id:
            return  # análise obsoleta
        self._latest_by_pid[analysis.position_id] = analysis  # melhor esforço p/ avaliar lances
        self.events.on_analysis(analysis)
        if analysis.complete:
            self._commands.put(("engine_result", analysis))

    def _handle_final_analysis(self, analysis: EngineAnalysis) -> None:
        current = self.tracker.position()
        if current is None or analysis.position_id != current.position_id or self._paused.is_set():
            return
        self._last_analysis = analysis
        self.stats["engine"].add(analysis.time_ms)
        t0 = getattr(self, "_decision_t0", None)
        if t0 is not None:
            self.stats["decision"].add((time.perf_counter() - t0) * 1000)
        board = self.tracker.board
        if board is not None:
            self.analysis_history[len(board.move_stack)] = analysis
            self._resolve_reviews()
        if analysis.best_move_uci is None:
            self.sm.try_to(AppState.WATCHING, "sem lance")
            return
        self.sm.try_to(AppState.PROPOSING, f"melhor lance {analysis.best_move_uci}")
        if self.mode == SessionMode.SANDBOX_AUTOPLAY and board is not None and board.turn == self.agent_color:
            self._execute(analysis, current)
        else:
            self.sm.try_to(AppState.WATCHING, "aguardando próximo lance")

    # ====================================================== avaliação de lances
    def _reset_reviews(self) -> None:
        self.reviews = {}
        self._review_pending = set()
        self._pid_by_ply = {}
        self._latest_by_pid = {}

    def _analysis_at(self, ply: int) -> EngineAnalysis | None:
        final = self.analysis_history.get(ply)
        if final is not None:
            return final
        pid = self._pid_by_ply.get(ply)
        return self._latest_by_pid.get(pid) if pid else None

    def _resolve_reviews(self) -> None:
        """Avalia cada lance assim que houver análise suficiente de antes e depois dele."""
        board = self.tracker.board
        if board is None or not self._review_pending:
            return
        n = len(board.move_stack)
        for p in sorted(self._review_pending):
            if p < 1 or p > n:
                self._review_pending.discard(p)
                continue
            move = board.move_stack[p - 1]
            before = self._analysis_at(p - 1)
            after = self._analysis_at(p)
            game_over_now = p == n and board.is_game_over(claim_draw=True)
            in_multipv = before is not None and any(
                line.moves_uci and line.moves_uci[0] == move.uci() for line in before.lines
            )
            if not ((after is not None and after.complete) or game_over_now or p < n or in_multipv):
                continue  # aguarda a análise da posição resultante
            board_before = board.copy()
            for _ in range(n - (p - 1)):
                board_before.pop()
            review = review_move(board_before, move, p, before, after)
            self.reviews[p] = review
            self._review_pending.discard(p)
            self.events.on_move_review(review)

    # ======================================================== execução local
    def _arm_executor(self, armed: bool) -> None:
        guard = getattr(self.executor, "guard", None)
        if guard is None:
            return
        if armed:
            reset = getattr(self.executor, "reset_cancel", None)
            if reset:
                reset()
            guard.arm()
        else:
            guard.disarm()

    def _execute(
        self, analysis: EngineAnalysis, current: ChessPosition, chosen: chess.Move | None = None
    ) -> None:
        if self._pending is not None:
            return
        obs = self._last_obs
        move = chess.Move.from_uci(analysis.best_move_uci or "0000")
        policy = self.config.move_policy
        board = self.tracker.board
        if chosen is not None:
            move = chosen
            self.events.on_message("info", f"Agente executa a sua escolha: {chosen.uci()}")
        elif self.config.manual_choice:
            self._awaiting = (analysis, current)
            self.events.on_message("info", "Sua vez de escolher: clique em 'Jogar' num dos lances candidatos")
            return
        elif policy is not None and board is not None:
            choice = policy.choose(board, analysis)
            if choice is not None:
                move = choice.move
                self.events.on_message("info", f"Agente ({policy.strength.label}): {choice.describe(board)}")
        request = ExecutionRequest(
            move=move,
            position_id=current.position_id,
            fen=current.fen,
            observation_confidence=obs.confidence if obs is not None else 0.0,
            agent_color=self.agent_color,
        )
        if hasattr(self.executor, "metadata_verified"):
            self.executor.metadata_verified = current.metadata_verified
        self.sm.try_to(AppState.EXECUTING_LOCAL, f"executando {move.uci()}")
        t0 = time.perf_counter()
        latest = self.tracker.position()
        result = self.executor.execute(request, latest.position_id if latest else None)
        self.stats["execute"].add((time.perf_counter() - t0) * 1000)
        self.events.on_execution(result)
        if result.status == ExecutionStatus.EXECUTED:
            self._pending = _Pending(
                move, current.position_id, time.monotonic() + self.config.verify_timeout_s, t0
            )
            self.sm.try_to(AppState.VERIFYING, f"aguardando confirmação visual de {move.uci()}")
        elif result.status == ExecutionStatus.ALREADY_EXECUTED:
            self.sm.try_to(AppState.VERIFYING, "lance já executado; aguardando tela")
        else:
            self.incidents[f"execution_{result.status.value}"] += 1
            self.events.on_message("warning", f"Execução {result.status.value}: {'; '.join(result.reasons)}")
            self.sm.try_to(AppState.WATCHING, "execução bloqueada")

    def _verify_pending(self, ev: TrackerEvent) -> None:
        p = self._pending
        if p is None:
            return
        if ev.new_moves_uci and ev.new_moves_uci[0] == p.move.uci():
            self.verified_moves += 1
            self.events.on_message(
                "info",
                f"Lance {p.move.uci()} confirmado na tela em {(time.perf_counter() - p.t0) * 1000:.0f} ms",
            )
            self._pending = None
            return
        self.incidents["verification_mismatch"] += 1
        self._pending = None
        self._arm_executor(False)
        self.sm.try_to(AppState.ERROR, "transição inesperada após execução")
        self.events.on_message(
            "error", f"Esperado {p.move.uci()}, tela mostrou {ev.new_moves_uci}; autoplay desarmado"
        )

    def _check_verification_timeout(self) -> None:
        p = self._pending
        if p is not None and time.monotonic() > p.deadline:
            self.incidents["verification_timeout"] += 1
            self._pending = None
            self._arm_executor(False)
            self.sm.try_to(AppState.ERROR, "lance não confirmado visualmente")
            self.events.on_message(
                "error",
                f"Lance {p.move.uci()} não apareceu na tela em {self.config.verify_timeout_s:.0f}s; autoplay desarmado",
            )

    # ======================================================== utilidades
    def _fail(self, reason: str) -> None:
        self.incidents["fatal"] += 1
        self._arm_executor(False)
        self.sm.try_to(AppState.ERROR, reason)
        self.events.on_message("error", reason)

    def _on_state_change(self, old: AppState, new: AppState, reason: str) -> None:
        self.events.on_state(old, new, reason)

    def _record(self, frame: CapturedFrame) -> None:
        import cv2

        assert self.config.record_dir is not None
        self.config.record_dir.mkdir(parents=True, exist_ok=True)
        path = self.config.record_dir / f"frame_{frame.frame_id:07d}.png"
        cv2.imwrite(str(path), frame.rgb[:, :, ::-1])

    def metrics(self) -> MetricsSnapshot:
        cap = self.capture.get_metrics() if self.capture is not None else None
        res = self._resources.sample() if self._resources is not None else None
        return MetricsSnapshot(
            capture_fps=cap.fps if cap else 0.0,
            target_fps=cap.target_fps if cap else 0.0,
            capture_ms_p50=cap.capture_ms_p50 if cap else 0.0,
            capture_ms_p95=cap.capture_ms_p95 if cap else 0.0,
            frames_captured=cap.frames_captured if cap else 0,
            frames_dropped=cap.frames_dropped if cap else 0,
            recognitions=self.recognitions,
            recognition_ms_p50=self.stats["recognition"].percentile(50),
            recognition_ms_p95=self.stats["recognition"].percentile(95),
            inference_ms_p50=self.stats["inference"].percentile(50),
            reconcile_ms_p50=self.stats["reconcile"].percentile(50),
            engine_ms_p50=self.stats["engine"].percentile(50),
            decision_ms_p50=self.stats["decision"].percentile(50),
            cpu_percent=res.cpu_percent if res else 0.0,
            rss_mb=res.rss_mb if res else 0.0,
            backend=cap.backend if cap else "",
            errors=cap.errors if cap else 0,
            incidents=dict(self.incidents),
        )

    def _maybe_metrics(self) -> None:
        now = time.monotonic()
        if now - self._last_metrics >= 1.0:
            self._last_metrics = now
            try:
                self.events.on_metrics(self.metrics())
            except Exception:
                log.debug("métricas falharam", exc_info=True)

    @property
    def last_analysis(self) -> EngineAnalysis | None:
        return self._last_analysis

    @property
    def last_observation(self) -> BoardObservation | None:
        return self._last_obs
