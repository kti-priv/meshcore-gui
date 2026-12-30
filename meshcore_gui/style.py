"""Dark, modern QSS theme for the MeshCore GUI."""

import re

COLORS = {
    "window": "#0e1016",
    "sidebar": "#0b0d13",
    "panel": "#161923",
    "panel_alt": "#1d2230",
    "border": "#252b3b",
    "text": "#e6e9f0",
    "muted": "#8b93a7",
    "accent": "#2dd4bf",
    "accent_deep": "#0d9488",
    "danger": "#f87171",
    "danger_mid": "#b91c1c",
    "ok": "#4ade80",
    "warn": "#fbbf24",
    "bubble_in": "#222839",
}

_QSS = """
QWidget {
    background: @window;
    color: @text;
    font-family: "Segoe UI", "Noto Sans", "Ubuntu", "DejaVu Sans", sans-serif;
    font-size: 13px;
}
QLabel { background: transparent; }
QLabel[muted="true"] { color: @muted; }
QLabel[section="true"] {
    color: @muted;
    font-size: 10px;
    font-weight: 700;
    padding: 8px 4px 2px 4px;
}
QLabel[cardTitle="true"] {
    font-size: 14px;
    font-weight: 700;
    padding-bottom: 4px;
}
QLabel#appTitle { font-size: 19px; font-weight: 800; }
QLabel#chatTitle { font-size: 16px; font-weight: 700; }
QLabel#led {
    border-radius: 6px;
    background: @danger;
}

#sidebar {
    background: @sidebar;
    border-right: 1px solid @border;
}
QPushButton[navitem="true"] {
    background: transparent;
    border: none;
    border-radius: 10px;
    color: #aab2c5;
    padding: 10px 14px;
    text-align: left;
    font-size: 14px;
}
QPushButton[navitem="true"]:hover { background: rgba(255, 255, 255, 0.05); }
QPushButton[navitem="true"]:checked {
    background: rgba(45, 212, 191, 0.13);
    color: @accent;
    font-weight: 600;
}
QPushButton[navitem="true"]:disabled { color: #4c5364; }

#chatListPanel {
    background: @panel;
    border-right: 1px solid @border;
}

QListWidget {
    background: transparent;
    border: none;
}
QListWidget::item {
    background: transparent;
    border-radius: 8px;
    color: #c3c9d8;
    padding: 7px 10px;
    margin: 1px 4px;
}
QListWidget::item:hover { background: rgba(255, 255, 255, 0.04); }
QListWidget::item:selected {
    background: rgba(45, 212, 191, 0.14);
    color: @accent;
}

QLineEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: @panel_alt;
    border: 1px solid @border;
    border-radius: 8px;
    padding: 6px 10px;
    selection-background-color: @accent_deep;
    selection-color: #ffffff;
}
QLineEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QComboBox:focus, QComboBox:hover {
    border: 1px solid @accent;
}
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: @panel_alt;
    border: 1px solid @border;
    selection-background-color: @accent_deep;
}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {
    background: transparent;
    border: none;
    width: 16px;
}

QPushButton {
    background: @panel_alt;
    border: 1px solid @border;
    border-radius: 9px;
    padding: 7px 16px;
    color: @text;
}
QPushButton:hover { border: 1px solid @accent; }
QPushButton:disabled { color: #4c5364; }
QPushButton[primary="true"] {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 @accent, stop:1 @accent_deep);
    color: #052e26;
    border: none;
    font-weight: 700;
}
QPushButton[primary="true"]:hover { background: @accent; }
QPushButton[primary="true"]:disabled { background: @panel_alt; color: #4c5364; }
QPushButton[danger="true"] {
    background: transparent;
    border: 1px solid @danger;
    color: @danger;
}
QPushButton[danger="true"]:hover { background: rgba(248, 113, 113, 0.12); }
QPushButton#retry {
    background: transparent;
    border: 1px solid @border;
    color: @muted;
    padding: 3px 12px;
    border-radius: 7px;
    font-size: 11px;
}
QPushButton#disconnect {
    background: transparent;
    border: 1px solid @danger;
    color: @danger;
    padding: 3px 12px;
    border-radius: 7px;
    font-size: 11px;
}
QPushButton#disconnect:hover { background: rgba(248, 113, 113, 0.12); }

QPlainTextEdit#packetLog {
    background: @panel_alt;
    border: 1px solid @border;
    border-radius: 8px;
    padding: 8px 10px;
    font-family: "DejaVu Sans Mono", "Ubuntu Mono", "Noto Sans Mono", monospace;
    font-size: 11px;
    color: #c3c9d8;
}
QPlainTextEdit#packetLog:focus { border: 1px solid @border; }

QFrame[card="true"] {
    background: @panel;
    border: 1px solid @border;
    border-radius: 14px;
}

QScrollArea { background: transparent; border: none; }
#msgScroll QWidget { background: transparent; }

QLabel[dir="in"] {
    background: @bubble_in;
    color: @text;
    border-radius: 12px;
    padding: 8px 12px;
}
QLabel[dir="out"] {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 @accent, stop:1 @accent_deep);
    color: #ffffff;
    border-radius: 12px;
    padding: 8px 12px;
}
QLabel[dir="out"][failed="true"] {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 @danger_mid, stop:1 #7f1d1d);
    color: #ffffff;
    border-radius: 12px;
    padding: 8px 12px;
}
QCheckBox {
    background: transparent;
    color: @muted;
    spacing: 6px;
}
QCheckBox::indicator {
    width: 14px;
    height: 14px;
    border: 1px solid @border;
    border-radius: 4px;
    background: @panel_alt;
}
QCheckBox::indicator:checked {
    background: @accent_deep;
    border: 1px solid @accent;
}

QScrollBar:vertical { background: transparent; width: 9px; margin: 2px; }
QScrollBar::handle:vertical { background: #2a3040; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #39404f; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar:horizontal { background: transparent; height: 9px; margin: 2px; }
QScrollBar::handle:horizontal { background: #2a3040; border-radius: 4px; min-width: 30px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }

QMessageBox { background: @panel; }
QToolTip {
    background: @panel_alt;
    color: @text;
    border: 1px solid @border;
    padding: 4px 8px;
}
"""


def build_stylesheet() -> str:
    css = re.sub(r"@(\w+)@?", lambda m: COLORS.get(m.group(1), m.group(0)), _QSS)
    leftover = sorted(set(re.findall(r"@\w+", css)))
    if leftover:
        raise ValueError(f"unresolved stylesheet tokens: {leftover}")
    return css