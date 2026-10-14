"""E2E em display real (Xvfb/Windows) do modo treinador: escolhe "Eu jogo de: Brancas", seleciona a
região ARRASTANDO o mouse no overlay sobre uma janela "externa" com um tabuleiro, inicia a
observação (MSS/DXcam) e confere: só aquele retângulo é capturado; o painel diz "SUA VEZ — jogue …"
na minha vez e "Vez do adversário" na dele; cada lance feito na janela externa é detectado e
avaliado. Modo somente análise (nenhum clique é executado).

Uso: xvfb-run -a -s "-screen 0 2400x1100x24" python tests/e2e/gui_observe_region.py
"""

from __future__ import annotations

import json
import sys

import chess
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel


def main() -> int:
    app = QApplication(sys.argv[:1])
    from argus.bootstrap import Services
    from argus.sandbox.render import render_board_rgb
    from argus.ui.components.common import rgb_to_qimage
    from argus.ui.main_window import MainWindow

    board = chess.Board()
    ext = QLabel()
    ext.setWindowTitle("Tabuleiro externo de teste")
    ext.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)

    def paint() -> None:
        last = board.peek() if board.move_stack else None
        hl = (last.from_square, last.to_square) if last else ()
        ext.setPixmap(
            QPixmap.fromImage(rgb_to_qimage(render_board_rgb(board, 400, theme="blue", highlights=hl)))
        )

    paint()
    ext.move(1500, 150)
    ext.show()
    services = Services()
    services.settings.capture_backend = "auto"
    services.settings.stable_frames = 2
    win = MainWindow(services)
    win.resize(860, 700)
    win.move(0, 0)
    win.show()
    win.goto("monitor")
    win.monitor.my_color_cb.setCurrentIndex(0)  # "Eu jogo de: Brancas"
    win.monitor.my_bottom_cb.setChecked(True)
    result: dict = {"messages": [], "coach": []}

    def snap_coach(tag: str) -> None:
        result["coach"].append(f"{tag}: {win.monitor.coach_head.text()} | {win.monitor.coach_detail.text()}")

    win.sessions.bridge.message.connect(lambda lvl, t: result["messages"].append(f"[{lvl}] {t}"))
    frames: list = []
    win.sessions.bridge.frame.connect(frames.append)

    def select() -> None:
        win.select_region()
        ov = win._overlay
        assert ov is not None
        target = next(o for o in ov._overlays if o.geometry().contains(QPoint(1500, 150)))
        g = target.geometry()
        a = QPoint(1500 - g.x() - 12, 150 - g.y() - 12)
        b = QPoint(1500 + 400 - g.x() + 12, 150 + 400 - g.y() + 12)
        QTest.mousePress(target, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, a)
        for i in range(1, 11):
            QTest.mouseMove(target, a + (b - a) * (i / 10))
        QTest.mouseRelease(target, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, b)
        # Confirma pelo BOTÃO (sem teclado); a análise inicia sozinha ao confirmar.
        assert target.confirm_btn.isVisible(), "botão Confirmar não apareceu"
        QTest.mouseClick(target.confirm_btn, Qt.MouseButton.LeftButton)
        r = win.monitor.region
        result["region"] = None if r is None else [r.left, r.top, r.width, r.height, r.monitor_id]
        result["auto_started"] = win.sessions.running

    def play(san: str) -> None:
        snap_coach(f"antes de {san}")
        board.push_san(san)
        paint()
        result.setdefault("external_moves", []).append(san)

    def finish() -> None:
        if frames and len(sys.argv) > 1:
            import cv2

            cv2.imwrite(sys.argv[1], frames[-1].rgb[:, :, ::-1])
            print("means", [round(float(f.rgb.mean()), 1) for f in frames[::10]])
            print(
                "tops", [w.objectName() or type(w).__name__ for w in app.topLevelWidgets() if w.isVisible()]
            )
        snap_coach("final")
        result["reviews"] = [win.monitor.reviews.item(i).text() for i in range(win.monitor.reviews.count())]
        if len(sys.argv) > 2:
            win.grab().save(sys.argv[2])
        ctrl = win.sessions.controller
        tracked = ctrl.tracker.board if ctrl else None
        result.update(
            tracked_moves=[m.uci() for m in tracked.move_stack] if tracked else None,
            last_analysis_best=ctrl.last_analysis.best_move_uci if ctrl and ctrl.last_analysis else None,
            last_analysis_fen=ctrl.last_analysis.fen if ctrl and ctrl.last_analysis else None,
            frame_shapes=sorted({tuple(f.rgb.shape) for f in frames}),
            backend=frames[-1].backend if frames else None,
            metrics={k: v for k, v in (ctrl.metrics().__dict__.items() if ctrl else {}) if k != "incidents"},
            incidents=dict(ctrl.incidents) if ctrl else {},
        )
        win.emergency_stop()
        result["state_after_stop"] = str(ctrl.state) if ctrl else None
        win.close()
        ext.close()
        app.quit()

    QTimer.singleShot(1000, select)
    QTimer.singleShot(6000, lambda: play("e4"))
    QTimer.singleShot(9000, lambda: play("e5"))
    QTimer.singleShot(12000, finish)
    app.exec()
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    r = result.get("region") or [0, 0, 0, 0]
    coach = result.get("coach", [])
    ok = (
        result.get("tracked_moves") == ["e2e4", "e7e5"]
        and result.get("frame_shapes") == [(r[3], r[2], 3)]
        and result.get("last_analysis_fen", "").startswith("rnbqkbnr/pppp1ppp/8/4p3/4P3")
        and result.get("state_after_stop") == "stopped"
        and result.get("auto_started") is True
        and len(coach) == 3
        and "SUA VEZ — jogue" in coach[0]  # posição inicial, eu sou as Brancas
        and "Vez do adversário" in coach[1]  # depois do meu e4
        and "SUA VEZ — jogue" in coach[2]  # depois do e5 do adversário
        and len(result.get("reviews", [])) == 2
    )
    print("RESULTADO:", "OK" if ok else "FALHOU")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
