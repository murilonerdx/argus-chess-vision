"""E2E em display real (X11/Xvfb ou Windows): abre a GUI, ativa o agente no laboratório com
CAPTURA DE TELA (MSS/DXcam) da região do tabuleiro e deixa jogar até o fim da partida.

Uso: python tests/e2e/gui_sandbox_screen_capture.py [--max-seconds 240] [--shots DIR]
Saída: JSON com resultado; código 0 se a partida terminou sem lances ilegais/erros de verificação.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-seconds", type=float, default=240)
    ap.add_argument("--shots", default="")
    ap.add_argument("--source", type=int, default=0, help="0 = captura de tela, 1 = renderização interna")
    ap.add_argument("--move-window", action="store_true", help="move a janela no meio da partida")
    args = ap.parse_args()

    from argus.bootstrap import Services
    from argus.ui.main_window import MainWindow

    t0 = time.monotonic()
    app = QApplication(sys.argv[:1])
    services = Services()
    services.settings.capture_backend = "auto"
    services.settings.target_fps = 20
    services.settings.stable_frames = 2
    services.settings.sandbox_opponent_time_s = 0.02
    services.settings.record_frames = bool(args.shots)  # frames estáveis gravados para diagnóstico
    win = MainWindow(services)
    messages: list[str] = []
    win.sessions.bridge.message.connect(
        lambda lvl, txt: messages.append(f"{time.monotonic() - t0:6.1f}s [{lvl}] {txt}")
    )
    win.resize(1280, 860)
    win.show()
    win.goto("sandbox")
    page = win.sandbox
    page.source.setCurrentIndex(args.source)
    page.opp_time.setValue(0.02)
    page.skill.setValue(2)
    result: dict = {}
    shots_taken = {"n": 0}

    def start() -> None:
        result["agent_start_at_s"] = round(time.monotonic() - t0, 2)
        page.start_agent()
        result["agent_started_after_s"] = round(time.monotonic() - t0, 2)
        result["source"] = page.agent_msg.text()

    def tick() -> None:
        el = time.monotonic() - t0
        ctrl = win.sessions.controller
        if args.shots and shots_taken["n"] < 3 and el > 6 + 10 * shots_taken["n"]:
            # Nunca trocar de página durante o jogo: esconderia o tabuleiro observado.
            win.grab().save(f"{args.shots}/gui_sandbox_{shots_taken['n']}.png")
            win.stack.widget(1).grab().save(f"{args.shots}/gui_monitor_{shots_taken['n']}.png")
            shots_taken["n"] += 1
        if args.move_window and not result.get("moved") and page.game.stats.agent_moves >= 4:
            result["moved"] = True
            win.move(win.x() + 140, win.y() + 60)  # a região de captura deve seguir o tabuleiro
            result["moved_at_ply"] = len(page.game.board.move_stack)
        over = page.game.stats.games_finished >= 1
        if over or el > args.max_seconds:
            board, _, _ = page.game.snapshot()
            hist = page.game.history
            result.update(
                finished=over,
                elapsed_s=round(el, 1),
                result=hist[0].headers["Result"] if hist else board.result(claim_draw=True),
                plies=len(hist[0].end().board().move_stack) if hist else len(board.move_stack),
                agent_moves=page.game.stats.agent_moves,
                rejected_actions=page.game.stats.rejected_actions,
                verified_moves=ctrl.verified_moves if ctrl else 0,
                incidents=dict(ctrl.incidents) if ctrl else {},
                capture_backend=ctrl.capture.name if ctrl and ctrl.capture else None,
                final_region=str(ctrl.capture.region) if ctrl and ctrl.capture else None,
                metrics=ctrl.metrics().__dict__ if ctrl else {},
                pgn=str(hist[0]) if hist else "",
                messages=messages[-40:],
                tracked_fen=(ctrl.tracker.board.fen() if ctrl and ctrl.tracker.board else None),
                screen_fen=board.fen(),
                session_id=win.sessions.session_id,
            )
            if args.shots:
                win.stack.widget(1).grab().save(f"{args.shots}/gui_monitor_final.png")
                win.grab().save(f"{args.shots}/gui_sandbox_final.png")
            win.emergency_stop()
            result["stopped_state"] = str(ctrl.state) if ctrl else None
            win.close()
            app.quit()

    QTimer.singleShot(1500, start)
    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(250)
    app.exec()
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    ok = (
        result.get("finished")
        and result.get("rejected_actions") == 0
        and not result.get("incidents", {}).get("verification_mismatch")
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
