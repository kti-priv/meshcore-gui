"""Main window: sidebar navigation over a page stack (no tabs)."""

from PySide6.QtWidgets import QHBoxLayout, QMainWindow, QStackedWidget, QWidget

from .chat_page import ChatPage
from .config_page import ConfigPage
from .diagnostics_page import DiagnosticsPage
from .sidebar import Sidebar
from .tools_page import ToolsPage


class MainWindow(QMainWindow):
    def __init__(self, backend, parent=None):
        super().__init__(parent)
        self.backend = backend
        self.setWindowTitle("MeshCore — companion radio")
        self.resize(1140, 720)

        root = QWidget()
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.sidebar = Sidebar()
        self.stack = QStackedWidget()
        self.chat_page = ChatPage(backend)
        self.config_page = ConfigPage(backend)
        self.diagnostics_page = DiagnosticsPage(backend)
        self.tools_page = ToolsPage(backend)
        self.stack.addWidget(self.chat_page)
        self.stack.addWidget(self.config_page)
        self.stack.addWidget(self.diagnostics_page)
        self.stack.addWidget(self.tools_page)

        layout.addWidget(self.sidebar)
        layout.addWidget(self.stack, 1)
        self.setCentralWidget(root)

        self.sidebar.page_selected.connect(self.stack.setCurrentIndex)
        self.sidebar.retry_requested.connect(self.connect_device)
        self.sidebar.disconnect_requested.connect(self.disconnect_device)

        backend.connection_changed.connect(self._on_connection_changed)
        backend.self_info.connect(self._on_self_info)

    # ------------------------------------------------------------------ #
    def connect_device(self):
        self.sidebar.set_status("connecting", "connecting…")
        self.backend.connect_device()

    def disconnect_device(self):
        self.sidebar.set_status("connecting", "disconnecting…")
        self.backend.disconnect_device()

    def _on_connection_changed(self, connected: bool):
        if connected:
            self.sidebar.set_status("connected", "connected")
        else:
            self.sidebar.set_status("offline", "offline")

    def _on_self_info(self, info: dict):
        name = info.get("name") if isinstance(info, dict) else None
        if name:
            self.sidebar.set_device_name(str(name))

    def closeEvent(self, event):
        self.backend.shutdown()
        super().closeEvent(event)