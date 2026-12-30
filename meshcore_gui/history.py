"""SQLite-backed message history so chat threads survive GUI restarts.

The companion node buffers only its own offline queue (RAM, <=16 slots,
drained by whichever client is connected), so anything the GUI does not
persist is gone after a reboot or a client swap.  This module is that
persistence: an append-only log of chat messages keyed by the same
chat keys the Chats page uses ("chan:<idx>" / "dm:<prefix6>"), plus the
mesh-echo rows that enrich sent bubbles and the correlation keys
(sender timestamp / msg hash / path) that let late-arriving RF-log
frames find their message again — across restarts.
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
    sender TEXT,
    sender_ts INTEGER,
    msg_hash TEXT,
    path TEXT
);
CREATE TABLE IF NOT EXISTS echoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id INTEGER NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
    ts INTEGER NOT NULL,
    snr REAL,
    rssi INTEGER,
    path TEXT
);
CREATE INDEX IF NOT EXISTS messages_chat_ts ON messages (chat_key, ts);
CREATE INDEX IF NOT EXISTS echoes_msg ON echoes (msg_id);
"""

# Columns added after the first release; migrated in _run().
_NEW_COLUMNS = (("sender", "TEXT"), ("sender_ts", "INTEGER"),
                ("msg_hash", "TEXT"), ("path", "TEXT"))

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
            # echo rows cascade away with their message on prune
            cx.execute("PRAGMA foreign_keys = ON")
            cx.executescript(_SCHEMA)
            cols = {row[1] for row in cx.execute("PRAGMA table_info(messages)")}
            for col, coltype in _NEW_COLUMNS:
                if col not in cols:
                    cx.execute(f"ALTER TABLE messages ADD COLUMN {col} {coltype}")
            result = fn(cx)
            cx.commit()
            return result

    def add(self, chat_key, direction, ts, text,
            snr=None, rssi=None, status=None, sender=None,
            sender_ts=None, msg_hash=None, path=None):
        def op(cx):
            cur = cx.execute(
                "INSERT INTO messages"
                " (chat_key, dir, ts, text, snr, rssi, status, sender,"
                "  sender_ts, msg_hash, path)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (chat_key, direction, int(ts), str(text), snr, rssi, status,
                 sender, sender_ts, msg_hash, path))
            new_id = cur.lastrowid
            cx.execute(
                "DELETE FROM messages WHERE chat_key = ? AND id NOT IN ("
                "  SELECT id FROM messages WHERE chat_key = ?"
                "  ORDER BY ts DESC, id DESC LIMIT ?)",
                (chat_key, chat_key, _KEEP_PER_CHAT))
            return new_id
        return self._run(op)

    def add_echo(self, msg_id, ts, snr=None, rssi=None, path=None):
        """One mesh echo of a sent message (a neighbour retransmitting it,
        heard by our radio and logged as an 0x88 RF-log frame)."""
        def op(cx):
            cx.execute(
                "INSERT INTO echoes (msg_id, ts, snr, rssi, path)"
                " VALUES (?, ?, ?, ?, ?)",
                (msg_id, int(ts), snr, rssi, path))
        return self._run(op)

    def echoes_for(self, msg_id):
        def op(cx):
            rows = cx.execute(
                "SELECT ts, snr, rssi, path FROM echoes"
                " WHERE msg_id = ? ORDER BY ts, id", (msg_id,)).fetchall()
            return [{"ts": ts, "snr": snr, "rssi": rssi, "path": path}
                    for ts, snr, rssi, path in rows]
        return self._run(op)

    def sent_candidates(self, chat_key, since_ts):
        """Outgoing rows a received frame could still be an echo of:
        same chat, not failed, sent within the window.  Oldest first and
        rows without echoes preferred — they are the still-unmatched
        sends; matched rows stay eligible so retransmissions of one send
        keep accumulating on it."""
        def op(cx):
            rows = cx.execute(
                "SELECT m.id, m.ts, m.text, m.sender_ts, m.msg_hash,"
                "  (SELECT COUNT(*) FROM echoes e WHERE e.msg_id = m.id)"
                " FROM messages m"
                " WHERE m.chat_key = ? AND m.dir = 'out'"
                "   AND m.status IS NOT 'failed' AND m.ts >= ?"
                " ORDER BY (SELECT COUNT(*) FROM echoes e"
                "             WHERE e.msg_id = m.id) > 0, m.ts, m.id",
                (chat_key, int(since_ts))).fetchall()
            return [{"id": rid, "ts": ts, "text": text,
                     "sender_ts": sender_ts, "msg_hash": msg_hash,
                     "echo_count": echo_count}
                    for rid, ts, text, sender_ts, msg_hash, echo_count
                    in rows]
        return self._run(op)

    def update_correlation(self, msg_id, sender_ts, msg_hash):
        """Stamp the correlation keys a later RF frame revealed for a row
        (sent rows are stored before the sender timestamp is known)."""
        def op(cx):
            cx.execute(
                "UPDATE messages SET sender_ts = COALESCE(sender_ts, ?),"
                " msg_hash = COALESCE(msg_hash, ?) WHERE id = ?",
                (int(sender_ts), msg_hash, msg_id))
        return self._run(op)

    def find_by_msg_hash(self, chat_key, msg_hash):
        """Row id of an already-persisted message with this correlation
        key, for deduplicating redelivered frames (e.g. after a restart)."""
        if not msg_hash:
            return None
        def op(cx):
            row = cx.execute(
                "SELECT id FROM messages"
                " WHERE chat_key = ? AND msg_hash = ? LIMIT 1",
                (chat_key, msg_hash)).fetchone()
            return row[0] if row else None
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
            rows = cx.execute(
                "SELECT id, chat_key, dir, ts, text, snr, rssi, status,"
                " sender, sender_ts, msg_hash, path"
                " FROM messages ORDER BY chat_key, ts, id").fetchall()
            echo_rows = cx.execute(
                "SELECT msg_id, ts, snr, rssi, path FROM echoes"
                " ORDER BY msg_id, ts, id").fetchall()
            return rows, echo_rows
        all_rows, echo_rows = self._run(op)
        echoes = {}
        for msg_id, ts, snr, rssi, path in echo_rows:
            echoes.setdefault(msg_id, []).append(
                {"ts": ts, "snr": snr, "rssi": rssi, "path": path})
        out = {}
        for (row_id, chat_key, direction, ts, text, snr, rssi, status,
             sender, sender_ts, msg_hash, path) in all_rows:
            entry = {"row_id": row_id, "dir": direction, "ts": ts,
                     "text": text, "snr": snr, "rssi": rssi,
                     "status": status, "sender": sender,
                     "sender_ts": sender_ts, "msg_hash": msg_hash,
                     "path": path}
            if row_id in echoes:
                entry["echoes"] = echoes[row_id]
            out.setdefault(chat_key, []).append(entry)
        return {key: msgs[-limit_per_chat:] for key, msgs in out.items()}