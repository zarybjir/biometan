"""Light / dark appearance."""
from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

LIGHT = {
    "window": "#f6f7f9", "base": "#ffffff", "alt": "#f1f4f8", "text": "#1f2933",
    "muted": "#61707f", "accent": "#1f6fb2", "border": "#d5dbe3", "button": "#ffffff",
    "highlight": "#d6e8f7", "highlight_text": "#10202f", "card": "#ffffff",
}
DARK = {
    "window": "#1e2227", "base": "#252a30", "alt": "#2b3138", "text": "#e3e7ec",
    "muted": "#9aa5b1", "accent": "#5aa9e6", "border": "#3a424b", "button": "#2b3138",
    "highlight": "#2f4a63", "highlight_text": "#ffffff", "card": "#252a30",
}


def colors(name: str) -> dict:
    return DARK if name == "dark" else LIGHT


def apply_theme(app: QApplication, name: str = "light") -> None:
    c = colors(name)
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(c["window"]))
    palette.setColor(QPalette.WindowText, QColor(c["text"]))
    palette.setColor(QPalette.Base, QColor(c["base"]))
    palette.setColor(QPalette.AlternateBase, QColor(c["alt"]))
    palette.setColor(QPalette.Text, QColor(c["text"]))
    palette.setColor(QPalette.Button, QColor(c["button"]))
    palette.setColor(QPalette.ButtonText, QColor(c["text"]))
    palette.setColor(QPalette.Highlight, QColor(c["highlight"]))
    palette.setColor(QPalette.HighlightedText, QColor(c["highlight_text"]))
    palette.setColor(QPalette.ToolTipBase, QColor(c["base"]))
    palette.setColor(QPalette.ToolTipText, QColor(c["text"]))
    palette.setColor(QPalette.PlaceholderText, QColor(c["muted"]))
    app.setPalette(palette)
    app.setStyleSheet(f"""
        QWidget {{ font-size: 10pt; }}
        QTabWidget::pane {{ border: 1px solid {c['border']}; top: -1px; background: {c['window']}; }}
        QTabBar::tab {{ padding: 7px 16px; border: 1px solid transparent; color: {c['muted']}; }}
        QTabBar::tab:selected {{ color: {c['text']}; border-bottom: 2px solid {c['accent']}; font-weight: 600; }}
        QTableView, QTreeWidget, QTableWidget {{ gridline-color: {c['border']};
            border: 1px solid {c['border']}; selection-background-color: {c['highlight']};
            selection-color: {c['highlight_text']}; }}
        QHeaderView::section {{ background: {c['alt']}; color: {c['text']}; padding: 4px 6px;
            border: none; border-right: 1px solid {c['border']}; border-bottom: 1px solid {c['border']}; }}
        QPushButton {{ padding: 5px 12px; border: 1px solid {c['border']}; border-radius: 4px;
            background: {c['button']}; }}
        QPushButton:hover {{ border-color: {c['accent']}; }}
        QPushButton:disabled {{ color: {c['muted']}; }}
        QPushButton[primary="true"] {{ background: {c['accent']}; color: white; border-color: {c['accent']}; }}
        QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{
            padding: 3px 5px; border: 1px solid {c['border']}; border-radius: 3px; background: {c['base']}; }}
        QGroupBox {{ border: 1px solid {c['border']}; border-radius: 4px; margin-top: 12px; padding-top: 6px; }}
        QGroupBox::title {{ subcontrol-origin: margin; left: 8px; padding: 0 4px; color: {c['muted']}; }}
        QFrame#card {{ background: {c['card']}; border: 1px solid {c['border']}; border-radius: 6px; }}
        QLabel#cardValue {{ font-size: 15pt; font-weight: 600; }}
        QLabel#cardTitle, QLabel#muted {{ color: {c['muted']}; }}
        QLabel#sectionTitle {{ font-weight: 600; font-size: 11pt; }}
    """)
