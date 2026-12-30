"""Left navigation rail: page selection plus link/device status."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

_LED_COLORS = {
    "connected": "#4ade80",
    "connecting": "#fbbf24",
    "offline": "#f87171",
}


class Sidebar(QWidget):
    page_selected = Signal(int)
    retry_requested = Signal()
    disconnect_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setFixedWidth(212)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 18, 14, 14)
        lay.setSpacing(4)

        title = QLabel("MeshCore")
        title.setObjectName("appTitle")
        subtitle = QLabel("companion radio")
        subtitle.setProperty("muted", "true")
        lay.addWidget(title)
        lay.addWidget(subtitle)
        lay.addSpacing(20)

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._nav = []
        pages = [
            ("Chats", "\U0001f4ac", True),
            ("My Node", "\u2699\ufe0f", True),
            ("Diagnostics", "\U0001f4ca", True),
            ("Tools", "\U0001f6e0\ufe0f", True),
            ("Map", "\U0001f5fa\ufe0f", False),
        ]
        for index, (label, icon, enabled) in enumerate(pages):
            btn = QPushButton(f"{icon}   {label}")
            btn.setProperty("navitem", "true")
            btn.setCheckable(True)
            btn.setEnabled(enabled)
            btn.setCursor(Qt.PointingHandCursor)
            if not enabled:
                btn.setToolTip("Node map — planned next")
            self._group.addButton(btn, index)
            btn.clicked.connect(
                lambda _checked=False, i=index: self.page_selected.emit(i)
            )
            lay.addWidget(btn)
            self._nav.append(btn)
        self._nav[0].setChecked(True)

        lay.addStretch(1)

        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self._led = QLabel()
        self._led.setObjectName("led")
        self._led.setFixedSize(12, 12)
        self._status_text = QLabel("starting…")
        self._status_text.setProperty("muted", "true")
        status_row.addWidget(self._led)
        status_row.addWidget(self._status_text)
        status_row.addStretch(1)
        lay.addLayout(status_row)

        self._device_name = QLabel("")
        self._device_name.setProperty("muted", "true")
        self._device_name.setWordWrap(True)
        lay.addWidget(self._device_name)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self._retry = QPushButton("Connect")
        self._retry.setObjectName("retry")
        self._retry.setCursor(Qt.PointingHandCursor)
        self._retry.setVisible(False)
        self._retry.clicked.connect(self.retry_requested.emit)
        self._disconnect = QPushButton("Disconnect")
        self._disconnect.setObjectName("disconnect")
        self._disconnect.setCursor(Qt.PointingHandCursor)
        self._disconnect.setVisible(False)
        self._disconnect.setToolTip("Drop the BLE link so another client can connect")
        self._disconnect.clicked.connect(self.disconnect_requested.emit)
        btn_row.addWidget(self._retry)
        btn_row.addWidget(self._disconnect)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        self.set_status("connecting", "starting…")

    # ------------------------------------------------------------------ #
    def set_active(self, index: int):
        if 0 <= index < len(self._nav):
            self._nav[index].setChecked(True)

    def set_status(self, state: str, text: str):
        color = _LED_COLORS.get(state, _LED_COLORS["offline"])
        self._led.setStyleSheet(f"background: {color}; border-radius: 6px;")
        self._status_text.setText(text)
        self._retry.setVisible(state == "offline")
        self._disconnect.setVisible(state == "connected")

    def set_device_name(self, name: str):
        self._device_name.setText(name or "")