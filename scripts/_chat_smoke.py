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
    out_id = h.add("chan:3", "out", now - 5, "pong", status="sent")
    h.add_echo(out_id, now - 4, snr=-8.0, rssi=-92, path="ab→cd")
    h.mark_delivered()
    data = h.load()
    assert list(data) == ["chan:3"], data
    assert data["chan:3"][0]["status"] is None
    assert data["chan:3"][0]["sender"] == "Alice", data["chan:3"][0]
    assert data["chan:3"][1]["status"] == "delivered", data["chan:3"][1]
    assert data["chan:3"][1]["row_id"] == out_id, data["chan:3"][1]
    assert data["chan:3"][1]["echoes"] == [
        {"ts": now - 4, "snr": -8.0, "rssi": -92, "path": "ab→cd"}], data
    cands = h.sent_candidates("chan:3", now - 60)
    assert [c["id"] for c in cands] == [out_id], cands
    h.update_correlation(out_id, 1234, "abcd1234")
    assert h.find_by_msg_hash("chan:3", "abcd1234") == out_id
    assert h.find_by_msg_hash("chan:3", "ffff0000") is None
    assert h.find_by_msg_hash("chan:3", None) is None
    # echoes cascade away with their message when the per-chat prune runs
    old_out = h.add("chan:9", "out", 100, "old out", status="sent")
    h.add_echo(old_out, 101, snr=-1.0, rssi=-50)
    for i in range(2100):
        h.add("chan:9", "in", 200 + i, f"m{i}")
    d9 = h.load(limit_per_chat=5000)["chan:9"]
    assert len(d9) == 2000, len(d9)
    assert d9[0]["text"] == "m100" and d9[-1]["text"] == "m2099"
    assert h.load(limit_per_chat=1)["chan:9"][0]["text"] == "m2099"
    assert h.echoes_for(old_out) == [], "echo cascade failed"
print("history db OK")

