"""Ponto de entrada: ``argus`` (ou ``python -m argus``)."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from argus import __version__


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="argus", description="ARGUS Chess Vision")
    ap.add_argument("--version", action="version", version=f"ARGUS Chess Vision {__version__}")
    ap.add_argument("--page", default="home", help="página inicial (home, monitor, sandbox, vision, ...)")
    ap.add_argument("--screenshot", help="renderiza a janela em PNG e sai (diagnóstico/documentação)")
    ap.add_argument("--smoke-test", action="store_true", help="abre a janela, verifica componentes e sai")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args(argv)

    from argus.capture.monitors import ensure_dpi_awareness
    from argus.observability.logger import setup_logging

    log_path = setup_logging(logging.DEBUG if args.debug else logging.INFO)
    ensure_dpi_awareness()  # Qt 6 já é per-monitor v2; garante o mesmo para captura

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    assert isinstance(app, QApplication)
    app.setApplicationName("ARGUS Chess Vision")
    app.setApplicationVersion(__version__)

    from argus.bootstrap import Services
    from argus.ui.main_window import MainWindow

    services = Services()
    win = MainWindow(services)
    win.goto(args.page)
    win.show()
    logging.getLogger(__name__).info("ARGUS %s iniciado; log em %s", __version__, log_path)

    if args.smoke_test or args.screenshot:

        def finish() -> None:
            if args.screenshot:
                win.grab().save(args.screenshot)
            for h in services.health():
                print(f"[{'OK' if h.ok else '!!'}] {h.component}: {h.detail}")
            win.close()
            app.quit()

        QTimer.singleShot(int(os.environ.get("ARGUS_SMOKE_DELAY_MS", "800")), finish)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
