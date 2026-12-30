#!/usr/bin/env python3
"""Throwaway: offscreen smoke test for unread badges + persisted history."""
import os
import sqlite3
import sys
import tempfile
import time
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from meshcore.events import EventType
from meshcore_gui.backend import MeshBackend
from meshcore_gui.history import MessageHistory
from meshcore_gui.mainwindow import MainWindow
from meshcore_gui.style import build_stylesheet

# ---- DB layer ----------------------------------------------------------
now = int(time.time())
with tempfile.TemporaryDirectory() as td:
    h = MessageHistory(os.path.join(td, "h.db"))
    h.add("chan:3", "in", now - 10, "old ping", snr=-7.5, rssi=-90,
          sender="Alice")
    h.add("chan:3", "out", now - 5, "pong", status="sent")
    h.mark_delivered()
    data = h.load()
    assert list(data) == ["chan:3"], data
    assert data["chan:3"][0]["status"] is None
    assert data["chan:3"][0]["sender"] == "Alice", data["chan:3"][0]
    assert data["chan:3"][1]["status"] == "delivered", data["chan:3"][1]
    for i in range(2100):
        h.add("chan:9", "in", 200 + i, f"m{i}")
    d9 = h.load(limit_per_chat=5000)["chan:9"]
    assert len(d9) == 2000, len(d9)
    assert d9[0]["text"] == "m100" and d9[-1]["text"] == "m2099"
    assert h.load(limit_per_chat=1)["chan:9"][0]["text"] == "m2099"
print("history db OK")

# ---- schema migration (old DB without the sender column) ----------------
with tempfile.TemporaryDirectory() as td:
    p = os.path.join(td, "old.db")
    cx = sqlite3.connect(p)
    cx.executescript(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " chat_key TEXT NOT NULL, dir TEXT NOT NULL, ts INTEGER NOT NULL,"
        " text TEXT NOT NULL, snr REAL, rssi INTEGER, status TEXT);")
    cx.execute("INSERT INTO messages (chat_key, dir, ts, text)"
               " VALUES ('chan:1', 'in', 1, 'pre-migration')")
    cx.commit()
    cx.close()
    h2 = MessageHistory(p)
    h2.add("chan:1", "in", 2, "post", sender="Bob")
    d = h2.load()["chan:1"]
    assert [m["text"] for m in d] == ["pre-migration", "post"], d
    assert d[0]["sender"] is None and d[1]["sender"] == "Bob", d
print("history migration OK")

