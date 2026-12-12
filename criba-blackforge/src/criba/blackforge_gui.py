"""Punto de entrada de la aplicación de escritorio BLACKFORGE.

Entrada ligera al mismo motor que CRIBA (mandato §5): no tiene estado ni
lógica propios; solo construye ``BlackforgeWindow``. Las rutas de
arranque que lo referencian son ``python -m criba.blackforge_gui``
(``app_bridge.resolve_blackforge_launch`` en desarrollo) y el punto de
entrada de PyInstaller ``scripts/blackforge_entry_gui.py``.
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Any


def run(database: Any = None, query: str = "") -> int:
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print(
            "PySide6 no está instalado. Ejecute 'uv sync --extra gui --locked' "
            "para usar 'criba blackforge-gui'.",
            file=sys.stderr,
        )
        return 2

    from .ui.blackforge_window import BlackforgeWindow

    app = QApplication.instance() or QApplication(sys.argv)
    window = BlackforgeWindow(database, query=query)
    window.show()
    smoke_exit_ms = os.environ.get("CRIBA_SMOKE_EXIT_MS")
    if smoke_exit_ms:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(max(0, int(smoke_exit_ms)), window.close)
    return app.exec()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BLACKFORGE desktop")
    parser.add_argument("--query", default="", help="Contexto recibido de CRIBA")
    parser.add_argument("--database", default=None, help="Base compartida con CRIBA")
    args = parser.parse_args(argv)
    if len(args.query) > 20_000:
        parser.error("--query supera 20000 caracteres")
    if args.database is not None:
        return run(database=args.database, query=args.query)
    return run(query=args.query)


if __name__ == "__main__":
    raise SystemExit(main())
