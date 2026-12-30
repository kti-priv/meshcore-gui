"""Entry point: the `meshcore-gui` command or `python -m meshcore_gui`."""

import argparse
import logging
import sys

from PySide6.QtWidgets import QApplication

from .backend import MeshBackend
from .mainwindow import MainWindow
from .style import build_stylesheet

DEFAULT_ADDR = None  # no default target; pass --addr with your companion's BLE MAC
DEFAULT_PIN = "123456"


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="meshcore-gui",
        description="MeshCore companion desktop GUI (BLE)",
    )
    ap.add_argument("--addr", default=DEFAULT_ADDR, help="BLE MAC of the companion node")
    ap.add_argument("--pin", default=DEFAULT_PIN, help="BLE pairing PIN")
    ap.add_argument("--verbose", action="store_true", help="debug logging to stderr")
    args = ap.parse_args(argv)
    if not args.addr:
        ap.error("--addr is required: BLE MAC of your companion node")

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )

    app = QApplication(sys.argv)
    app.setApplicationName("MeshCore GUI")
    app.setStyleSheet(build_stylesheet())

    backend = MeshBackend(args.addr, args.pin)
    backend.start()
    window = MainWindow(backend)
    window.show()
    window.connect_device()

    code = app.exec()
    backend.shutdown()
    return code


if __name__ == "__main__":
    raise SystemExit(main())