# ---- backend wiring (no RF) ---------------------------------------------
with tempfile.TemporaryDirectory() as td:
    b2 = MeshBackend("00:00:00:00:00:00", "000000")
    b2._history = MessageHistory(os.path.join(td, "b.db"))
    got = {}
    b2.history_loaded.connect(lambda d: got.update(d))
    b2._on_contact_message(types.SimpleNamespace(payload={
        "pubkey_prefix": "a" * 12, "text": "hi", "sender_timestamp": now,
        "SNR": -5.0, "RSSI": -80}))
    b2._on_channel_message(types.SimpleNamespace(payload={
        "channel_idx": 3, "text": "chan hi", "sender_timestamp": now + 1}))
    b2._history_add("dm:aaaaaa", "out", now + 2, "reply", status="sent")
    data = b2._history.load()
    assert [m["text"] for m in data["dm:aaaaaa"]] == ["hi", "reply"], data
    assert data["dm:aaaaaa"][0]["snr"] == -5.0, data["dm:aaaaaa"][0]
    assert [m["text"] for m in data["chan:3"]] == ["chan hi"], data
    b2._history_mark_delivered()
    assert b2._history.load()["dm:aaaaaa"][1]["status"] == "delivered"
    b2._load_history()
    assert set(got) == {"dm:aaaaaa", "chan:3"}, got
    # a received echo of our own send enriches that bubble instead of
    # becoming a duplicate incoming message
    echoed_in = []
    echo_got = {}
    b2.channel_message.connect(lambda d: echoed_in.append(d))
    b2.channel_echo.connect(lambda d: echo_got.update(d))
    b2._channel_names[3] = "test-chan"
    b2._channel_idx_by_name["test-chan"] = 3
    b2._remember_pending_echo("chan:3", "chan hi")
    b2._on_channel_message(types.SimpleNamespace(payload={
        "channel_idx": 3, "text": "chan hi", "sender_timestamp": now + 1,
        "SNR": -6.5, "RSSI": -88, "path": "a1b2c3d4e5f6",
        "path_hash_mode": 2}))
    assert not echoed_in, echoed_in
    assert echo_got.get("key") == "chan:3", echo_got
    assert echo_got["echoes"][0] == {"snr": -6.5, "rssi": -88,
                                     "path": "a1b2c3→d4e5f6"}, echo_got
    assert [m["text"] for m in b2._history.load()["chan:3"]] == ["chan hi"]
    # echoes actually arrive via the RF log (0x88): the firmware marks its
    # own TX packets seen, dropping retransmissions before CHANNEL_MSG_RECV
    b2._remember_pending_echo("chan:3", "log hi")
    # newer firmware prepends the sender name to the post text
    b2._on_rx_log_data(types.SimpleNamespace(payload={
        "message": "Mobu_c3b8: log hi", "chan_name": "test-chan",
        "snr": -6.5, "rssi": -88, "path": "a1b2c3d4e5f6",
        "path_hash_size": 3}))
    assert echo_got.get("key") == "chan:3", echo_got
    assert echo_got["text"] == "log hi", echo_got  # sent text, not prefixed
    assert echo_got["echoes"][0]["snr"] == -6.5, echo_got
    # a further retransmission of the same send counts as another echo
    b2._on_rx_log_data(types.SimpleNamespace(payload={
        "message": "log hi", "chan_name": "test-chan", "snr": -9.5,
        "rssi": -95, "path": "ff00ff", "path_hash_size": 3}))
    assert len(echo_got["echoes"]) == 2, echo_got
    # log frames without decrypted channel text are ignored
    b2._on_rx_log_data(types.SimpleNamespace(payload={"rssi": -60}))
    assert len(echo_got["echoes"]) == 2, echo_got
    # the RF log also feeds the diagnostics packet log
    log_entry = b2._packet_event_entry(types.SimpleNamespace(
        type=EventType.RX_LOG_DATA,
        payload={"message": "log hi", "chan_name": "test-chan",
                 "snr": -6.5, "rssi": -88, "path_len": 2,
                 "payload_typename": "GROUP"}))
    assert log_entry and log_entry["kind"] == "RX log", log_entry
    assert "test-chan" in log_entry["text"], log_entry
    assert "SNR -6.5" in log_entry["text"], log_entry
    assert "-88 dBm" in log_entry["text"], log_entry
    # an unwritable store must degrade, never raise
    b2._history = MessageHistory("/proc/no-such-dir/h.db")
    b2._history_add("dm:x", "in", now, "x")
print("backend persistence OK")

# ---- UI layer -----------------------------------------------------------
app = QApplication(sys.argv)
app.setStyleSheet(build_stylesheet())

backend = MeshBackend("00:00:00:00:00:00", "000000")  # never started
window = MainWindow(backend)
window.show()
page = window.chat_page

backend.channels_loaded.emit([
    {"channel_idx": 0, "channel_name": "public"},
    {"channel_idx": 3, "channel_name": "test-chan"},
])
backend.contacts_loaded.emit({
    "aa" * 32: {"public_key": "aa" * 32, "adv_name": "Alpha Chat", "type": 1,
                "last_advert": now - 150},
    "bb" * 32: {"public_key": "bb" * 32, "adv_name": "Beta Rpt", "type": 2,
                "last_advert": now},
})
assert page.dm_list.count() == 1  # repeater contacts are not offered as DMs

# two DMs arrive while nothing is open -> badge on the thread
backend.contact_message.emit({"pubkey_prefix": "a" * 12, "text": "hi",
                              "sender_timestamp": now})
backend.contact_message.emit({"pubkey_prefix": "a" * 12, "text": "again",
                              "sender_timestamp": now + 1})
item = page._find_item(page.dm_list, "dm:aaaaaa")
assert item is not None, [page.dm_list.item(i).text()
                          for i in range(page.dm_list.count())]
assert "2 new" in item.text(), item.text()
assert item.font().bold()
assert "heard 2m" in item.text(), item.text()

# open the thread -> badge clears; further messages don't re-badge it
page.open_chat("dm:aaaaaa")
assert "new" not in item.text(), item.text()
assert not item.font().bold()
backend.contact_message.emit({"pubkey_prefix": "a" * 12, "text": "live",
                              "sender_timestamp": now + 2})
assert page.chats["dm:aaaaaa"]["unread"] == 0

# channel message while a DM is open -> channel badge
backend.channel_message.emit({"channel_idx": 3, "text": "ping",
                              "sender": "Alice",
                              "sender_timestamp": now})
citem = page._find_item(page.channel_list, "chan:3")
assert "1 new" in citem.text(), citem.text()
page.open_chat("chan:3")
assert "new" not in citem.text(), citem.text()

