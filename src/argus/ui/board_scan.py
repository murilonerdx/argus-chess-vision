"""Varredura da tela em thread (botão/atalho "Achar tabuleiro") e o modo vigia.

A varredura (``capture.board_finder.find_on_screen``) roda numa thread daemon e volta à UI
por sinal Qt. Os quadros capturados existem só em memória durante a varredura. Tabuleiros
sob as próprias janelas do ARGUS (Monitor, Laboratório, Planejador mostram tabuleiros) são
descartados.

Modo vigia (opt-in): com o Monitor ocioso, varre a tela a cada N s; um tabuleiro visto em
duas varreduras SEGUIDAS no mesmo lugar é selecionado e a observação começa. Quando a sessão
para, volta a vigiar — mas ignora o tabuleiro onde o usuário parou até ele sair daquele lugar
(senão a sessão recomeçaria sozinha logo depois de o usuário pará-la).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QTimer, Signal

from argus.capture.board_finder import ScreenBoard, find_on_screen
from argus.domain.types import Region

log = logging.getLogger(__name__)

ScanFn = Callable[[], list[ScreenBoard]]


def region_iou(a: Region, b: Region) -> float:
    if a.monitor_id != b.monitor_id:
        return 0.0
    iw = max(0, min(a.right, b.right) - max(a.left, b.left))
    ih = max(0, min(a.bottom, b.bottom) - max(a.top, b.top))
    inter = iw * ih
    union = a.width * a.height + b.width * b.height - inter
    return inter / union if union > 0 else 0.0


def covered_fraction(board: Region, cover: Region) -> float:
    """Fração da área de ``board`` coberta por ``cover`` (coordenadas físicas do desktop)."""
    iw = max(0, min(board.right, cover.right) - max(board.left, cover.left))
    ih = max(0, min(board.bottom, cover.bottom) - max(board.top, cover.top))
    return iw * ih / (board.width * board.height)


def same_place(board: Region, place: Region, min_iou: float = 0.85) -> bool:
    """O tabuleiro está nesse lugar? IoU alto, ou ``place`` (região com folga) o contém quase todo."""
    if region_iou(board, place) >= min_iou:
        return True
    return (
        board.monitor_id == place.monitor_id
        and covered_fraction(board, place) >= 0.9
        and board.width * board.height >= 0.5 * place.width * place.height
    )


def drop_covered(
    boards: Sequence[ScreenBoard], exclude: Sequence[Region], limit: float = 0.25
) -> list[ScreenBoard]:
    """Remove tabuleiros que estão sob janelas do próprio ARGUS (mais de ``limit`` da área)."""
    return [b for b in boards if all(covered_fraction(b.board, r) <= limit for r in exclude)]


@dataclass(frozen=True)
class ScanResult:
    boards: list[ScreenBoard]
    elapsed_s: float
    error: str = ""
    dropped_own: int = 0  # achados sob janelas do ARGUS (descartados)
    tag: str = ""


class BoardScanner(QObject):
    """Executa uma varredura por vez numa thread daemon; resultado em ``finished``."""

    finished = Signal(object)  # ScanResult

    def __init__(self, scan_fn: ScanFn | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.scan_fn: ScanFn = scan_fn or find_on_screen
        self._busy = threading.Event()

    @property
    def busy(self) -> bool:
        return self._busy.is_set()

    def scan(self, exclude: Sequence[Region] = (), tag: str = "") -> bool:
        """Dispara a varredura; ``False`` se já há uma em andamento."""
        if self._busy.is_set():
            return False
        self._busy.set()
        fn = self.scan_fn
        excl = list(exclude)

        def work() -> None:
            t0 = time.perf_counter()
            try:
                found = fn()
                kept = drop_covered(found, excl)
                res = ScanResult(kept, time.perf_counter() - t0, "", len(found) - len(kept), tag)
            except Exception as exc:
                log.exception("Varredura da tela falhou")
                res = ScanResult([], time.perf_counter() - t0, f"{type(exc).__name__}: {exc}", 0, tag)
            finally:
                self._busy.clear()
            self.finished.emit(res)

        threading.Thread(target=work, name="argus-board-scan", daemon=True).start()
        return True


@dataclass
class WatchLogic:
    """Decide quando o vigia seleciona um tabuleiro (sem Qt; testável)."""

    confirmations: int = 2
    same_iou: float = 0.85
    _last: ScreenBoard | None = None
    _count: int = 0
    _ignored: list[Region] = field(default_factory=list)

    def ignore(self, region: Region) -> None:
        """Ignora o tabuleiro nesse lugar até uma varredura não o ver mais lá."""
        self._ignored.append(region)
        self.reset()

    def reset(self) -> None:
        self._last = None
        self._count = 0

    @property
    def pending(self) -> bool:
        return self._last is not None

    def feed(self, boards: Sequence[ScreenBoard]) -> ScreenBoard | None:
        """Resultado de uma varredura -> tabuleiro a selecionar (ou ``None`` para continuar vigiando)."""
        self._ignored = [
            r for r in self._ignored if any(same_place(b.board, r, self.same_iou) for b in boards)
        ]
        fresh = [b for b in boards if not any(same_place(b.board, r, self.same_iou) for r in self._ignored)]
        if not fresh:
            self.reset()
            return None
        best = fresh[0]
        if self._last is not None and region_iou(best.board, self._last.board) >= self.same_iou:
            self._count += 1
        else:
            self._last, self._count = best, 1
        if self._count >= self.confirmations:
            self.reset()
            return best
        return None


class WatchMode(QObject):
    """Timer do vigia: varre só com o Monitor ocioso e emite ``boardFound`` após a confirmação."""

    boardFound = Signal(object)  # ScreenBoard
    status = Signal(str)

    def __init__(
        self,
        scanner: BoardScanner,
        is_busy: Callable[[], bool],
        exclude: Callable[[], list[Region]],
        interval_s: float = 3.0,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.scanner = scanner
        self.is_busy = is_busy  # True quando há sessão rodando (o Monitor não está ocioso)
        self.exclude = exclude
        self.logic = WatchLogic()
        self.enabled = False
        self.scans = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.set_interval(interval_s)
        scanner.finished.connect(self._on_result)

    def set_interval(self, seconds: float) -> None:
        self.timer.setInterval(max(500, round(float(seconds) * 1000)))

    def set_enabled(self, on: bool) -> None:
        if on == self.enabled:
            return
        self.enabled = on
        self.logic.reset()
        if on:
            self.timer.start()
            self.status.emit("Vigiando a tela…")
            self.tick()
        else:
            self.timer.stop()
            self.status.emit("")

    def ignore(self, region: Region) -> None:
        self.logic.ignore(region)

    def tick(self) -> None:
        if not self.enabled or self.scanner.busy:
            return
        if self.is_busy():
            self.logic.reset()
            self.status.emit("Vigia: observando — volto a vigiar quando a sessão parar")
            return
        self.scanner.scan(self.exclude(), tag="watch")

    def _on_result(self, res: object) -> None:
        if not isinstance(res, ScanResult) or res.tag != "watch" or not self.enabled:
            return
        self.scans += 1
        if self.is_busy():  # uma sessão começou durante a varredura
            return
        if res.error:
            self.status.emit(f"Vigia: falha ao capturar a tela ({res.error})")
            return
        pick = self.logic.feed(res.boards)
        if pick is not None:
            self.status.emit("Vigia: tabuleiro encontrado — iniciando a observação")
            self.boardFound.emit(pick)
        elif self.logic.pending:
            self.status.emit("Vigiando a tela… tabuleiro visto, confirmando")
        else:
            self.status.emit("Vigiando a tela…")