# ---- schema migration (old DB without the newer columns) ----------------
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
    h2.add("chan:1", "in", 2, "post", sender="Bob", sender_ts=now,
           msg_hash="abcd1234", path="ff00ff")
    d = h2.load()["chan:1"]
    assert [m["text"] for m in d] == ["pre-migration", "post"], d
    assert d[0]["sender"] is None and d[1]["sender"] == "Bob", d
    assert d[0]["msg_hash"] is None and d[1]["msg_hash"] == "abcd1234", d
    assert d[1]["sender_ts"] == now and d[1]["path"] == "ff00ff", d
    assert d[1].get("echoes") is None, d
    # the echoes table is created fresh on the migrated DB
    mid = h2.add("chan:1", "out", 3, "post2", status="sent")
    h2.add_echo(mid, 4, snr=-2.0, rssi=-60)
    assert h2.load()["chan:1"][2]["echoes"][0]["snr"] == -2.0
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
    b2._on_contact_message(types.SimpleNamespace(payload={
        "pubkey_prefix": "a" * 12, "text": "hi", "sender_timestamp": now,
        "SNR": -5.0, "RSSI": -80}))  # redelivery: deduped by msg_hash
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
    # becoming a duplicate incoming message; the send row is persisted,
    # so matching survives a restart
    echoed_in = []
    echo_got = {}
    b2.channel_message.connect(lambda d: echoed_in.append(d))
    b2.channel_echo.connect(lambda d: echo_got.update(d))
    b2._channel_names[3] = "test-chan"
    b2._channel_idx_by_name["test-chan"] = 3
    b2._self_name = "Mobu"
    chan_row = b2._history_add("chan:3", "out", now - 1, "chan hi",
                               status="sent")
    b2._on_channel_message(types.SimpleNamespace(payload={
        "channel_idx": 3, "text": "chan hi", "sender_timestamp": now + 1,
        "SNR": -6.5, "RSSI": -88, "path": "a1b2c3d4e5f6",
        "path_hash_mode": 2}))
    assert not echoed_in, echoed_in
    assert echo_got.get("key") == "chan:3", echo_got
    assert echo_got.get("row_id") == chan_row, echo_got
    e0 = echo_got["echoes"][0]
    assert e0["snr"] == -6.5 and e0["rssi"] == -88, echo_got
    assert e0["path"] == "a1b2c3→d4e5f6", echo_got
    assert isinstance(e0["ts"], int), echo_got
    # the echo did not become a second incoming message, and the first
    # echo stamped the correlation keys on the sent row
    rows3 = b2._history.load()["chan:3"]
    assert [m["text"] for m in rows3 if m["dir"] == "in"] == ["chan hi"]
    assert any(m["dir"] == "out" and m["sender_ts"] == now + 1
               and m["msg_hash"] for m in rows3), rows3
    # echoes actually arrive via the RF log (0x88): the firmware marks its
    # own TX packets seen, dropping retransmissions before CHANNEL_MSG_RECV
    log_row = b2._history_add("chan:3", "out", now - 1, "log hi",
                              status="sent")
    # the firmware prepends the sender's node name; our own name marks the
    # frame as an echo of our send
    b2._on_rx_log_data(types.SimpleNamespace(payload={
        "message": "Mobu: log hi", "chan_name": "test-chan",
        "snr": -6.5, "rssi": -88, "path": "a1b2c3d4e5f6",
        "path_hash_size": 3, "sender_timestamp": now + 2}))
    assert echo_got.get("key") == "chan:3", echo_got
    assert echo_got.get("row_id") == log_row, echo_got
    assert echo_got["text"] == "log hi", echo_got  # sent text, not prefixed
    assert echo_got["echoes"][0]["snr"] == -6.5, echo_got
    # a further retransmission of the same send counts as another echo
    b2._on_rx_log_data(types.SimpleNamespace(payload={
        "message": "log hi", "chan_name": "test-chan", "snr": -9.5,
        "rssi": -95, "path": "ff00ff", "path_hash_size": 3}))
    assert len(echo_got["echoes"]) == 2, echo_got
    # the source node decides: a neighbour's post with the same body is
    # not our echo, our own name is
    same_row = b2._history_add("chan:3", "out", now - 1, "same text",
                               status="sent")
    before = dict(echo_got)
    b2._on_rx_log_data(types.SimpleNamespace(payload={
        "message": "Alice: same text", "chan_name": "test-chan",
        "snr": -5.0, "rssi": -80}))
    assert echo_got == before, echo_got
    assert b2._history.echoes_for(same_row) == []
    b2._on_rx_log_data(types.SimpleNamespace(payload={
        "message": "Mobu: same text", "chan_name": "test-chan",
        "snr": -5.0, "rssi": -80}))
    assert echo_got.get("row_id") == same_row, echo_got
    assert len(b2._history.echoes_for(same_row)) == 1
    # a redelivered channel message is stored once (msg_hash dedup)
    n_in = len(echoed_in)
    dup = {"channel_idx": 3, "text": "Alice: dedup me",
           "sender_timestamp": now + 5}
    b2._on_channel_message(types.SimpleNamespace(payload=dict(dup)))
    b2._on_channel_message(types.SimpleNamespace(payload=dict(dup)))
    assert len(echoed_in) == n_in + 1, echoed_in
    assert echoed_in[-1].get("sender") == "Alice", echoed_in[-1]
    stored3 = [m["text"] for m in b2._history.load()["chan:3"]
               if m["dir"] == "in"]
    assert stored3.count("Alice: dedup me") == 1, stored3
    # log frames without decrypted channel text are ignored
    b2._on_rx_log_data(types.SimpleNamespace(payload={"rssi": -60}))
    assert len(echo_got["echoes"]) == 1, echo_got  # same_row's single echo
    # echoes keep matching after a GUI restart: a fresh backend over the
    # same DB still finds the persisted send row
    b3 = MeshBackend("00:00:00:00:00:00", "000000")
    b3._history = MessageHistory(os.path.join(td, "b.db"))
    b3._self_name = "Mobu"
    b3._channel_idx_by_name["test-chan"] = 3
    echo3 = {}
    b3.channel_echo.connect(lambda d: echo3.update(d))
    restart_row = b3._history_add("chan:3", "out", now - 1, "restart ping",
                                  status="sent")
    b3._on_rx_log_data(types.SimpleNamespace(payload={
        "message": "Mobu: restart ping", "chan_name": "test-chan",
        "snr": -7.0, "rssi": -90}))
    assert echo3.get("row_id") == restart_row, echo3
    assert echo3.get("text") == "restart ping", echo3
    assert len(b3._history.echoes_for(restart_row)) == 1
    # beyond the eligibility window the row is no longer an echo target
    b3._history_add("chan:3", "out", now - 10_000, "stale ping",
                    status="sent")
    b3._on_rx_log_data(types.SimpleNamespace(payload={
        "message": "Mobu: stale ping", "chan_name": "test-chan",
        "snr": -7.0, "rssi": -90}))
    assert len(echo3.get("echoes", [])) == 1, echo3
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

