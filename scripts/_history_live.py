#!/usr/bin/env python3
"""Throwaway: live connect/reconnect check for persisted chat history.

Seeds marker rows into the real history DB, connects the GUI backend to the
T-Beam companion, waits a window for live inbound traffic, then disconnects
and reconnects with a fresh backend instance (simulating a GUI restart) and
asserts the markers come back. Marker rows are removed afterwards; genuine
inbound traffic stays persisted (that is the feature under test).
"""
import os
import sqlite3
import sys
import time
from contextlib import closing

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication

from meshcore_gui.backend import MeshBackend
from meshcore_gui.history import MessageHistory

ADDR = "AA:BB:CC:DD:EE:FF"  # placeholder — set to your companion's MAC
PIN = "123456"
SEED = "live-seed"
SEED_PREFIX = "e5f7a9"       # must not collide with a real contact prefix
INBOUND_WINDOW_SECS = 90


def log(msg):
    print(f"[live {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def pump(secs):
    deadline = time.monotonic() + secs
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.05)


def connect_and_collect(backend, timeout_s):
    state = {"connected": False, "history": {}, "msgs": []}
    backend.connection_changed.connect(
        lambda ok: state.__setitem__("connected", ok))
    backend.history_loaded.connect(
        lambda d: state.__setitem__("history", d))
    backend.contact_message.connect(
        lambda m: state["msgs"].append(("dm", m)))
    backend.channel_message.connect(
        lambda m: state["msgs"].append(("chan", m)))
    backend.connect_device()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and not state["connected"]:
        app.processEvents()
        time.sleep(0.05)
    if state["connected"]:
        # _bootstrap() (and its history emit) runs after connection_changed
        settle = time.monotonic() + 10
        while time.monotonic() < settle and not state["history"]:
            app.processEvents()
            time.sleep(0.05)
    return state


app = QApplication(sys.argv)
history = MessageHistory()

# ---- phase 0: seed marker rows ------------------------------------------
with closing(sqlite3.connect(history.path)) as cx:
    cx.execute("DELETE FROM messages WHERE text LIKE ?", (f"{SEED}%",))
    cx.commit()
now = int(time.time())
history.add(f"dm:{SEED_PREFIX}", "in", now - 7200, f"{SEED} old dm",
            snr=-9.0, rssi=-101)
history.add(f"dm:{SEED_PREFIX}", "out", now - 7100, f"{SEED} old reply",
            status="sent")
assert len(history.load().get(f"dm:{SEED_PREFIX}", [])) == 2
log(f"seeded 2 marker rows into {history.path}")

# ---- phase 1: connect and check bootstrap history -----------------------
b1 = MeshBackend(ADDR, PIN)
b1.start()
st1 = connect_and_collect(b1, 30)
if not st1["connected"]:
    log("connect #1 failed — phone app connected, or zombie ACL link "
        "(fix: bluetoothctl disconnect %s)" % ADDR)
    b1.shutdown()
    raise SystemExit(1)
seeded_msgs = st1["history"].get(f"dm:{SEED_PREFIX}", [])
assert len(seeded_msgs) == 2, st1["history"]
log("connect #1 ok; bootstrap history: "
    + str({k: len(v) for k, v in st1["history"].items()}))

# ---- phase 2: inbound window, every live message must land in the DB ----
pump(INBOUND_WINDOW_SECS)
inbound = st1["msgs"]
log(f"inbound during {INBOUND_WINDOW_SECS}s window: {len(inbound)}")
data = history.load()
for kind, m in inbound:
    key = (f"dm:{str(m.get('pubkey_prefix', ''))[:6]}" if kind == "dm"
           else f"chan:{m.get('channel_idx')}")
    log(f"  {kind} {key}: {m.get('text', '')!r}")
    assert any(mm["text"] == m.get("text", "") for mm in data.get(key, [])), \
        f"{key} not persisted: {m}"
log("all inbound messages persisted")

# ---- phase 3: disconnect -------------------------------------------------
b1.disconnect_device()
deadline = time.monotonic() + 15
while time.monotonic() < deadline and st1["connected"]:
    app.processEvents()
    time.sleep(0.05)
b1.shutdown()
log("disconnected")

# ---- phase 4: reconnect with a fresh backend (= GUI restart) ------------
b2 = MeshBackend(ADDR, PIN)
b2.start()
st2 = connect_and_collect(b2, 30)
if not st2["connected"]:
    log("connect #2 failed")
    b2.shutdown()
    raise SystemExit(1)
seeded_msgs = st2["history"].get(f"dm:{SEED_PREFIX}", [])
assert len(seeded_msgs) == 2, st2["history"]
log("reconnect ok; markers survived restart: "
    + str([m["text"] for m in seeded_msgs]))
b2.shutdown()

# ---- phase 5: remove markers, keep genuine traffic ----------------------
with closing(sqlite3.connect(history.path)) as cx:
    cx.execute("DELETE FROM messages WHERE text LIKE ?", (f"{SEED}%",))
    cx.commit()
data = history.load()
assert all(SEED not in mm["text"] for v in data.values() for mm in v)
log("marker rows removed; remaining threads: "
    + str({k: len(v) for k, v in data.items()} or "none"))
log("live history check OK")