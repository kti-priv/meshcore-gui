"""Diagnostics page: live radio/packet/core stats, an on-device RF check and a packet log."""

import html
import time

from PySide6.QtCore import Qt, QTimer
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
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .backend import MeshBackend

_POLL_INTERVAL_MS = 5000
_MAX_EVENT_LINES = 20
_TEXT_CLIP = 60
_MAX_LOG_LINES = 500
_LOG_COLORS = {
    "RX DM": "#4ade80",
    "RX chan": "#4ade80",
    "RX ACK": "#fbbf24",
    "RX advert": "#60a5fa",
    "RX path": "#60a5fa",
    "RX contact": "#60a5fa",
    "RX sync": "#8b93a7",
    "RX raw": "#8b93a7",
    "TX DM": "#2dd4bf",
    "TX chan": "#2dd4bf",
    "TX CLI": "#2dd4bf",
}


def _fmt_num(value):
    if isinstance(value, float):
        return str(int(value)) if abs(value - round(value)) < 1e-9 else f"{value:.1f}"
    return str(value)


def _fmt_signed(value):
    if isinstance(value, float):
        return f"{value:+.1f}"
    return f"{value:+d}"


def _fmt_dur(secs):
    try:
        secs = int(secs)
    except (TypeError, ValueError):
        return "—"
    if secs < 0:
        return "—"
    if secs < 60:
        return f"{secs} s"
    if secs < 3600:
        return f"{secs // 60} m {secs % 60} s"
    if secs < 86400:
        return f"{secs // 3600} h {(secs % 3600) // 60} m"
    return f"{secs // 86400} d {(secs % 86400) // 3600} h"