# persisted history: older messages prepend, reconnect must not duplicate;
# echoes persisted with a row render their badge on the reloaded bubble
hist = {"chan:3": [{"dir": "in", "ts": now - 3600, "text": "yesterday ping",
                    "snr": -7.5, "rssi": -90, "status": None},
                   {"dir": "out", "ts": now - 3500, "text": "old reply",
                    "snr": None, "rssi": None, "status": "delivered",
                    "row_id": 42,
                    "echoes": [{"ts": now - 3499, "snr": -8.0, "rssi": -92,
                                "path": "ab→cd"}]}]}
backend.history_loaded.emit(hist)
msgs = page.chats["chan:3"]["messages"]
assert [m["text"] for m in msgs] == ["yesterday ping", "old reply", "ping"], msgs
backend.history_loaded.emit(hist)  # second connect: no duplicates
assert len(page.chats["chan:3"]["messages"]) == 3
ping_bubble = page.chats["chan:3"]["rows"][2]["bubble"].text()
assert "Alice" in ping_bubble and "color:#" in ping_bubble, ping_bubble
old_reply_bubble = page.chats["chan:3"]["rows"][1]["bubble"].text()
assert "echo:" in old_reply_bubble and "SNR -8.0" in old_reply_bubble, \
    old_reply_bubble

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

# a stored send stamps its row id on the newest unstamped outgoing bubble
chan_chat["messages"].append({"dir": "out", "text": "stamp me",
                              "ts": now + 5, "status": "sending"})
page._append_row(chan_chat, len(chan_chat["messages"]) - 1)
backend.message_stored.emit("chan:3", 202)
assert chan_chat["messages"][-1]["row_id"] == 202, chan_chat["messages"][-1]

# two identical outgoing bubbles: the echo targets the row, not the text
chan_chat["messages"].append({"dir": "out", "text": "ping", "ts": now + 6,
                              "status": "sent", "row_id": 101})
page._append_row(chan_chat, len(chan_chat["messages"]) - 1)
chan_chat["messages"].append({"dir": "out", "text": "ping", "ts": now + 7,
                              "status": "sent", "row_id": 102})
page._append_row(chan_chat, len(chan_chat["messages"]) - 1)
backend.channel_echo.emit({"key": "chan:3", "channel_idx": 3, "row_id": 101,
                           "text": "ping", "ts": now + 6,
                           "echoes": [{"snr": -6.5, "rssi": -88,
                                       "path": "a1b2c3→d4e5f6"}]})
rows_c3 = page.chats["chan:3"]["rows"]
assert "echo:" in rows_c3[-2]["bubble"].text(), rows_c3[-2]["bubble"].text()
assert "echo:" not in rows_c3[-1]["bubble"].text()
assert chan_chat["messages"][-2]["status"] == "delivered"
assert chan_chat["messages"][-1]["status"] == "sent"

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
assert len(page.chats["chan:3"]["rows"]) == 7, page.chats["chan:3"]["rows"]
window.grab().save(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "_chat_smoke.png"))
print("chat page smoke OK — screenshot saved")