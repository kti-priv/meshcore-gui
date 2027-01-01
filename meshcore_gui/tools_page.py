"""Tools page: role-aware node ping probes and a CLI console (local + remote)."""

import html
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .backend import MeshBackend
from .chat_page import _CONTACT_TYPE_ICONS, _CONTACT_TYPE_NAMES
from .diagnostics_page import _fmt_dur

_MAX_CLI_LINES = 500

_CLI_KIND_COLORS = {
    "cmd": "#2dd4bf",
    "reply": "#c3c9d8",
    "error": "#f87171",
    "system": "#8b93a7",
}

_PROBE_KINDS = (
    ("auto", "Auto (by node type)"),
    ("dm_ack", "DM + ACK"),
    ("discover", "Discover (SNR)"),
    ("status", "Status request"),
)

_STATUS_FIELDS = (
    ("bat", "Battery", lambda v: f"{v} mV"),
    ("uptime", "Uptime", _fmt_dur),
    ("noise_floor", "Noise floor", lambda v: f"{v} dBm"),
    ("last_rssi", "Last RSSI", lambda v: f"{v} dBm"),
    ("last_snr", "Last SNR", lambda v: f"{float(v):.1f} dB"),
    ("nb_recv", "Received", str),
    ("nb_sent", "Sent", str),
    ("recv_flood", "Flood RX", str),
    ("recv_direct", "Direct RX", str),
    ("tx_queue_len", "TX queue", str),
    ("recv_errors", "RX errors", str),
)


class _HistoryEdit(QLineEdit):
    """Line edit with Up/Down command-history navigation."""

    up_pressed = Signal()
    down_pressed = Signal()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Up:
            self.up_pressed.emit()
            return
        if event.key() == Qt.Key_Down:
            self.down_pressed.emit()
            return
        super().keyPressEvent(event)


