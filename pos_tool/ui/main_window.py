"""Main window with the tab bar."""
from __future__ import annotations

from concurrent.futures import wait

from PySide6.QtCore import QEventLoop, QLocale, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QStackedWidget, QTabBar, QVBoxLayout, QWidget,
)

from .. import __version__, excel_thread
from ..util import fmt_number
from .layout import apply as apply_layout
from .state import AppState
from .tab_export import ExportTab
from .tab_import import ImportTab
from .tab_settings import SettingsTab
from .tabs_analytics import OverviewTab, PredictionTab
from .tab_certificates import CertificatesTab
from .tab_contracts import ContractsTab
from .tab_month_close import MonthCloseTab
from .tab_tranches import TranchesTab
from .theme import apply_theme
from .widgets import NUMBER_LOCALE


class NavTabs(QWidget):
    """Header bar with the application title and tabs, pages below (QTabWidget-like API)."""

    currentChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QWidget()
        header.setObjectName("appHeader")
        header.setAttribute(Qt.WA_StyledBackground, True)
        bar = QHBoxLayout(header)
        bar.setContentsMargins(20, 0, 20, 0)
        bar.setSpacing(24)
        title = QLabel("PoS tool")
        title.setObjectName("appTitle")
        subtitle = QLabel("Biomethane register")
        subtitle.setObjectName("appSubtitle")
        names = QVBoxLayout()
        names.setContentsMargins(0, 8, 0, 8)
        names.setSpacing(0)
        names.addWidget(title)
        names.addWidget(subtitle)
        bar.addLayout(names)
        self.bar = QTabBar()
        self.bar.setDrawBase(False)
        self.bar.setExpanding(False)
        self.bar.setCursor(Qt.PointingHandCursor)
        bar.addWidget(self.bar, 0, Qt.AlignBottom)
        bar.addStretch(1)
        layout.addWidget(header)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.bar.currentChanged.connect(self._changed)

    def addTab(self, widget: QWidget, title: str) -> None:
        widget.setObjectName("page")
        widget.setAttribute(Qt.WA_StyledBackground, True)
        if widget.layout() is not None:
            widget.layout().setContentsMargins(20, 16, 20, 16)
        self.stack.addWidget(widget)
        self.bar.addTab(title)

    def _changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.currentChanged.emit(index)

    def setCurrentWidget(self, widget: QWidget) -> None:
        self.bar.setCurrentIndex(self.stack.indexOf(widget))

    def currentWidget(self) -> QWidget:
        return self.stack.currentWidget()

    def widget(self, index: int) -> QWidget:
        return self.stack.widget(index)


