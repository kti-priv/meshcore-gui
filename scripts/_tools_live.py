#!/usr/bin/env python3
"""Throwaway: on-air dry run of the Tools-page probe/CLI backend paths.

Connects to the live companion, picks the freshest repeater contact and
exercises: discover ping -> status request -> local CLI -> remote CLI.
"""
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
repeater_key = None
probe_done = 0
cli_step = 0


def log(msg):
    print(f"[live {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def finish(reason):
    log(f"done: {reason}")
    backend.shutdown()
    app.quit()


def step2():
    log("probe: status request")
    backend.run_probe(repeater_key, "status")


def step3():
    log("cli: local 'help'")
    backend.run_local_cli("help")


def step4():
    log("cli: remote 'help' to repeater (admin-gated)")
    backend.send_remote_cli(repeater_key, "help")


def on_connected(connected):
    global linked
    linked = connected
    if connected:
        log("linked; waiting for contacts")
    else:
        finish("link down")


def on_contacts(contacts):
    global repeater_key
    best = None
    for key, c in contacts.items():
        if c.get("type") != 2:
            continue
        la = c.get("last_advert") or 0
        if best is None or la > (best[1] or 0):
            best = (key, la, c.get("adv_name"))
    if best is None:
        finish("no repeater contacts")
    repeater_key, la, name = best
    log(f"contacts loaded ({len(contacts)}); freshest repeater: {name} "
        f"({repeater_key[:12]}…, last_advert {la})")
    QTimer.singleShot(500, step1)


def step1():
    log("probe: discover ping")
    backend.run_probe(repeater_key, "discover")


def on_probe_result(res):
    global probe_done
    log(f"probe result #{probe_done + 1}: {res}")
    probe_done += 1
    nxt = {1: step2, 2: step3}.get(probe_done)
    if nxt is not None:
        QTimer.singleShot(800, nxt)


def on_cli_output(entry):
    global cli_step
    kind = entry.get("kind")
    log(f"cli[{cli_step}] {entry.get('target')} {kind}: "
        f"{str(entry.get('text'))[:300]}")
    if kind == "cmd":
        return
    if cli_step == 0:
        cli_step = 1
        QTimer.singleShot(800, step4)
    elif cli_step == 1:
        cli_step = 2
        QTimer.singleShot(500, lambda: finish("remote cli round done"))


backend.connection_changed.connect(on_connected)
backend.contacts_loaded.connect(on_contacts)
backend.probe_result.connect(on_probe_result)
backend.cli_output.connect(on_cli_output)

QTimer.singleShot(30000, lambda: None if linked else finish("connect timeout"))
QTimer.singleShot(180000, lambda: finish("overall deadline"))

backend.start()
backend.connect_device()
sys.exit(app.exec())