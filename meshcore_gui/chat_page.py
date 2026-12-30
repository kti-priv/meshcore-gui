"""Chat page: conversation list (channels + direct messages) and bubbles."""

import colorsys
import hashlib
import html
import time

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .backend import MeshBackend, split_name_prefix

_CONTACT_TYPE_NAMES = {1: "chat", 2: "repeater", 3: "room", 4: "sensor"}
_CONTACT_TYPE_ICONS = {1: "\U0001f4ac", 2: "\U0001f501", 3: "\U0001f3e0", 4: "\U0001f4df"}
_DM_SHOW_TYPES = {1, 3}  # chat + room contacts are offered as DM threads
_MAX_BUBBLE_WIDTH = 560
_RECENT_WINDOW_SECS = 48 * 3600  # "Recent only" filter window for the DM list
_ACK_PROMOTE_WINDOW_SECS = 180   # ACKs carry no id; promote the newest "sent" bubble within this window


def sender_color(name: str) -> str:
    """Stable dark-theme-friendly hue per sender name (channel bubbles)."""
    hue = int(hashlib.md5(name.encode("utf-8")).hexdigest(), 16) % 360 / 360
    r, g, b = colorsys.hls_to_rgb(hue, 0.66, 0.62)
    return f"#{round(r * 255):02x}{round(g * 255):02x}{round(b * 255):02x}"


