"""Light / dark appearance: clean, flat style with one accent colour."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QAbstractItemView, QApplication, QTableView, QTreeView

LIGHT = {
    "window": "#f4f6f9", "surface": "#ffffff", "surface_alt": "#f8fafc", "text": "#111827",
    "muted": "#6b7280", "faint": "#9ca3af", "border": "#e5e7eb", "border_strong": "#d1d5db",
    "accent": "#2563eb", "accent_hover": "#1d4ed8", "accent_soft": "#e8f0fe", "accent_text": "#1e40af",
    "hover": "#f3f4f6", "danger": "#dc2626", "danger_soft": "#fef2f2", "header": "#ffffff",
}
DARK = {
    "window": "#0f1115", "surface": "#171a21", "surface_alt": "#1c2029", "text": "#e5e7eb",
    "muted": "#9ca3af", "faint": "#6b7280", "border": "#262b36", "border_strong": "#343a46",
    "accent": "#3b82f6", "accent_hover": "#60a5fa", "accent_soft": "#1e2a44", "accent_text": "#bfdbfe",
    "hover": "#20242e", "danger": "#f87171", "danger_soft": "#2a1717", "header": "#171a21",
}

ICONS = (Path(__file__).resolve().parent / "icons").as_posix()

FONT_CANDIDATES = ["Segoe UI Variable Text", "Segoe UI", "Inter", "SF Pro Text", "Helvetica Neue",
                   "Noto Sans", "DejaVu Sans"]


def colors(name: str) -> dict:
    return DARK if name == "dark" else LIGHT


def _font() -> QFont:
    families = set(QFontDatabase.families())
    for family in FONT_CANDIDATES:
        if family in families:
            font = QFont(family)
            break
    else:
        font = QFont()
    font.setPointSizeF(10)
    return font


def smooth_scroll(view: QAbstractItemView) -> None:
    """Scroll by pixels, not by whole rows / columns (the view does not jump)."""
    view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
    view.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    view.horizontalScrollBar().setSingleStep(20)


def style_table(view: QAbstractItemView, row_height: int = 32) -> None:
    """Flat table: no grid, taller rows, whole-row selection, smooth scrolling."""
    smooth_scroll(view)
    # Windows gives item views their own (smaller) font; use the application font everywhere
    view.setFont(QApplication.font())
    view.setAlternatingRowColors(False)
    view.setSelectionBehavior(QAbstractItemView.SelectRows)
    view.setMouseTracking(True)
    if isinstance(view, QTableView):
        view.setShowGrid(False)
        view.verticalHeader().setVisible(False)
        view.verticalHeader().setDefaultSectionSize(row_height)
        view.verticalHeader().setMinimumSectionSize(row_height)
        header = view.horizontalHeader()
    elif isinstance(view, QTreeView):
        view.setUniformRowHeights(True)
        view.setIndentation(0)
        # same row height as the tables (trees have no vertical header to set it)
        view.setStyleSheet(f"QTreeView::item {{ min-height: {row_height - 1}px; }}")
        header = view.header()
    else:
        return
    header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    header.setHighlightSections(False)
    header.setMinimumSectionSize(40)
    # column widths from the first rows only; measuring every row of a large sheet takes seconds
    header.setResizeContentsPrecision(60)


def apply_theme(app: QApplication, name: str = "light") -> None:
    c = colors(name)
    app.setStyle("Fusion")
    app.setFont(_font())
    palette = QPalette()
    for role, key in ((QPalette.Window, "window"), (QPalette.WindowText, "text"), (QPalette.Base, "surface"),
                      (QPalette.AlternateBase, "surface_alt"), (QPalette.Text, "text"),
                      (QPalette.Button, "surface"), (QPalette.ButtonText, "text"),
                      (QPalette.Highlight, "accent_soft"), (QPalette.HighlightedText, "accent_text"),
                      (QPalette.ToolTipBase, "surface"), (QPalette.ToolTipText, "text"),
                      (QPalette.PlaceholderText, "faint"), (QPalette.Mid, "border"),
                      (QPalette.Light, "surface"), (QPalette.Midlight, "border"), (QPalette.Dark, "border_strong")):
        palette.setColor(role, QColor(c[key]))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor(c["faint"]))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(c["faint"]))
    palette.setColor(QPalette.Disabled, QPalette.WindowText, QColor(c["faint"]))
    app.setPalette(palette)
    app.setStyleSheet(f"""
        QMainWindow, QWidget#page {{ background: {c['window']}; }}
        QToolTip {{ background: {c['surface']}; color: {c['text']}; border: 1px solid {c['border']};
            padding: 6px 8px; border-radius: 6px; }}

        /* ---- header and navigation ---- */
        QWidget#appHeader {{ background: {c['header']}; border-bottom: 1px solid {c['border']}; }}
        QLabel#appTitle {{ font-size: 13pt; font-weight: 600; color: {c['text']}; }}
        QLabel#appSubtitle {{ color: {c['muted']}; }}
        QTabBar {{ background: {c['header']}; }}
        QTabBar::tab {{ background: transparent; color: {c['muted']}; padding: 12px 16px 10px 16px;
            margin-right: 2px; border: none; border-bottom: 2px solid transparent; font-weight: 500; }}
        QTabBar::tab:hover {{ color: {c['text']}; }}
        QTabBar::tab:selected {{ color: {c['accent']}; border-bottom: 2px solid {c['accent']}; }}

        /* ---- buttons ---- */
        QPushButton {{ background: {c['surface']}; color: {c['text']}; border: 1px solid {c['border_strong']};
            border-radius: 7px; padding: 6px 14px; min-height: 20px; font-weight: 500; }}
        QPushButton:hover {{ background: {c['hover']}; }}
        QPushButton:pressed {{ background: {c['border']}; }}
        QPushButton:disabled {{ color: {c['faint']}; background: {c['surface_alt']}; border-color: {c['border']}; }}
        QPushButton[variant="primary"] {{ background: {c['accent']}; color: #ffffff; border: 1px solid {c['accent']}; }}
        QPushButton[variant="primary"]:hover {{ background: {c['accent_hover']}; border-color: {c['accent_hover']}; }}
        QPushButton[variant="primary"]:disabled {{ background: {c['border_strong']}; border-color: {c['border_strong']};
            color: {c['surface']}; }}
        QPushButton[variant="danger"] {{ color: {c['danger']}; }}
        QPushButton[variant="danger"]:hover {{ background: {c['danger_soft']}; border-color: {c['danger']}; }}
        QPushButton[variant="ghost"] {{ border-color: transparent; background: transparent; color: {c['accent']}; }}
        QPushButton[variant="ghost"]:hover {{ background: {c['accent_soft']}; }}

        /* ---- inputs ---- */
        QLineEdit, QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{
            background: {c['surface']}; color: {c['text']}; border: 1px solid {c['border_strong']};
            border-radius: 7px; padding: 5px 8px; min-height: 20px;
            selection-background-color: {c['accent']}; selection-color: #ffffff; }}
        QLineEdit:hover, QComboBox:hover, QDateEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
            border-color: {c['faint']}; }}
        QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
        QPlainTextEdit:focus {{ border: 1px solid {c['accent']}; }}
        QLineEdit:read-only {{ background: {c['surface_alt']}; color: {c['muted']}; }}
        QLineEdit#columnFilter {{ padding: 1px 6px; min-height: 0px; border-radius: 5px; font-size: 9pt;
            border-color: {c['border']}; }}
        QLineEdit#columnFilter:focus {{ border-color: {c['accent']}; }}
        QLineEdit:disabled, QComboBox:disabled, QDoubleSpinBox:disabled {{ background: {c['surface_alt']};
            color: {c['faint']}; border-color: {c['border']}; }}
        QComboBox QAbstractItemView {{ background: {c['surface']}; border: 1px solid {c['border']};
            border-radius: 6px; padding: 4px; selection-background-color: {c['accent_soft']};
            selection-color: {c['accent_text']}; outline: 0; }}
        QComboBox, QDateEdit {{ padding-right: 26px; }}
        QComboBox::drop-down, QDateEdit::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right;
            width: 24px; border: none; background: transparent; }}
        QComboBox::down-arrow, QDateEdit::down-arrow {{ image: url({ICONS}/chevron-down.svg); width: 12px; height: 12px; }}
        QSpinBox, QDoubleSpinBox {{ padding-right: 22px; }}
        QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button {{
            subcontrol-origin: border; width: 20px; border: none; background: transparent; }}
        QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-position: top right; }}
        QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; }}
        QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({ICONS}/chevron-up.svg); width: 10px; height: 10px; }}
        QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({ICONS}/chevron-down.svg); width: 10px; height: 10px; }}
        QDateEdit#cellEditor, QDoubleSpinBox#cellEditor {{ border: none; border-radius: 0; background: transparent;
            padding: 2px 6px; }}
        QDoubleSpinBox#cellEditor:focus, QDateEdit#cellEditor:focus {{ background: {c['accent_soft']}; }}
        QCheckBox {{ spacing: 8px; }}
        QCheckBox::indicator, QTableView::indicator, QTreeView::indicator {{ width: 16px; height: 16px;
            border: 1px solid {c['border_strong']}; border-radius: 4px; background: {c['surface']}; }}
        QCheckBox::indicator:hover, QTableView::indicator:hover {{ border-color: {c['accent']}; }}
        QCheckBox::indicator:checked, QTableView::indicator:checked, QTreeView::indicator:checked {{
            background: {c['accent']}; border-color: {c['accent']}; image: url({ICONS}/check.svg); }}
        QCalendarWidget QWidget {{ alternate-background-color: {c['surface_alt']}; }}
        QCalendarWidget QToolButton {{ color: {c['text']}; background: transparent; border: none; padding: 4px 8px; }}
        QCalendarWidget #qt_calendar_navigationbar {{ background: {c['surface']}; }}

        /* ---- tables ---- */
        QTableView, QTreeView, QTableWidget, QTreeWidget {{ background: {c['surface']};
            border: 1px solid {c['border']}; border-radius: 10px; outline: 0;
            selection-background-color: {c['accent_soft']}; selection-color: {c['accent_text']}; }}
        QTableView::item, QTreeView::item {{ padding: 0 8px; border-bottom: 1px solid {c['border']}; }}
        QTableView::item:hover, QTreeView::item:hover {{ background: {c['hover']}; }}
        QTableView::item:selected, QTreeView::item:selected {{ background: {c['accent_soft']};
            color: {c['accent_text']}; }}
        QHeaderView {{ background: transparent; }}
        QHeaderView::section {{ background: {c['surface_alt']}; color: {c['muted']}; padding: 8px 8px;
            border: none; border-bottom: 1px solid {c['border']}; font-weight: 600; }}
        QHeaderView::section:hover {{ color: {c['text']}; }}
        QTableCornerButton::section {{ background: {c['surface_alt']}; border: none; }}

        /* ---- containers ---- */
        QListWidget#settingsNav {{ background: transparent; border: none; outline: none; }}
        QListWidget#settingsNav::item {{ padding: 0 12px; border-radius: 6px; color: {c['text']}; }}
        QListWidget#settingsNav::item:hover {{ background: {c['hover']}; }}
        QListWidget#settingsNav::item:selected {{ background: {c['accent_soft']}; color: {c['accent_text']}; }}
        QGroupBox {{ background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 10px;
            margin-top: 8px; padding: 30px 14px 12px 14px; font-weight: 600; }}
        QGroupBox::title {{ subcontrol-origin: padding; subcontrol-position: top left; left: 14px; top: 10px;
            color: {c['text']}; }}
        QGroupBox QLabel, QGroupBox QCheckBox {{ font-weight: normal; }}
        QFrame#card, QWidget#panel {{ background: {c['surface']}; border: 1px solid {c['border']};
            border-radius: 10px; }}
        QLabel#cardValue {{ font-size: 17pt; font-weight: 600; color: {c['text']}; }}
        QLabel#cardTitle {{ color: {c['muted']}; font-size: 9pt; }}
        QLabel#muted {{ color: {c['muted']}; }}
        QLabel#sectionTitle {{ font-weight: 600; font-size: 11pt; color: {c['text']}; }}
        QLabel#error {{ color: {c['danger']}; }}
        QScrollArea {{ border: none; background: transparent; }}
        QScrollArea > QWidget > QWidget {{ background: transparent; }}
        QSplitter::handle {{ background: transparent; }}
        QSplitter::handle:horizontal {{ width: 12px; }}
        QStatusBar {{ background: {c['header']}; border-top: 1px solid {c['border']}; color: {c['muted']}; }}
        QStatusBar QLabel {{ color: {c['muted']}; padding: 2px 8px; }}
        QMessageBox QLabel {{ min-width: 280px; }}

        /* ---- scrollbars ---- */
        QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
        QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
        QScrollBar::handle {{ background: {c['border_strong']}; border-radius: 3px; }}
        QScrollBar::handle:vertical {{ min-height: 30px; }}
        QScrollBar::handle:horizontal {{ min-width: 30px; }}
        QScrollBar::handle:hover {{ background: {c['faint']}; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
    """)