# persisted history: older messages prepend, reconnect must not duplicate
hist = {"chan:3": [{"dir": "in", "ts": now - 3600, "text": "yesterday ping",
                    "snr": -7.5, "rssi": -90, "status": None},
                   {"dir": "out", "ts": now - 3500, "text": "old reply",
                    "snr": None, "rssi": None, "status": "delivered"}]}
backend.history_loaded.emit(hist)
msgs = page.chats["chan:3"]["messages"]
assert [m["text"] for m in msgs] == ["yesterday ping", "old reply", "ping"], msgs
backend.history_loaded.emit(hist)  # second connect: no duplicates
assert len(page.chats["chan:3"]["messages"]) == 3
ping_bubble = page.chats["chan:3"]["rows"][2]["bubble"].text()
assert "Alice" in ping_bubble and "color:#" in ping_bubble, ping_bubble

# text-prefix fallback: protocol carries no sender identity, so color the
# "Name:" etiquette prefix in place; plain texts stay plain
chan_chat = page.chats["chan:3"]
prefix_html = page._bubble_html({"dir": "in", "ts": now, "text": "Carol: hi"},
                                chan_chat)
assert "Carol:" in prefix_html and "font-weight:600" in prefix_html, prefix_html
plain_html = page._bubble_html({"dir": "in", "ts": now, "text": "no name here"},
                               chan_chat)
assert "font-weight:600" not in plain_html, plain_html

# mesh echo enriches the sent bubble (promotes it, shows SNR/path)
chan_chat["messages"].append({"dir": "out", "text": "ping", "ts": now + 4,
                              "status": "sent"})
page._append_row(chan_chat, len(chan_chat["messages"]) - 1)
backend.channel_echo.emit({"key": "chan:3", "channel_idx": 3, "text": "ping",
                           "ts": now + 4,
                           "echoes": [{"snr": -6.5, "rssi": -88,
                                       "path": "a1b2c3→d4e5f6"}]})
echo_bubble = page.chats["chan:3"]["rows"][-1]["bubble"].text()
assert "echo:" in echo_bubble and "SNR -6.5" in echo_bubble, echo_bubble
assert "a1b2c3→d4e5f6" in echo_bubble, echo_bubble
assert chan_chat["messages"][-1]["status"] == "delivered", chan_chat["messages"][-1]
# further retransmissions raise the echo counter on the same bubble
backend.channel_echo.emit({"key": "chan:3", "channel_idx": 3, "text": "ping",
                           "ts": now + 4,
                           "echoes": [{"snr": -6.5, "rssi": -88,
                                       "path": "a1b2c3→d4e5f6"},
                                      {"snr": -9.5, "rssi": -95,
                                       "path": "ff00ff"}]})
echo_bubble = page.chats["chan:3"]["rows"][-1]["bubble"].text()
assert "echo ×2:" in echo_bubble, echo_bubble

# history-only thread for an unknown peer survives list rebuilds
# (prefix must not collide with a fixture contact's first 6 hex chars)
backend.history_loaded.emit({"dm:e5f7a9": [
    {"dir": "in", "ts": now - 7200, "text": "old dm", "snr": None,
     "rssi": None, "status": None}]})
bitem = page._find_item(page.dm_list, "dm:e5f7a9")
assert bitem is not None, [page.dm_list.item(i).text()
                           for i in range(page.dm_list.count())]
assert "Node e5f7a9" in bitem.text() and "never heard" in bitem.text()
backend.contacts_loaded.emit({  # dump without the peer: thread must persist
    "aa" * 32: {"public_key": "aa" * 32, "adv_name": "Alpha Chat", "type": 1,
                "last_advert": now - 60},
})
assert page._find_item(page.dm_list, "dm:e5f7a9") is not None

# leave the UI in a state that shows badges for the screenshot
backend.channel_message.emit({"channel_idx": 0, "text": "hey all",
                              "sender_timestamp": now})
backend.contact_message.emit({"pubkey_prefix": "a" * 12, "text": "you there?",
                              "sender_timestamp": now + 3})
window.sidebar.page_selected.emit(0)  # Chats
pub_item = page._find_item(page.channel_list, "chan:0")
assert "1 new" in pub_item.text() and pub_item.font().bold()
dm_item = page._find_item(page.dm_list, "dm:aaaaaa")
assert "1 new" in dm_item.text()

# spin a real event loop (processEvents alone does not honour deleteLater)
QTimer.singleShot(60, app.quit)
app.exec()
assert len(page.chats["chan:3"]["rows"]) == 4, page.chats["chan:3"]["rows"]
window.grab().save(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "_chat_smoke.png"))
print("chat page smoke OK — screenshot saved")