class ChatPage(QWidget):
    def __init__(self, backend: MeshBackend, parent=None):
        super().__init__(parent)
        self.backend = backend
        self.chats = {}     # key -> thread dict
        self.contacts = {}  # public_key -> contact dict
        self.channels = {}  # channel_idx -> channel dict
        self.current_key = None
        self._send_seq = 0  # tie-breaker for ACK attribution within the same second

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- left: conversation list -----------------------------------
        left = QWidget()
        left.setObjectName("chatListPanel")
        left.setFixedWidth(284)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 14, 12, 12)
        ll.setSpacing(4)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter chats…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        ll.addWidget(self.search)

        ll.addWidget(self._section_label("CHANNELS"))
        self.channel_list = QListWidget()
        self.channel_list.currentItemChanged.connect(lambda *_: self._list_selected(self.channel_list))
        ll.addWidget(self.channel_list, 1)

        ll.addWidget(self._section_label("DIRECT"))
        dm_row = QHBoxLayout()
        dm_row.setSpacing(6)
        self.recent_only = QCheckBox("Recent only")
        self.recent_only.setChecked(True)
        self.recent_only.setToolTip(
            "Show only contacts heard within the last 48 h (plus threads with messages)")
        self.recent_only.toggled.connect(lambda *_: self._rebuild_dm_list())
        self.dm_count = QLabel("")
        self.dm_count.setProperty("muted", "true")
        dm_row.addWidget(self.recent_only)
        dm_row.addStretch(1)
        dm_row.addWidget(self.dm_count)
        ll.addLayout(dm_row)
        self.dm_list = QListWidget()
        self.dm_list.currentItemChanged.connect(lambda *_: self._list_selected(self.dm_list))
        ll.addWidget(self.dm_list, 2)

        root.addWidget(left)

        # ---- right: conversation ---------------------------------------
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(18, 14, 16, 12)
        rl.setSpacing(8)

        self.chat_title = QLabel("No chat selected")
        self.chat_title.setObjectName("chatTitle")
        self.chat_subtitle = QLabel("")
        self.chat_subtitle.setProperty("muted", "true")
        rl.addWidget(self.chat_title)
        rl.addWidget(self.chat_subtitle)

        self.msg_scroll = QScrollArea()
        self.msg_scroll.setObjectName("msgScroll")
        self.msg_scroll.setWidgetResizable(True)
        self.msg_canvas = QWidget()
        self.msg_layout = QVBoxLayout(self.msg_canvas)
        self.msg_layout.setContentsMargins(6, 6, 6, 6)
        self.msg_layout.setSpacing(2)
        self.msg_layout.addStretch(1)
        self.msg_scroll.setWidget(self.msg_canvas)
        rl.addWidget(self.msg_scroll, 1)

        composer = QHBoxLayout()
        composer.setSpacing(8)
        self.input = QTextEdit()
        self.input.setPlaceholderText("Message…  (Enter sends, Shift+Enter for a newline)")
        self.input.setFixedHeight(64)
        self.input.setAcceptRichText(False)
        self.input.installEventFilter(self)
        composer.addWidget(self.input, 1)

        self.send_btn = QPushButton("Send")
        self.send_btn.setProperty("primary", "true")
        self.send_btn.setCursor(Qt.PointingHandCursor)
        self.send_btn.setFixedHeight(36)
        self.send_btn.clicked.connect(self.send_current)
        composer.addWidget(self.send_btn, 0, Qt.AlignBottom)
        rl.addLayout(composer)

        self.send_status = QLabel("")
        self.send_status.setProperty("muted", "true")
        rl.addWidget(self.send_status)

        root.addWidget(right, 1)

        # ---- backend wiring --------------------------------------------
        backend.channels_loaded.connect(self._on_channels_loaded)
        backend.contacts_loaded.connect(self._on_contacts_loaded)
        backend.channel_message.connect(self._on_channel_message)
        backend.channel_echo.connect(self._on_channel_echo)
        backend.contact_message.connect(self._on_contact_message)
        backend.command_result.connect(self._on_command_result)
        backend.send_ack.connect(self._on_send_ack)
        backend.send_outcome.connect(self._on_send_outcome)
        backend.message_stored.connect(self._on_message_stored)
        backend.history_loaded.connect(self._on_history)

        # keep "heard Xh" ages fresh without waiting for the next contact dump
        self._age_timer = QTimer(self)
        self._age_timer.setInterval(120_000)
        self._age_timer.timeout.connect(self._rebuild_dm_list)
        self._age_timer.start()

    # ------------------------------------------------------------------ #
    # helpers
    # ------------------------------------------------------------------ #
    def eventFilter(self, obj, event):
        if obj is self.input and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (
                event.modifiers() & Qt.ShiftModifier
            ):
                self.send_current()
                return True
        return super().eventFilter(obj, event)

    def _section_label(self, text):
        lbl = QLabel(text)
        lbl.setProperty("section", "true")
        return lbl

    def _contact_by_prefix(self, prefix):
        if not prefix:
            return None
        for contact in self.contacts.values():
            if str(contact.get("public_key", "")).startswith(prefix):
                return contact
        return None

    def _new_chat(self, key, kind, title, subtitle, contact=None, prefix=""):
        chat = {
            "key": key,
            "kind": kind,
            "title": title,
            "subtitle": subtitle,
            "messages": [],
            "rows": [],
            "contact": contact,
            "prefix": prefix,
            "unread": 0,
        }
        self.chats[key] = chat
        return chat

    def _display_title(self, chat):
        """List-item text: base title (+ heard age for DMs) + unread badge."""
        title = chat["title"]
        if chat["kind"] == "dm":
            last_advert = self._contact_last_advert(chat.get("contact") or {})
            if last_advert:
                title += f" · heard {self._age_str(last_advert)}"
            else:
                title += " · never heard"
        unread = chat.get("unread", 0)
        if unread:
            title += f" · {unread} new"
        return title

    def _style_item(self, item, chat):
        font = item.font()
        font.setBold(bool(chat.get("unread")))
        item.setFont(font)

    def _update_badges(self):
        for lst in (self.channel_list, self.dm_list):
            for i in range(lst.count()):
                item = lst.item(i)
                chat = self.chats.get(item.data(Qt.UserRole))
                if chat is None:
                    continue
                self._style_item(item, chat)
                item.setText(self._display_title(chat))

    def _list_selected(self, lst):
        item = lst.currentItem()
        if item is None:
            return
        key = item.data(Qt.UserRole)
        if key:
            self.open_chat(key)

    def _apply_filter(self):
        needle = self.search.text().strip().lower()
        for lst in (self.channel_list, self.dm_list):
            for i in range(lst.count()):
                item = lst.item(i)
                item.setHidden(bool(needle) and needle not in item.text().lower())

    # ------------------------------------------------------------------ #
    # opening / rendering chats
    # ------------------------------------------------------------------ #
    def open_chat(self, key):
        chat = self.chats.get(key)
        if chat is None:
            return
        self.current_key = key
        if chat.get("unread"):
            chat["unread"] = 0
            self._update_badges()
        self.chat_title.setText(chat["title"])
        self.chat_subtitle.setText(chat["subtitle"])
        self._render_messages(chat)
        self.input.setFocus()

    def _render_messages(self, chat):
        chat["rows"] = []
        while self.msg_layout.count() > 1:  # keep the trailing stretch
            item = self.msg_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for i in range(len(chat["messages"])):
            self._append_row(chat, i)
        self._scroll_to_end()

    def _bubble_html(self, msg, chat=None):
        text = msg.get("text", "")
        stamp = time.strftime("%H:%M", time.localtime(msg.get("ts") or 0))
        body = html.escape(text).replace("\n", "<br>")
        if msg["dir"] == "in" and chat is not None and chat["kind"] == "chan":
            # the firmware stamps the sender's node name onto every channel
            # post; the backend persists the parsed name, the prefix in the
            # text is the fallback (and gets coloured in place)
            parsed_name, rest = split_name_prefix(text)
            sender = str(msg.get("sender") or "").strip() or parsed_name
            if sender:
                color = sender_color(sender)
                if parsed_name:
                    # keep the colon with the coloured name, and the body
                    # after it (rest still carries the separating space)
                    body = (f'<span style="color:{color};font-weight:600;">'
                            f"{html.escape(sender)}:</span>"
                            + html.escape(rest).replace("\n", "<br>"))
                else:
                    body = (f'<span style="color:{color};font-weight:600;">'
                            f"{html.escape(sender)}</span> "
                            + html.escape(text).replace("\n", "<br>"))
        if msg["dir"] == "out":
            glyph = {
                "sending": " ⏳",
                "sent": " ✓",
                "delivered": " ✓✓",
                "failed": " ✗ failed",
            }.get(msg.get("status"), "")
            stamp_html = (f'<span style="color:#d1fae5; font-size:10px;">'
                          f'{stamp}{glyph}</span>')
            echoes = (msg.get("echo") or {}).get("list") or []
            if echoes:
                first = echoes[0]
                parts = []
                if first.get("snr") is not None:
                    parts.append(f"SNR {first['snr']} dB")
                if first.get("rssi") is not None:
                    parts.append(f"RSSI {first['rssi']}")
                if first.get("path"):
                    parts.append(f"path {first['path']}")
                if parts:
                    times = f" ×{len(echoes)}" if len(echoes) > 1 else ""
                    stamp_html += (f'<br><span style="color:#8b93a7; '
                                   f'font-size:10px;">echo{times}: '
                                   f'{" · ".join(parts)}</span>')
            return f"{body} &nbsp;{stamp_html}"
        return (f'{body} &nbsp;<span style="color:#8b93a7; '
                f'font-size:10px;">{stamp}</span>')

    def _append_row(self, chat, index):
        msg = chat["messages"][index]
        out = msg["dir"] == "out"
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(8, 3, 8, 3)
        bubble = QLabel()
        bubble.setProperty("dir", "out" if out else "in")
        if out and msg.get("status") == "failed":
            bubble.setProperty("failed", "true")
        bubble.setTextFormat(Qt.RichText)
        bubble.setWordWrap(True)
        bubble.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bubble.setMaximumWidth(_MAX_BUBBLE_WIDTH)
        bubble.setText(self._bubble_html(msg, chat))
        retry = None
        if out and msg.get("status") == "failed":
            retry = self._make_retry_button(chat, index)
        if out:
            lay.addStretch(1)
            lay.addWidget(bubble)
            if retry is not None:
                lay.addWidget(retry)
        else:
            lay.addWidget(bubble)
            lay.addStretch(1)
        self.msg_layout.insertWidget(self.msg_layout.count() - 1, row)
        chat["rows"].append({"row": row, "bubble": bubble, "retry": retry})

    def _make_retry_button(self, chat, index):
        btn = QPushButton("Retry")
        btn.setObjectName("retry")
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(lambda _checked=False: self._retry_message(chat, index))
        return btn

    def _set_status(self, chat, index, status):
        if not 0 <= index < len(chat["messages"]):
            return
        msg = chat["messages"][index]
        if msg.get("status") == status:
            return
        msg["status"] = status
        rows = chat.get("rows") or []
        if not index < len(rows):
            return
        entry = rows[index]
        bubble = entry.get("bubble")
        if bubble is not None:
            bubble.setProperty("failed", "true" if status == "failed" else "false")
            bubble.setText(self._bubble_html(msg, chat))
            bubble.style().unpolish(bubble)
            bubble.style().polish(bubble)
        row = entry.get("row")
        if status == "failed":
            if entry.get("retry") is None and row is not None:
                entry["retry"] = self._make_retry_button(chat, index)
                row.layout().addWidget(entry["retry"])
        elif entry.get("retry") is not None:
            entry["retry"].deleteLater()
            entry["retry"] = None

    def _scroll_to_end(self):
        bar = self.msg_scroll.verticalScrollBar()
        QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))

    # ------------------------------------------------------------------ #
    # sending
    # ------------------------------------------------------------------ #
    def send_current(self):
        text = self.input.toPlainText().strip()
        if not text:
            return
        chat = self.chats.get(self.current_key) if self.current_key else None
        if chat is None:
            self.send_status.setText("select a chat first")
            return
        self._send_seq += 1
        chat["messages"].append(
            {"dir": "out", "text": text, "ts": int(time.time()),
             "status": "sending", "seq": self._send_seq})
        self._append_row(chat, len(chat["messages"]) - 1)
        self._dispatch(chat, text)
        self._scroll_to_end()
        self.input.clear()
        self.send_status.setText("")

    def _dispatch(self, chat, text):
        if chat["kind"] == "chan":
            idx = int(chat["key"].split(":", 1)[1])
            self.backend.send_channel_message(idx, text, ref=chat["key"])
        else:
            dst = chat.get("contact") or chat["prefix"]
            self.backend.send_private_message(dst, text, ref=chat["key"])

    def _retry_message(self, chat, index):
        msg = chat["messages"][index]
        if msg.get("status") in ("sending", "sent", "delivered"):
            return
        self._send_seq += 1
        msg["ts"] = int(time.time())
        msg["seq"] = self._send_seq
        msg.pop("row_id", None)  # the retry persists a fresh row
        self._set_status(chat, index, "sending")
        self._dispatch(chat, msg.get("text", ""))

    # ------------------------------------------------------------------ #
    # backend signal handlers
    # ------------------------------------------------------------------ #
    def _on_channels_loaded(self, channels):
        self.channels = {c.get("channel_idx", i): c for i, c in enumerate(channels)}
        self.channel_list.clear()
        for idx in sorted(self.channels):
            chan = self.channels[idx]
            name = (chan.get("channel_name") or "").strip()
            if not name:
                continue  # unconfigured slot; traffic on it creates the thread on demand
            key = f"chan:{idx}"
            chat = self.chats.get(key)
            if chat is None:
                chat = self._new_chat(key, "chan", name, "group channel")
            else:
                chat["title"] = name
            item = QListWidgetItem(self._display_title(chat))
            self._style_item(item, chat)
            item.setData(Qt.UserRole, key)
            self.channel_list.addItem(item)
        self._apply_filter()
        self._update_badges()

    def _on_contacts_loaded(self, contacts):
        self.contacts = dict(contacts)
        for chat in self.chats.values():
            if chat["kind"] == "dm":
                contact = self._contact_by_prefix(chat["prefix"])
                if contact is not None:
                    chat["contact"] = contact
                    chat["subtitle"] = self._dm_subtitle(contact, chat["prefix"])
                    if contact.get("adv_name"):
                        chat["title"] = contact["adv_name"]
        self._rebuild_dm_list()

    def _rebuild_dm_list(self):
        current = self.current_key
        self.dm_list.clear()
        threads = {}  # prefix -> chat
        for chat in self.chats.values():
            if chat["kind"] == "dm":
                threads[chat["prefix"]] = chat
        now = time.time()
        recent_only = self.recent_only.isChecked()
        rows = []
        visible = 0
        total = 0
        for pub, contact in self.contacts.items():
            if contact.get("type") not in _DM_SHOW_TYPES:
                continue
            total += 1
            prefix = str(pub)[:6]
            chat = threads.get(prefix)
            if chat is None:
                chat = self._new_chat(
                    f"dm:{prefix}", "dm",
                    contact.get("adv_name") or f"Node {prefix}",
                    self._dm_subtitle(contact, prefix),
                    contact=contact, prefix=prefix,
                )
                threads[prefix] = chat
            last_advert = self._contact_last_advert(contact)
            last_msg = chat["messages"][-1]["ts"] if chat["messages"] else 0
            if recent_only and chat["key"] != current and not chat["messages"]:
                if not (last_advert and (now - last_advert) <= _RECENT_WINDOW_SECS):
                    continue
            visible += 1
            rows.append((max(last_advert, last_msg), chat, last_advert))
        # threads whose contact dropped out of the dump still own history
        matched = {str(pub)[:6] for pub, c in self.contacts.items()
                   if c.get("type") in _DM_SHOW_TYPES}
        for prefix, chat in threads.items():
            if prefix in matched:
                continue
            last_msg = chat["messages"][-1]["ts"] if chat["messages"] else 0
            if recent_only and chat["key"] != current and not chat["messages"]:
                continue
            visible += 1
            rows.append((last_msg, chat, 0))
        rows.sort(key=lambda r: (-r[0], r[1]["title"].lower()))
        for _activity, chat, last_advert in rows:
            item = QListWidgetItem(self._display_title(chat))
            self._style_item(item, chat)
            item.setData(Qt.UserRole, chat["key"])
            self.dm_list.addItem(item)
        self.dm_count.setText(f"{visible}/{total}")
        self._apply_filter()
        if current and current.startswith("dm:"):
            item = self._find_item(self.dm_list, current)
            if item is not None:
                self.dm_list.setCurrentItem(item)

    @staticmethod
    def _contact_last_advert(contact):
        try:
            return int(contact.get("last_advert") or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _age_str(ts):
        age = time.time() - ts
        if age < 0 or age < 90:
            return "now"
        if age < 3600:
            return f"{int(age // 60)}m"
        if age < 86400:
            return f"{age / 3600:.0f}h"
        if age < 14 * 86400:
            return f"{int(age // 86400)}d"
        return time.strftime("%b %d", time.localtime(ts))

    def _dm_subtitle(self, contact, prefix):
        if contact is not None:
            ctype = contact.get("type")
            kind = _CONTACT_TYPE_NAMES.get(ctype, "node")
            icon = _CONTACT_TYPE_ICONS.get(ctype, "")
            last_advert = self._contact_last_advert(contact)
            if not last_advert:
                heard = "never heard"
            else:
                age = self._age_str(last_advert)
                heard = "heard just now" if age == "now" else f"heard {age} ago"
            return f"{icon} {kind} · {heard} · {prefix}".strip()
        return f"unknown node · {prefix}"

    @staticmethod
    def _find_item(lst, key):
        for i in range(lst.count()):
            item = lst.item(i)
            if item.data(Qt.UserRole) == key:
                return item
        return None

    def _store_message(self, chat, msg):
        ts = msg.get("sender_timestamp") or 0
        try:
            ts = int(ts)
        except (TypeError, ValueError):
            ts = 0
        if not ts:
            ts = int(time.time())
        stored = {"dir": "in", "text": str(msg.get("text", "")), "ts": ts}
        if msg.get("sender"):
            stored["sender"] = str(msg["sender"])
        chat["messages"].append(stored)
        if self.current_key is not None and self.chats.get(self.current_key) is chat:
            self._append_row(chat, len(chat["messages"]) - 1)
            self._scroll_to_end()
        else:
            chat["unread"] = chat.get("unread", 0) + 1
            self._update_badges()

    def _ensure_channel_chat(self, idx):
        key = f"chan:{idx}"
        chat = self.chats.get(key)
        if chat is None:
            chan = self.channels.get(idx, {})
            title = chan.get("channel_name") or f"Channel {idx}"
            chat = self._new_chat(key, "chan", title, "group channel")
            if self._find_item(self.channel_list, key) is None:
                item = QListWidgetItem(self._display_title(chat))
                self._style_item(item, chat)
                item.setData(Qt.UserRole, key)
                self.channel_list.addItem(item)
                self._apply_filter()
        return chat

    def _ensure_dm_chat(self, prefix):
        key = f"dm:{prefix}"
        chat = self.chats.get(key)
        if chat is None:
            contact = self._contact_by_prefix(prefix)
            title = (contact.get("adv_name") if contact else None) or f"Node {prefix}"
            chat = self._new_chat(
                key, "dm", title, self._dm_subtitle(contact, prefix),
                contact=contact, prefix=prefix,
            )
            if self._find_item(self.dm_list, key) is None:
                item = QListWidgetItem(self._display_title(chat))
                self._style_item(item, chat)
                item.setData(Qt.UserRole, key)
                self.dm_list.addItem(item)
                self._apply_filter()
        return chat

    def _on_channel_message(self, msg):
        idx = msg.get("channel_idx")
        if idx is None:
            return
        self._store_message(self._ensure_channel_chat(idx), msg)

    def _on_channel_echo(self, echo):
        """A mesh echo of our own send: attach SNR/path to that bubble."""
        chat = self.chats.get(echo.get("key"))
        if chat is None:
            return
        row_id = echo.get("row_id")
        target = None
        if row_id is not None:
            # stable key: the persisted row the backend matched the frame to
            for i, msg in enumerate(chat["messages"]):
                if msg["dir"] == "out" and msg.get("row_id") == row_id:
                    target = i
                    break
        if target is None:
            for i, msg in enumerate(chat["messages"]):
                if (msg["dir"] == "out" and msg.get("text") == echo.get("text")
                        and msg.get("status") != "failed"):
                    target = i  # newest matching sent bubble wins
        if target is None:
            return
        msg = chat["messages"][target]
        msg["echo"] = {"list": echo.get("echoes") or []}
        if msg.get("status") != "delivered":
            self._set_status(chat, target, "delivered")
        else:
            rows = chat.get("rows") or []
            if target < len(rows) and rows[target].get("bubble") is not None:
                rows[target]["bubble"].setText(self._bubble_html(msg, chat))

    def _on_contact_message(self, msg):
        # pubkey_prefix is 6 bytes (12 hex chars); the canonical chat key —
        # and the history key — uses the 6-hex-char prefix like the DM list.
        prefix = str(msg.get("pubkey_prefix", ""))[:6]
        if not prefix:
            return
        self._store_message(self._ensure_dm_chat(prefix), msg)

    # ------------------------------------------------------------------ #
    # persisted history
    # ------------------------------------------------------------------ #
    def _on_history(self, by_key):
        if not isinstance(by_key, dict):
            return
        for key, msgs in by_key.items():
            if key.startswith("chan:"):
                try:
                    chat = self._ensure_channel_chat(int(key.split(":", 1)[1]))
                except ValueError:
                    continue
            elif key.startswith("dm:"):
                chat = self._ensure_dm_chat(key.split(":", 1)[1])
            else:
                continue
            known = {(m.get("dir"), m.get("ts"), m.get("text"))
                     for m in chat["messages"]}
            fresh = [m for m in msgs
                     if (m.get("dir"), m.get("ts"), m.get("text")) not in known]
            for m in fresh:
                # echoes persisted with the row: badges survive restarts
                if m.get("echoes") and not m.get("echo"):
                    m["echo"] = {"list": m["echoes"]}
            if fresh:
                chat["messages"] = fresh + chat["messages"]
                if self.current_key == key:
                    self._render_messages(chat)
        self._rebuild_dm_list()
        self._update_badges()

    def _on_command_result(self, label, ok, detail):
        color = "#4ade80" if ok else "#f87171"
        self.send_status.setStyleSheet(f"color: {color};")
        self.send_status.setText(f"{label}: {detail}")

    def _on_send_outcome(self, ref, ok, detail):
        chat = self.chats.get(ref)
        if chat is None:
            return
        for i, msg in enumerate(chat["messages"]):
            if msg["dir"] == "out" and msg.get("status") == "sending":
                self._set_status(chat, i, "sent" if ok else "failed")
                return

    def _on_message_stored(self, ref, row_id):
        """The backend persisted our outgoing message; stamp the row id on
        the bubble so echoes find it by a stable key even when the text is
        duplicated."""
        chat = self.chats.get(ref)
        if chat is None:
            return
        for msg in chat["messages"]:
            if (msg["dir"] == "out" and not msg.get("row_id")
                    and msg.get("status") in ("sending", "sent")):
                msg["row_id"] = row_id
                return

    def _on_send_ack(self, ack):
        self.send_status.setText("delivered")
        # ACKs carry no message id; promote the newest "sent" bubble within the
        # window (an ACK almost always belongs to the most recent outgoing DM).
        best = None
        now = time.time()
        for chat in self.chats.values():
            for i, msg in enumerate(chat["messages"]):
                if msg["dir"] == "out" and msg.get("status") == "sent":
                    ts = msg.get("ts") or 0
                    if now - ts <= _ACK_PROMOTE_WINDOW_SECS:
                        key = (ts, msg.get("seq") or 0)
                        if best is None or key > best[0]:
                            best = (key, chat, i)
        if best is not None:
            self._set_status(best[1], best[2], "delivered")