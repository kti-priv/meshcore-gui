"""Node configuration page: device info card + editable settings."""

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .backend import MeshBackend


class ConfigPage(QWidget):
    def __init__(self, backend: MeshBackend, parent=None):
        super().__init__(parent)
        self.backend = backend
        self._name_dirty = False
        self._loc_dirty = False
        self._radio_dirty = False
        self._connected = False
        self.info_values = {}
        self._actions = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        canvas = QWidget()
        v = QVBoxLayout(canvas)
        v.setContentsMargins(20, 16, 20, 20)
        v.setSpacing(14)

        header = QLabel("Node configuration")
        header.setObjectName("chatTitle")
        sub = QLabel("Info and settings for the connected companion node")
        sub.setProperty("muted", "true")
        v.addWidget(header)
        v.addWidget(sub)

        v.addWidget(self._build_info_card())
        v.addWidget(self._build_identity_card())
        v.addWidget(self._build_radio_card())
        v.addWidget(self._build_maintenance_card())

        self.cmd_status = QLabel("")
        self.cmd_status.setProperty("muted", "true")
        v.addWidget(self.cmd_status)
        v.addStretch(1)

        scroll.setWidget(canvas)
        outer.addWidget(scroll)

        self._set_connected(False)
        self._set_info("mac", self.backend.address)

        backend.self_info.connect(self._on_self_info)
        backend.device_info.connect(self._on_device_info)
        backend.battery.connect(self._on_battery)
        backend.device_time.connect(self._on_device_time)
        backend.command_result.connect(self._on_command_result)
        backend.connection_changed.connect(self._set_connected)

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

    def _build_info_card(self):
        frame, v = self._card("This node")
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        rows = [
            ("name", "Name"),
            ("mac", "MAC"),
            ("public_key", "Public key"),
            ("firmware", "Firmware"),
            ("manufacturer", "Manufacturer"),
            ("build_date", "Build date"),
            ("battery", "Battery"),
            ("time", "Device time"),
            ("coords", "Position"),
            ("radio", "Radio"),
            ("tx_power", "TX power"),
            ("repeat", "Repeat enabled"),
            ("path_hash", "Path hash mode"),
            ("limits", "Limits"),
        ]
        for row, (key, label) in enumerate(rows):
            name = QLabel(label)
            name.setProperty("muted", "true")
            value = QLabel("—")
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            value.setWordWrap(True)
            grid.addWidget(name, row, 0, Qt.AlignTop)
            grid.addWidget(value, row, 1)
            self.info_values[key] = value
        v.addLayout(grid)
        return frame

    def _labeled_row(self, parent_layout, label, *widgets):
        row = QHBoxLayout()
        row.setSpacing(8)
        name = QLabel(label)
        name.setProperty("muted", "true")
        name.setFixedWidth(110)
        row.addWidget(name)
        for w in widgets:
            row.addWidget(w)
        row.addStretch(1)
        parent_layout.addLayout(row)
        return row

    def _button(self, text, slot, primary=False, danger=False):
        btn = QPushButton(text)
        btn.setCursor(Qt.PointingHandCursor)
        if primary:
            btn.setProperty("primary", "true")
        if danger:
            btn.setProperty("danger", "true")
        btn.clicked.connect(slot)
        self._actions.append(btn)
        return btn

    def _build_identity_card(self):
        frame, v = self._card("Identity & location")

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Node name (advertised)")
        self.name_edit.textEdited.connect(self._mark_name_dirty)
        self._labeled_row(v, "Node name", self.name_edit,
                          self._button("Apply name", self._apply_name, primary=True))

        self.lat_spin = QDoubleSpinBox()
        self.lat_spin.setRange(-90.0, 90.0)
        self.lat_spin.setDecimals(6)
        self.lat_spin.setStepType(QDoubleSpinBox.AdaptiveDecimalStepType)
        self.lat_spin.valueChanged.connect(lambda *_: self._mark_loc_dirty())
        self.lon_spin = QDoubleSpinBox()
        self.lon_spin.setRange(-180.0, 180.0)
        self.lon_spin.setDecimals(6)
        self.lon_spin.setStepType(QDoubleSpinBox.AdaptiveDecimalStepType)
        self.lon_spin.valueChanged.connect(lambda *_: self._mark_loc_dirty())
        self._labeled_row(v, "Coordinates", QLabel("lat"), self.lat_spin,
                          QLabel("lon"), self.lon_spin,
                          self._button("Apply position", self._apply_coords))
        return frame

    def _build_radio_card(self):
        frame, v = self._card("Radio")

        self.tx_power_spin = QSpinBox()
        self.tx_power_spin.setRange(0, 30)
        self.tx_power_spin.valueChanged.connect(lambda *_: self._mark_radio_dirty())
        self._labeled_row(v, "TX power", self.tx_power_spin,
                          self._button("Apply TX power", self._apply_tx_power))

        self.freq_spin = QDoubleSpinBox()
        self.freq_spin.setRange(100.0, 1000.0)
        self.freq_spin.setDecimals(4)
        self.freq_spin.setSuffix(" MHz")
        self.freq_spin.valueChanged.connect(lambda *_: self._mark_radio_dirty())
        self.bw_spin = QDoubleSpinBox()
        self.bw_spin.setRange(1.0, 500.0)
        self.bw_spin.setDecimals(3)
        self.bw_spin.setSuffix(" kHz")
        self.bw_spin.valueChanged.connect(lambda *_: self._mark_radio_dirty())
        self.sf_spin = QSpinBox()
        self.sf_spin.setRange(5, 12)
        self.sf_spin.valueChanged.connect(lambda *_: self._mark_radio_dirty())
        self.cr_combo = QComboBox()
        for cr in (5, 6, 7, 8):
            self.cr_combo.addItem(f"4/{cr}", cr)
        self.cr_combo.currentIndexChanged.connect(lambda *_: self._mark_radio_dirty())
        self._labeled_row(v, "Frequency", self.freq_spin, QLabel("BW"), self.bw_spin,
                          QLabel("SF"), self.sf_spin, QLabel("CR"), self.cr_combo)
        self._labeled_row(v, "", self._button("Apply radio params", self._apply_radio,
                                              primary=True))

        warn = QLabel("Changing radio params can take the node off-air until peers match.")
        warn.setProperty("muted", "true")
        warn.setWordWrap(True)
        v.addWidget(warn)
        return frame

    def _build_maintenance_card(self):
        frame, v = self._card("Maintenance")
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self._button("Refresh device data",
                                   lambda: self.backend.refresh_device_data()))
        row.addWidget(self._button("Reboot node", self._reboot, danger=True))
        row.addStretch(1)
        v.addLayout(row)
        return frame

    # ------------------------------------------------------------------ #
    # dirty flags (stop prefill from clobbering user edits)
    # ------------------------------------------------------------------ #
    def _mark_name_dirty(self, _text=""):
        self._name_dirty = True

    def _mark_loc_dirty(self, *_):
        self._loc_dirty = True

    def _mark_radio_dirty(self, *_):
        self._radio_dirty = True

    # ------------------------------------------------------------------ #
    # actions
    # ------------------------------------------------------------------ #
    def _apply_name(self):
        name = self.name_edit.text().strip()
        if not name:
            self.cmd_status.setText("name is empty")
            return
        self.backend.set_device_name(name)
        self._name_dirty = False

    def _apply_coords(self):
        self.backend.set_device_coords(self.lat_spin.value(), self.lon_spin.value())
        self._loc_dirty = False

    def _apply_tx_power(self):
        self.backend.set_tx_power(self.tx_power_spin.value())

    def _apply_radio(self):
        self.backend.set_radio_params(
            self.freq_spin.value(),
            self.bw_spin.value(),
            self.sf_spin.value(),
            self.cr_combo.currentData(),
        )
        self._radio_dirty = False

    def _reboot(self):
        answer = QMessageBox.question(
            self,
            "Reboot node",
            "Reboot the companion node now?\nThe BLE link will drop and reconnect.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.backend.reboot_device()

    def _set_connected(self, connected: bool):
        self._connected = connected
        for btn in self._actions:
            btn.setEnabled(connected)

    # ------------------------------------------------------------------ #
    # backend signal handlers
    # ------------------------------------------------------------------ #
    def _set_info(self, key, text):
        widget = self.info_values.get(key)
        if widget is not None and text:
            widget.setText(str(text))

    def _on_self_info(self, info):
        if not isinstance(info, dict):
            return
        self._set_info("name", info.get("name"))
        pk = str(info.get("public_key", ""))
        if pk:
            self._set_info("public_key", f"{pk[:10]}…{pk[-6:]}")
        lat, lon = info.get("adv_lat"), info.get("adv_lon")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            self._set_info("coords", f"{lat:.6f}, {lon:.6f}")
        freq, bw = info.get("radio_freq"), info.get("radio_bw")
        sf, cr = info.get("radio_sf"), info.get("radio_cr")
        if freq is not None:
            self._set_info("radio", f"{freq} MHz · {bw} kHz · SF{sf} · CR 4/{cr}")
        tp = info.get("tx_power")
        if isinstance(tp, int):
            self._set_info("tx_power", f"{tp} (max {info.get('max_tx_power', '?')})")

        if not self._name_dirty and info.get("name"):
            self.name_edit.setText(str(info["name"]))
        if not self._loc_dirty:
            if isinstance(lat, (int, float)) and lat:
                self.lat_spin.setValue(float(lat))
            if isinstance(lon, (int, float)) and lon:
                self.lon_spin.setValue(float(lon))
        if not self._radio_dirty:
            mx = info.get("max_tx_power")
            if isinstance(mx, int) and mx > 0:
                self.tx_power_spin.setMaximum(mx)
            if isinstance(tp, int):
                self.tx_power_spin.setValue(tp)
            if isinstance(freq, (int, float)) and freq:
                self.freq_spin.setValue(float(freq))
            if isinstance(bw, (int, float)) and bw:
                self.bw_spin.setValue(float(bw))
            if isinstance(sf, int) and 5 <= sf <= 12:
                self.sf_spin.setValue(sf)
            if isinstance(cr, int) and 5 <= cr <= 8:
                self.cr_combo.setCurrentIndex(cr - 5)

    def _on_device_info(self, info):
        if not isinstance(info, dict):
            return
        self._set_info("firmware", info.get("firmware_version"))
        self._set_info("manufacturer", info.get("manufacturer"))
        self._set_info("build_date", info.get("build_date"))
        if "repeat_enabled" in info:
            self._set_info("repeat", "yes" if info["repeat_enabled"] else "no")
        if "path_hash_mode" in info:
            self._set_info("path_hash", str(info["path_hash_mode"]))
        mc_, ch = info.get("max_contacts"), info.get("max_group_channels")
        if mc_ or ch:
            self._set_info("limits", f"{mc_} contacts · {ch} channels")

    def _on_battery(self, battery):
        level = battery.get("level") if isinstance(battery, dict) else None
        if not isinstance(level, (int, float)):
            return
        pct = max(0, min(100, round((level - 3300) / (4200 - 3300) * 100)))
        self._set_info("battery", f"{level} mV (~{pct}%)")

    def _on_device_time(self, epoch):
        if epoch:
            self._set_info("time", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch)))

    def _on_command_result(self, label, ok, detail):
        color = "#4ade80" if ok else "#f87171"
        self.cmd_status.setStyleSheet(f"color: {color};")
        self.cmd_status.setText(f"{label}: {detail}")