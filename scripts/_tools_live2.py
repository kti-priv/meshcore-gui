#!/usr/bin/env python3
"""Throwaway: on-air check of the DM+ACK probe and remote CLI against the
operator's repeater (first type-2 contact)."""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from meshcore_gui.main import DEFAULT_PIN
from meshcore_gui.backend import MeshBackend
from meshcore_gui.mainwindow import MainWindow
from meshcore_gui.style import build_stylesheet

ADDR = "AA:BB:CC:DD:EE:FF"  # placeholder — set to your companion's MAC

app = QApplication(sys.argv)
app.setStyleSheet(build_stylesheet())
backend = MeshBackend(ADDR, DEFAULT_PIN)
window = MainWindow(backend)

linked = False
target = None
cli_seen = False


def log(msg):
    print(f"[live2 {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def finish(reason):
    log(f"done: {reason}")
    backend.shutdown()
    app.quit()


def on_connected(connected):
    global linked
    linked = connected
    if connected:
        log("linked; waiting for contacts")
    else:
        finish("link down")


def on_contacts(contacts):
    global target
    for key, c in contacts.items():
        if c.get("type") == 2:
            target = key
            log(f"target repeater: {c.get('adv_name')} ({key[:12]}…, "
                f"type {c.get('type')})")
            QTimer.singleShot(500, step1)
            return
    finish("no repeater (type 2) contact in contacts")


def step1():
    log("probe: DM + ACK to own repeater (admin-ACK expected)")
    backend.run_probe(target, "dm_ack")


def on_probe_result(res):
    log(f"dm_ack probe result: {res}")
    QTimer.singleShot(800, step2)


def step2():
    log("cli: remote 'get name' to own repeater")
    backend.send_remote_cli(target, "get name")


def on_cli_output(entry):
    global cli_seen
    kind = entry.get("kind")
    log(f"cli {entry.get('target')} {kind}: {str(entry.get('text'))[:300]}")
    if kind == "cmd":
        return
    cli_seen = True
    QTimer.singleShot(500, lambda: finish("round done"))


backend.connection_changed.connect(on_connected)
backend.contacts_loaded.connect(on_contacts)
backend.probe_result.connect(on_probe_result)
backend.cli_output.connect(on_cli_output)

QTimer.singleShot(30000, lambda: None if linked else finish("connect timeout"))
QTimer.singleShot(120000, lambda: finish("overall deadline"))

backend.start()
backend.connect_device()
sys.exit(app.exec())