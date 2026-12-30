"""SQLite-backed message history so chat threads survive GUI restarts.

The companion node buffers only its own offline queue (RAM, <=16 slots,
drained by whichever client is connected), so anything the GUI does not
persist is gone after a reboot or a client swap.  This module is that
persistence: a small append-only log of chat messages keyed by the same
chat keys the Chats page uses ("chan:<idx>" / "dm:<prefix6>").
"""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

_DEFAULT_PATH = Path.home() / ".local" / "share" / "meshcore_gui" / "history.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_key TEXT NOT NULL,
    dir TEXT NOT NULL,
    ts INTEGER NOT NULL,
    text TEXT NOT NULL,
    snr REAL,
    rssi INTEGER,
    status TEXT,
    sender TEXT
);
CREATE INDEX IF NOT EXISTS messages_chat_ts ON messages (chat_key, ts);
"""

_KEEP_PER_CHAT = 2000  # rows kept per chat once the prune kicks in
_LOAD_PER_CHAT = 500   # rows handed to the UI per chat


class MessageHistory:
    """One sqlite connection per operation; all calls happen on the
    backend's asyncio worker thread, so no locking is needed."""

    def __init__(self, path=None):
        self.path = Path(path) if path else _DEFAULT_PATH

    def _run(self, fn):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as cx:
            cx.executescript(_SCHEMA)
            cols = {row[1] for row in cx.execute("PRAGMA table_info(messages)")}
            if "sender" not in cols:
                cx.execute("ALTER TABLE messages ADD COLUMN sender TEXT")
            result = fn(cx)
            cx.commit()
            return result

    def add(self, chat_key, direction, ts, text,
            snr=None, rssi=None, status=None, sender=None):
        def op(cx):
            cur = cx.execute(
                "INSERT INTO messages"
                " (chat_key, dir, ts, text, snr, rssi, status, sender)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (chat_key, direction, int(ts), str(text), snr, rssi, status,
                 sender))
            new_id = cur.lastrowid
            cx.execute(
                "DELETE FROM messages WHERE chat_key = ? AND id NOT IN ("
                "  SELECT id FROM messages WHERE chat_key = ?"
                "  ORDER BY ts DESC, id DESC LIMIT ?)",
                (chat_key, chat_key, _KEEP_PER_CHAT))
            return new_id
        return self._run(op)

    def update_status(self, row_id, status):
        def op(cx):
            cx.execute("UPDATE messages SET status = ? WHERE id = ?",
                       (status, row_id))
        return self._run(op)

    def mark_delivered(self, window_secs=180):
        """Promote the newest still-'sent' row inside the window, mirroring
        the Chats page's ACK promotion heuristic (ACKs carry no id)."""
        def op(cx):
            cutoff = int(time.time()) - window_secs
            cx.execute(
                "UPDATE messages SET status = 'delivered' WHERE id = ("
                "  SELECT id FROM messages WHERE status = 'sent' AND ts >= ?"
                "  ORDER BY ts DESC, id DESC LIMIT 1)",
                (cutoff,))
        return self._run(op)

    def load(self, limit_per_chat=_LOAD_PER_CHAT):
        def op(cx):
            return cx.execute(
                "SELECT chat_key, dir, ts, text, snr, rssi, status, sender"
                " FROM messages ORDER BY chat_key, ts, id").fetchall()
        rows = self._run(op)
        out = {}
        for chat_key, direction, ts, text, snr, rssi, status, sender in rows:
            out.setdefault(chat_key, []).append(
                {"dir": direction, "ts": ts, "text": text,
                 "snr": snr, "rssi": rssi, "status": status,
                 "sender": sender})
        return {key: msgs[-limit_per_chat:] for key, msgs in out.items()}