class MainWindow(QMainWindow):
    def __init__(self, state: AppState):
        QLocale.setDefault(NUMBER_LOCALE)       # spin boxes: decimal comma, like util.fmt_number
        super().__init__()                      # (before the window exists: widgets take the window's locale)
        self.state = state
        self.started_in: float | None = None    # set by __main__ once the window is shown
        self.excel_state = ""                   # hidden Excel started in the background
        self._shown = False
        self.setWindowTitle(f"PoS tool {__version__}")
        self.resize(1500, 900)
        self.tabs = NavTabs()
        self.import_tab = ImportTab(state)
        self.export_tab = ExportTab(state)
        self.certificates_tab = CertificatesTab(state)
        self.tranches_tab = TranchesTab(state)
        self.contracts_tab = ContractsTab(state)
        self.month_close_tab = MonthCloseTab(state)
        self.overview_tab = OverviewTab(state)
        self.prediction_tab = PredictionTab(state)
        self.settings_tab = SettingsTab(state, on_theme=self.set_theme)
        self.tranches_tab.on_add_certificates = self.add_certificates
        self.tranches_tab.on_open_certificate = self.open_certificate
        self.contracts_tab.on_open_tranche = self.open_tranche
        self.month_close_tab.on_open_certificate = self.open_certificate
        self.month_close_tab.on_open_tranche = self.open_tranche
        for title, widget in (("Import", self.import_tab), ("Export", self.export_tab),
                              ("Certificates", self.certificates_tab), ("Tranches", self.tranches_tab),
                              ("Contracts", self.contracts_tab), ("Month close", self.month_close_tab),
                              ("Overview", self.overview_tab),
                              ("Prediction", self.prediction_tab), ("Settings", self.settings_tab)):
            self.tabs.addTab(widget, title)
        self.setCentralWidget(self.tabs)
        self._previous_tab = self.tabs.currentWidget()
        self.tabs.currentChanged.connect(self._tab_changed)
        self.status = QLabel()
        self.statusBar().addWidget(self.status, 1)
        state.data_changed.connect(self.update_status)
        self.update_status()
        if state.db is None:
            self.tabs.setCurrentWidget(self.settings_tab)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._shown:
            self._shown = True
            self._prewarm_excel()
            saved = self.state.settings.get("layout")
            if saved:
                QTimer.singleShot(0, lambda: apply_layout(self, saved))
            if self.state.db is None and self.state.settings.get("database_path"):
                QTimer.singleShot(0, lambda: QMessageBox.warning(
                    self, "Database not loaded", self.state.load_error or "Unknown error."))

    def _prewarm_excel(self) -> None:
        """Start the hidden Excel in the background, so the first save / PDF does not wait for it."""
        excel_thread.waiter = _wait_responsive
        settings = self.state.settings
        needed = (str(self.state.db.path).lower().endswith(".xlsb") if self.state.db is not None else False) \
            or settings.get("pdf_export") == "excel" or settings.get("save_method") == "excel"
        if not needed or not settings.get("prewarm_excel", True):
            return

        def start() -> None:
            future = excel_thread.prewarm()
            if future is None:
                return
            self.excel_state = "starting Excel in the background…"
            self.update_status()

            timer = QTimer(self)

            def check() -> None:            # polled in the UI thread
                if not future.done():
                    return
                timer.stop()
                self.excel_state = "Excel ready" if future.exception() is None else "Excel could not be started"
                self.update_status()
            timer.timeout.connect(check)
            timer.start(250)
        QTimer.singleShot(300, start)          # after the window is painted

    def _confirm_settings(self) -> bool:
        """Offer to save unsaved settings. Returns False to stay on the Settings tab."""
        if not self.settings_tab.dirty:
            return True
        answer = QMessageBox.question(
            self, "Unsaved settings", "Settings were changed but not saved. Save them now?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        if answer == QMessageBox.Save:
            return self.settings_tab.save(quiet=True)
        if answer == QMessageBox.Discard:
            self.settings_tab.load()
            return True
        return False

    def _tab_changed(self, index: int) -> None:
        if self._previous_tab is self.settings_tab and self.tabs.widget(index) is not self.settings_tab:
            if not self._confirm_settings():
                self.tabs.blockSignals(True)
                self.tabs.setCurrentWidget(self.settings_tab)
                self.tabs.blockSignals(False)
                return
        self._previous_tab = self.tabs.widget(index)

    def closeEvent(self, event) -> None:
        if self._confirm_settings():
            event.accept()
        else:
            event.ignore()

    def add_certificates(self, contract, tranche_number) -> None:
        """Tranches -> Add certificates: Export with the tranche preset as the target."""
        self.tabs.setCurrentWidget(self.export_tab)
        self.export_tab.preset(contract, tranche_number)

    def open_certificate(self, line: dict) -> None:
        """Tranches -> double-click in the PoS list: the line in Certificates, detail open."""
        self.tabs.setCurrentWidget(self.certificates_tab)
        self.certificates_tab.show_record(line)

    def open_tranche(self, tranche: dict) -> None:
        """Contracts -> double-click in the tranche list: the tranche in Tranches, detail open."""
        self.tabs.setCurrentWidget(self.tranches_tab)
        self.tranches_tab.show_record(tranche)

    def set_theme(self, name: str) -> None:
        apply_theme(QApplication.instance(), name)

    def update_status(self) -> None:
        if self.state.db is None:
            self.status.setText(" | ".join(filter(None, [self.state.load_error or "No database loaded.",
                                                          self.state.settings.load_error])))
            return
        db = self.state.db
        text = (f"{db.path}  |  contracts {len(db.contracts.rows)}, tranches {len(db.tranches.rows)}, "
                f"PoS lines {len(db.pos.rows)}  |  loaded in {fmt_number(db.load_seconds, 1)} s")
        if db.save_seconds:
            text += f", last save {fmt_number(db.save_seconds, 1)} s ({db.save_method})"
        if db.save_note:
            text += f"  |  fallback used: {db.save_note[:200]}"
        if self.state.settings.load_error:
            text += "  |  " + self.state.settings.load_error
        if db.warnings:
            text += "  |  " + " ".join(db.warnings)
        if self.state.parties_error:
            text += f"  |  counterparty list: {self.state.parties_error}"
        if self.started_in:
            text += f"  |  app started in {fmt_number(self.started_in, 1)} s"
        if self.excel_state:
            text += f"  |  {self.excel_state}"
        self.status.setText(text)


def _wait_responsive(future) -> None:
    """Wait for work in the Excel thread; the window keeps painting (no user input meanwhile)."""
    app = QApplication.instance()
    if app is None:
        future.result()
        return
    QGuiApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        while not future.done():
            app.processEvents(QEventLoop.ExcludeUserInputEvents, 50)
            wait([future], timeout=0.03)
    finally:
        QGuiApplication.restoreOverrideCursor()