class DiagnosticsPage(QWidget):
    def __init__(self, backend: MeshBackend, parent=None):
        super().__init__(parent)
        self.backend = backend
        self._connected = False
        self._running = False
        self.info_values = {}
        self._log_total = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        canvas = QWidget()
        v = QVBoxLayout(canvas)
        v.setContentsMargins(20, 16, 20, 20)
        v.setSpacing(14)

        header = QLabel("Diagnostics")
        header.setObjectName("chatTitle")
        sub = QLabel("Live radio counters, an on-device RF check and a mesh packet log")
        sub.setProperty("muted", "true")
        v.addWidget(header)
        v.addWidget(sub)

        v.addWidget(self._build_stats_card("Radio", "radio", [
            ("noise_floor", "Noise floor"),
            ("last_rssi", "Last RSSI"),
            ("last_snr", "Last SNR"),
            ("tx_air_secs", "TX airtime"),
            ("rx_air_secs", "RX airtime"),
        ]))
        v.addWidget(self._build_stats_card("Packets", "packets", [
            ("recv", "Received"),
            ("sent", "Sent"),
            ("flood_tx", "Flood TX"),
            ("direct_tx", "Direct TX"),
            ("flood_rx", "Flood RX"),
            ("direct_rx", "Direct RX"),
            ("recv_errors", "RX errors"),
        ]))
        v.addWidget(self._build_stats_card("Node", "core", [
            ("battery_mv", "Battery"),
            ("uptime_secs", "Uptime"),
            ("errors", "Errors"),
            ("queue_len", "Queue length"),
        ]))
        v.addWidget(self._build_rf_check_card())
        v.addWidget(self._build_packet_log_card())
        v.addStretch(1)

        scroll.setWidget(canvas)
        outer.addWidget(scroll)

        backend.stats_updated.connect(self._on_stats)
        backend.connection_changed.connect(self._on_connection_changed)
        backend.channels_loaded.connect(self._on_channels_loaded)
        backend.rf_check_progress.connect(self._on_rf_progress)
        backend.rf_check_result.connect(self._on_rf_result)
        backend.packet_log.connect(self._on_packet_log)

        self.run_btn.setEnabled(False)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(_POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_stats)
        self._poll_timer.start()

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

    def _build_stats_card(self, title, kind, rows):
        frame, v = self._card(title)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        for row, (key, label) in enumerate(rows):
            name = QLabel(label)
            name.setProperty("muted", "true")
            value = QLabel("—")
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(name, row, 0, Qt.AlignTop)
            grid.addWidget(value, row, 1)
            self.info_values[f"{kind}.{key}"] = value
        v.addLayout(grid)
        return frame

    def _build_rf_check_card(self):
        frame, v = self._card("RF check")
        expl = QLabel(
            "Listens for mesh traffic, sends one test message, waits for replies, "
            "then compares the radio/packet counters before and after."
        )
        expl.setProperty("muted", "true")
        expl.setWordWrap(True)
        v.addWidget(expl)

        self.chan_combo = QComboBox()
        self.chan_combo.setMinimumWidth(180)
        self.listen_spin = QSpinBox()
        self.listen_spin.setRange(5, 600)
        self.listen_spin.setValue(60)
        self.listen_spin.setSuffix(" s listen")
        self.wait_spin = QSpinBox()
        self.wait_spin.setRange(5, 600)
        self.wait_spin.setValue(45)
        self.wait_spin.setSuffix(" s reply wait")
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        name_lbl = QLabel("Channel")
        name_lbl.setProperty("muted", "true")
        row1.addWidget(name_lbl)
        row1.addWidget(self.chan_combo, 1)
        row1.addWidget(self.listen_spin)
        row1.addWidget(self.wait_spin)
        v.addLayout(row1)

        self.msg_edit = QLineEdit("Ping")
        self.run_btn = QPushButton("Run RF check")
        self.run_btn.setProperty("primary", "true")
        self.run_btn.setCursor(Qt.PointingHandCursor)
        self.run_btn.clicked.connect(self._run_check)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("danger", "true")
        self.cancel_btn.setCursor(Qt.PointingHandCursor)
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self.backend.cancel_rf_check)
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        msg_lbl = QLabel("Message")
        msg_lbl.setProperty("muted", "true")
        row2.addWidget(msg_lbl)
        row2.addWidget(self.msg_edit, 1)
        row2.addWidget(self.run_btn)
        row2.addWidget(self.cancel_btn)
        v.addLayout(row2)

        self.progress = QLabel("")
        self.progress.setProperty("muted", "true")
        self.progress.setWordWrap(True)
        v.addWidget(self.progress)

        self.result_box = QVBoxLayout()
        self.result_box.setSpacing(2)
        v.addLayout(self.result_box)
        return frame

    def _build_packet_log_card(self):
        frame, v = self._card("Packet log")
        expl = QLabel(
            "Live feed of the mesh traffic the node reports — received DMs and "
            "channel messages, adverts, path updates, ACKs and messages sent "
            "over the companion link. Newest at the bottom; last "
            f"{_MAX_LOG_LINES} entries are kept."
        )
        expl.setProperty("muted", "true")
        expl.setWordWrap(True)
        v.addWidget(expl)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.log_count = QLabel("no entries yet")
        self.log_count.setProperty("muted", "true")
        row.addWidget(self.log_count)
        row.addStretch(1)
        self.log_clear_btn = QPushButton("Clear")
        self.log_clear_btn.setObjectName("retry")
        self.log_clear_btn.setCursor(Qt.PointingHandCursor)
        self.log_clear_btn.setToolTip("Drop all logged entries")
        self.log_clear_btn.clicked.connect(self._clear_packet_log)
        row.addWidget(self.log_clear_btn)
        v.addLayout(row)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("packetLog")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(_MAX_LOG_LINES)
        self.log_view.setMinimumHeight(220)
        self.log_view.setFrameShape(QFrame.NoFrame)
        v.addWidget(self.log_view)
        return frame

    # ------------------------------------------------------------------ #
    # stats display
    # ------------------------------------------------------------------ #
    def _fmt_stat(self, kind, key, value):
        if value is None:
            return "n/a"
        if key == "last_snr":
            return f"{float(value):.1f} dB"
        if key in ("noise_floor", "last_rssi"):
            return f"{value} dBm"
        if key in ("tx_air_secs", "rx_air_secs", "uptime_secs"):
            return _fmt_dur(value)
        if key == "battery_mv":
            return f"{value} mV"
        return _fmt_num(value)

    def _on_stats(self, stats):
        if not isinstance(stats, dict):
            return
        for kind, payload in stats.items():
            if not isinstance(payload, dict):
                continue
            for key, value in payload.items():
                widget = self.info_values.get(f"{kind}.{key}")
                if widget is not None:
                    widget.setText(self._fmt_stat(kind, key, value))

    def _poll_stats(self):
        if self._connected and not self._running:
            self.backend.refresh_stats()

    def _on_connection_changed(self, connected):
        self._connected = connected
        self.run_btn.setEnabled(connected and not self._running)
        self._append_log("SYS", "link up" if connected else "link down",
                         color="#4ade80" if connected else "#f87171")
        if connected:
            self.backend.refresh_stats()

    def _on_channels_loaded(self, channels):
        self.chan_combo.clear()
        for i, chan in enumerate(channels):
            name = (chan.get("channel_name") or "").strip()
            if name:
                self.chan_combo.addItem(name, chan.get("channel_idx", i))

    # ------------------------------------------------------------------ #
    # RF check
    # ------------------------------------------------------------------ #
    def _run_check(self):
        text = self.msg_edit.text().strip() or "Ping"
        idx = self.chan_combo.currentData()
        if idx is None:
            self.progress.setText("no named channel available — refresh node data first")
            return
        self._running = True
        self.run_btn.setEnabled(False)
        self.cancel_btn.setVisible(True)
        self._clear_result()
        self.backend.run_rf_check(idx, text, self.listen_spin.value(), self.wait_spin.value())

    def _on_rf_progress(self, message):
        self.progress.setText(str(message))

    def _on_rf_result(self, res):
        self._running = False
        self.run_btn.setEnabled(self._connected)
        self.cancel_btn.setVisible(False)
        if not isinstance(res, dict):
            return
        if res.get("error"):
            self._add_result(f"RF check failed: {res['error']}", color="#f87171")
            return
        self._render_result(res)

    def _clear_result(self):
        while self.result_box.count():
            item = self.result_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _add_result(self, text, color=None, muted=False):
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        if color:
            lbl.setStyleSheet(f"color: {color};")
        if muted:
            lbl.setProperty("muted", "true")
        self.result_box.addWidget(lbl)
        return lbl

    def _render_result(self, res):
        events = res.get("events") or []
        t1 = res.get("t1") or {}
        deltas = {row.get("key"): row for row in res.get("deltas") or []}

        hints = []
        if res.get("cancelled"):
            hints.append(("cancelled by user", "#fbbf24"))
            hints.append((f"{len(events)} mesh event(s) seen before cancel", "#8b93a7"))
        else:
            nf = (t1.get("radio") or {}).get("noise_floor")
            if isinstance(nf, (int, float)):
                if nf > -110:
                    hints.append((f"noise floor high: {nf} dBm (a healthy node sits near -120)", "#fbbf24"))
                else:
                    hints.append((f"noise floor {nf} dBm", "#4ade80"))
            if res.get("sent_ok"):
                tx = deltas.get("sent") or {}
                if tx.get("delta"):
                    hints.append((f"TX ok: sent counter {_fmt_signed(tx['delta'])}", "#4ade80"))
                else:
                    hints.append(("TX counter did not move — message may not have left the radio", "#f87171"))
            else:
                hints.append(("test message was not accepted by the device", "#f87171"))
            rx = deltas.get("recv") or {}
            rx_delta = rx.get("delta")
            if isinstance(rx_delta, (int, float)) and rx_delta > 0:
                hints.append((f"received {_fmt_num(rx_delta)} packet(s) during the check", "#4ade80"))
            else:
                hints.append(("no packets decoded during the check (recv unchanged)", "#f87171"))
            hints.append((f"{len(events)} mesh event(s) during the check",
                          "#e6e9f0" if events else "#8b93a7"))

        for text, color in hints:
            self._add_result(text, color=color)

        title = QLabel("Counters (T0 → T1)")
        title.setProperty("section", "true")
        self.result_box.addWidget(title)
        for row in res.get("deltas") or []:
            text = (f"{row.get('kind')}.{row.get('key')}:  "
                    f"{_fmt_num(row.get('before'))} → {_fmt_num(row.get('after'))}")
            delta = row.get("delta")
            if delta:
                text += f"  ({_fmt_signed(delta)})"
            lbl = self._add_result(text, color="#2dd4bf" if delta else None,
                                   muted=not delta)

        if events:
            title2 = QLabel(f"Mesh events ({len(events)})")
            title2.setProperty("section", "true")
            self.result_box.addWidget(title2)
            for ts, name, payload in events[:_MAX_EVENT_LINES]:
                stamp = time.strftime("%H:%M:%S", time.localtime(ts))
                detail = self._event_detail(payload)
                self._add_result(f"{stamp}  {name}  {detail}".rstrip(), muted=True)
            if len(events) > _MAX_EVENT_LINES:
                self._add_result(f"… {len(events) - _MAX_EVENT_LINES} more", muted=True)

    @staticmethod
    def _event_detail(payload):
        if not isinstance(payload, dict):
            return ""
        bits = []
        adv = payload.get("adv_name") or payload.get("name")
        if adv:
            bits.append(str(adv))
        text = payload.get("text")
        if text:
            text = str(text)
            bits.append(text[:_TEXT_CLIP] + ("…" if len(text) > _TEXT_CLIP else ""))
        prefix = payload.get("pubkey_prefix")
        if prefix:
            bits.append(str(prefix))
        return " · ".join(bits)

    # ------------------------------------------------------------------ #
    # packet log
    # ------------------------------------------------------------------ #
    def _on_packet_log(self, entry):
        if not isinstance(entry, dict):
            return
        self._append_log(str(entry.get("kind") or "?"),
                         str(entry.get("text") or ""),
                         ts=entry.get("ts"))

    def _append_log(self, kind, text, color=None, ts=None):
        stamp = time.strftime("%H:%M:%S", time.localtime(ts or time.time()))
        color = color or _LOG_COLORS.get(kind, "#4ade80")
        bar = self.log_view.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4
        self.log_view.appendHtml(
            f'<span style="color:#8b93a7">{stamp}</span> '
            f'<span style="color:{color};font-weight:600">{html.escape(kind)}</span> '
            f'<span style="color:#c3c9d8">{html.escape(text)}</span>')
        if at_bottom:
            bar.setValue(bar.maximum())
        self._log_total += 1
        self.log_count.setText(
            f"{self._log_total} {'entry' if self._log_total == 1 else 'entries'}")

    def _clear_packet_log(self):
        self.log_view.clear()
        self._log_total = 0
        self.log_count.setText("no entries yet")