#!/usr/bin/env python3
"""Throwaway: offscreen smoke test for the Tools page (fake backend signals)."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication

from meshcore_gui.backend import MeshBackend
from meshcore_gui.mainwindow import MainWindow
from meshcore_gui.style import build_stylesheet

app = QApplication(sys.argv)
app.setStyleSheet(build_stylesheet())

backend = MeshBackend("00:00:00:00:00:00", "000000")  # never started
window = MainWindow(backend)
window.show()

contacts = {
    "a1" * 32: {"public_key": "a1" * 32, "adv_name": "Test Repeater",
                "type": 2, "last_advert": 0},
    "b2" * 32: {"public_key": "b2" * 32, "adv_name": "Test Chat",
                "type": 1, "last_advert": 0},
    "c3" * 32: {"public_key": "c3" * 32, "adv_name": "Test Room",
                "type": 3, "last_advert": 0},
}
backend.contacts_loaded.emit(contacts)
backend.connection_changed.emit(True)

backend.probe_progress.emit("node-discover ping to Test Repeater ...")
backend.probe_result.emit({
    "kind": "discover", "target": "Test Repeater", "ok": True,
    "detail": "responded — inbound SNR -7.5 dB", "target_snr": -7.5,
    "others": [{"name": "Distant Repeater", "snr": -14.0},
               {"name": "UnknownNode", "snr": None}]})
backend.probe_result.emit({
    "kind": "dm_ack", "target": "Test Chat", "ok": False,
    "detail": "no ACK within timeout"})
backend.probe_result.emit({
    "kind": "status", "target": "Test Repeater", "ok": True,
    "status": {"bat": 4050, "uptime": 7200, "noise_floor": -108,
               "last_rssi": -95, "last_snr": 8.5, "nb_recv": 10,
               "nb_sent": 3, "recv_flood": 5, "recv_direct": 2,
               "tx_queue_len": 0, "recv_errors": 0}})

backend.cli_output.emit({"ts": 0, "target": "local", "kind": "cmd",
                         "text": "help"})
backend.cli_output.emit({"ts": 0, "target": "local", "kind": "reply",
                         "text": "line one\nline two\n  indented"})
backend.cli_output.emit({"ts": 0, "target": "Test Repeater", "kind": "cmd",
                         "text": "stats"})
backend.cli_output.emit({"ts": 0, "target": "Test Repeater", "kind": "system",
                         "text": "no reply — nodes only answer CLI commands "
                                 "from their admin list, if they have one"})

# not-connected error paths
backend.connection_changed.emit(False)
backend.run_probe("ff" * 32, "auto")
backend.run_local_cli("version")

window.sidebar.page_selected.emit(3)  # Tools

tp = window.tools_page
checks = {
    "ping combo entries": tp.ping_combo.count(),
    "cli combo entries": tp.cli_combo.count(),
    "probe results rendered": tp._probe_result_box.count(),
    "cli lines": len(tp.cli_view.toPlainText().splitlines()),
    "progress": tp.ping_progress.text(),
}
print(checks)

assert checks["ping combo entries"] == 3, checks
assert checks["cli combo entries"] == 4, checks  # Local node + 3 contacts
assert checks["probe results rendered"] >= 5, checks  # last result: status grid
assert checks["cli lines"] >= 5, checks
assert "not connected" in tp.cli_view.toPlainText()

window.grab().save(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "_tools_smoke.png"))
print("smoke OK — screenshot saved")