class ToolsPage(QWidget):
    def __init__(self, backend: MeshBackend, parent=None):
        super().__init__(parent)
        self.backend = backend
        self._connected = False
        self._probe_running = False
        self._cli_waiting = False
        self._cli_history = []
        self._cli_history_pos = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        canvas = QWidget()
        v = QVBoxLayout(canvas)
        v.setContentsMargins(20, 16, 20, 20)
        v.setSpacing(14)

        header = QLabel("Tools")
        header.setObjectName("chatTitle")
        sub = QLabel("Ping mesh nodes by role and run CLI commands on the "
                     "node or on remote nodes")
        sub.setProperty("muted", "true")
        v.addWidget(header)
        v.addWidget(sub)

        v.addWidget(self._build_ping_card())
        v.addWidget(self._build_cli_card())
        v.addStretch(1)

        scroll.setWidget(canvas)
        outer.addWidget(scroll)

        backend.contacts_loaded.connect(self._on_contacts)
        backend.connection_changed.connect(self._on_connection_changed)
        backend.probe_progress.connect(self._on_probe_progress)
        backend.probe_result.connect(self._on_probe_result)
        backend.cli_output.connect(self._on_cli_output)

        self.ping_run_btn.setEnabled(False)
        self.cli_send_btn.setEnabled(False)
        self.cli_time_btn.setEnabled(False)

    # ------------------------------------------------------------------ #
    # building the cards
    # ------------------------------------------------------------------ #
    def _card(self, title):
        frame = QFrame()
        frame.setProperty("card", "true")
        v = QVBoxLayout(frame)
        v.setContentsMargins(18, 14, 18, 16)
        v.setSpacing(10)
        t = QLabel(title)
        t.setProperty("cardTitle", "true")
        v.addWidget(t)
        return frame, v

    def _build_ping_card(self):
        frame, v = self._card("Node ping")
        expl = QLabel(
            "Reachability and link quality per node role. Chat/room nodes are "
            "pinged with a DM and wait for the ACK; repeaters answer a "
            "node-discover request with their inbound SNR (each node rate-limits "
            "those replies to 4 per 2 min, hidden nodes stay silent); any node "
            "can be asked for its status block. Auto picks by node type."
        )
        expl.setProperty("muted", "true")
        expl.setWordWrap(True)
        v.addWidget(expl)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        target_lbl = QLabel("Target")
        target_lbl.setProperty("muted", "true")
        row1.addWidget(target_lbl)
        self.ping_combo = QComboBox()
        self.ping_combo.setMinimumWidth(220)
        row1.addWidget(self.ping_combo, 1)
        kind_lbl = QLabel("Probe")
        kind_lbl.setProperty("muted", "true")
        row1.addWidget(kind_lbl)
        self.probe_combo = QComboBox()
        for value, label in _PROBE_KINDS:
            self.probe_combo.addItem(label, value)
        row1.addWidget(self.probe_combo)
        v.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.ping_run_btn = QPushButton("Run ping")
        self.ping_run_btn.setProperty("primary", "true")
        self.ping_run_btn.setCursor(Qt.PointingHandCursor)
        self.ping_run_btn.clicked.connect(self._run_probe)
        self.ping_cancel_btn = QPushButton("Cancel")
        self.ping_cancel_btn.setProperty("danger", "true")
        self.ping_cancel_btn.setCursor(Qt.PointingHandCursor)
        self.ping_cancel_btn.setVisible(False)
        self.ping_cancel_btn.clicked.connect(self.backend.cancel_probe)
        row2.addWidget(self.ping_run_btn)
        row2.addWidget(self.ping_cancel_btn)
        row2.addStretch(1)
        v.addLayout(row2)

        self.ping_progress = QLabel("")
        self.ping_progress.setProperty("muted", "true")
        self.ping_progress.setWordWrap(True)
        v.addWidget(self.ping_progress)

        self._probe_result_box = QVBoxLayout()
        self._probe_result_box.setSpacing(2)
        v.addLayout(self._probe_result_box)
        return frame

    def _build_cli_card(self):
        frame, v = self._card("CLI console")
        expl = QLabel(
            "Runs CLI commands on the connected node (local), or sends one to "
            "a remote node over the mesh. Remote nodes only answer CLI "
            "commands from their admin list, and only commands their "
            "firmware handles — silence there means one of those, not a "
            "broken link."
        )
        expl.setProperty("muted", "true")
        expl.setWordWrap(True)
        v.addWidget(expl)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        target_lbl = QLabel("Target")
        target_lbl.setProperty("muted", "true")
        row1.addWidget(target_lbl)
        self.cli_combo = QComboBox()
        self.cli_combo.setMinimumWidth(220)
        self.cli_combo.addItem("Local node", "")
        row1.addWidget(self.cli_combo, 1)
        self.cli_clear_btn = QPushButton("Clear")
        self.cli_clear_btn.setObjectName("retry")
        self.cli_clear_btn.setCursor(Qt.PointingHandCursor)
        self.cli_clear_btn.setToolTip("Drop all console lines")
        self.cli_clear_btn.clicked.connect(self._clear_cli_history)
        row1.addWidget(self.cli_clear_btn)
        v.addLayout(row1)

        self.cli_view = QPlainTextEdit()
        self.cli_view.setObjectName("packetLog")
        self.cli_view.setReadOnly(True)
        self.cli_view.setMaximumBlockCount(_MAX_CLI_LINES)
        self.cli_view.setMinimumHeight(180)
        self.cli_view.setFrameShape(QFrame.NoFrame)
        v.addWidget(self.cli_view)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.cli_input = _HistoryEdit()
        self.cli_input.setPlaceholderText(
            "CLI command — Up/Down history, Enter sends "
            "(local: get name · ver · board — remote: clock · ver · board)")
        self.cli_input.returnPressed.connect(self._cli_send)
        self.cli_input.up_pressed.connect(self._cli_history_up)
        self.cli_input.down_pressed.connect(self._cli_history_down)
        row2.addWidget(self.cli_input, 1)
        self.cli_time_btn = QPushButton("Set time")
        self.cli_time_btn.setCursor(Qt.PointingHandCursor)
        self.cli_time_btn.setToolTip(
            "Send `time <now>` to the selected target so its clock "
            "follows this machine's clock")
        self.cli_time_btn.clicked.connect(self._cli_set_time)
        row2.addWidget(self.cli_time_btn)
        self.cli_send_btn = QPushButton("Send")
        self.cli_send_btn.setProperty("primary", "true")
        self.cli_send_btn.setCursor(Qt.PointingHandCursor)
        self.cli_send_btn.clicked.connect(self._cli_send)
        row2.addWidget(self.cli_send_btn)
        v.addLayout(row2)
        return frame

    # ------------------------------------------------------------------ #
    # contacts
    # ------------------------------------------------------------------ #
    def _on_contacts(self, contacts):
        if not isinstance(contacts, dict):
            return
        ping_data = self.ping_combo.currentData()
        cli_data = self.cli_combo.currentData()

        self.ping_combo.clear()
        self.cli_combo.clear()
        self.cli_combo.addItem("Local node", "")

        rows = []
        for key, contact in contacts.items():
            key = str(key)
            ctype = contact.get("type")
            name = str(contact.get("adv_name") or "").strip() or f"Node {key[:6]}"
            icon = _CONTACT_TYPE_ICONS.get(ctype, "")
            kind = _CONTACT_TYPE_NAMES.get(ctype, "node")
            label = f"{icon} {name} · {kind} · {key[:6]}".strip()
            rows.append((name.lower(), key, label))
        rows.sort()
        for _name, key, label in rows:
            self.ping_combo.addItem(label, key)
            self.cli_combo.addItem(label, key)

        pos = self.ping_combo.findData(ping_data)
        if pos >= 0:
            self.ping_combo.setCurrentIndex(pos)
        pos = self.cli_combo.findData(cli_data)
        if pos >= 0:
            self.cli_combo.setCurrentIndex(pos)

    # ------------------------------------------------------------------ #
    # node ping
    # ------------------------------------------------------------------ #
    def _on_connection_changed(self, connected):
        self._connected = connected
        if not self._probe_running:
            self.ping_run_btn.setEnabled(connected)
        if not self._cli_waiting:
            self.cli_send_btn.setEnabled(connected)
            self.cli_time_btn.setEnabled(connected)

    def _run_probe(self):
        key = self.ping_combo.currentData()
        if not key:
            self.ping_progress.setText(
                "no target selected — connect and load contacts first")
            return
        kind = self.probe_combo.currentData() or "auto"
        self._probe_running = True
        self.ping_run_btn.setEnabled(False)
        self.ping_cancel_btn.setVisible(True)
        self._clear_probe_result()
        self.backend.run_probe(key, kind)

    def _on_probe_progress(self, message):
        self.ping_progress.setText(str(message))

    def _on_probe_result(self, res):
        self._probe_running = False
        self.ping_run_btn.setEnabled(self._connected)
        self.ping_cancel_btn.setVisible(False)
        if not isinstance(res, dict):
            return
        if res.get("cancelled"):
            self._add_probe_result("cancelled", color="#fbbf24")
            return
        if res.get("error"):
            self._add_probe_result(f"probe failed: {res['error']}",
                                   color="#f87171")
            return
        ok = bool(res.get("ok"))
        head = ("✓ " if ok else "✗ ") + str(res.get("detail") or "")
        self._add_probe_result(head, color="#4ade80" if ok else "#f87171")
        kind = res.get("kind")
        if kind == "discover":
            for other in res.get("others") or []:
                snr = other.get("snr")
                suffix = (f" — SNR {snr:.1f} dB"
                          if isinstance(snr, (int, float)) else "")
                self._add_probe_result(
                    f"also heard: {other.get('name') or '?'}{suffix}",
                    muted=True)
        if kind == "status" and ok:
            self._render_status(res.get("status") or {})

    def _clear_probe_result(self):
        while self._probe_result_box.count():
            item = self._probe_result_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _add_probe_result(self, text, color=None, muted=False):
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if color:
            lbl.setStyleSheet(f"color: {color};")
        if muted:
            lbl.setProperty("muted", "true")
        self._probe_result_box.addWidget(lbl)
        return lbl

    def _render_status(self, status):
        title = QLabel("Status reply")
        title.setProperty("section", "true")
        self._probe_result_box.addWidget(title)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(4)
        row = 0
        for key, label, fmt in _STATUS_FIELDS:
            value = status.get(key)
            if value is None:
                continue
            try:
                text = fmt(value)
            except (TypeError, ValueError):
                text = str(value)
            name = QLabel(label)
            name.setProperty("muted", "true")
            val = QLabel(text)
            val.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(name, row, 0, Qt.AlignTop)
            grid.addWidget(val, row, 1)
            row += 1
        # container widget (not a bare nested layout): _clear_probe_result
        # only deleteLater()s item widgets, and deleting a widget takes its
        # children with it — a nested layout would leave the labels orphaned.
        container = QWidget()
        container.setLayout(grid)
        self._probe_result_box.addWidget(container)

    # ------------------------------------------------------------------ #
    # CLI console
    # ------------------------------------------------------------------ #
    def _cli_send(self):
        cmd = self.cli_input.text().strip()
        if not cmd or self._cli_waiting:
            return
        self.cli_input.clear()
        self._cli_history.append(cmd)
        self._cli_history_pos = len(self._cli_history)
        self._dispatch_cli(cmd)

    def _cli_set_time(self):
        if self._cli_waiting:
            return
        self._dispatch_cli(f"time {int(time.time())}")

    def _dispatch_cli(self, cmd):
        key = self.cli_combo.currentData()
        if not key:
            self.backend.run_local_cli(cmd)
        else:
            self._cli_waiting = True
            self.cli_send_btn.setEnabled(False)
            self.cli_time_btn.setEnabled(False)
            self.backend.send_remote_cli(key, cmd)

    def _cli_history_up(self):
        if not self._cli_history:
            return
        self._cli_history_pos = max(0, self._cli_history_pos - 1)
        self.cli_input.setText(self._cli_history[self._cli_history_pos])

    def _cli_history_down(self):
        if not self._cli_history:
            return
        self._cli_history_pos += 1
        if self._cli_history_pos >= len(self._cli_history):
            self._cli_history_pos = len(self._cli_history)
            self.cli_input.clear()
        else:
            self.cli_input.setText(self._cli_history[self._cli_history_pos])

    def _on_cli_output(self, entry):
        if not isinstance(entry, dict):
            return
        kind = str(entry.get("kind") or "reply")
        if kind != "cmd" and self._cli_waiting:
            self._cli_waiting = False
            self.cli_send_btn.setEnabled(self._connected)
            self.cli_time_btn.setEnabled(self._connected)
        self._append_cli(entry)

    def _append_cli(self, entry):
        kind = str(entry.get("kind") or "reply")
        target = html.escape(str(entry.get("target") or "?"))
        text = str(entry.get("text") or "")
        stamp = time.strftime("%H:%M:%S",
                              time.localtime(entry.get("ts") or time.time()))
        color = _CLI_KIND_COLORS.get(kind, "#c3c9d8")
        if kind == "cmd":
            body = (f'<span style="color:{color};font-weight:600;'
                    f'white-space:pre-wrap">» {html.escape(text)}</span>')
        else:
            body = (f'<span style="color:{color};white-space:pre-wrap">'
                    f'{html.escape(text) or "(empty)"}</span>')
        self.cli_view.appendHtml(
            f'<span style="color:#8b93a7">{stamp}</span> '
            f'<span style="color:#8b93a7">{target}</span> {body}')

    def _clear_cli_history(self):
        self.cli_view.clear()