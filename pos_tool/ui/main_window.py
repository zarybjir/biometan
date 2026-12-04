"""Main window with the tab bar."""
from __future__ import annotations

from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QTabWidget

from .. import __version__
from .state import AppState
from .tab_export import ExportTab
from .tab_import import ImportTab
from .tab_settings import SettingsTab
from .tabs_analytics import OverviewTab, PredictionTab
from .tabs_sheets import CertificatesTab, ContractsTab, TranchesTab
from .theme import apply_theme


class MainWindow(QMainWindow):
    def __init__(self, state: AppState):
        super().__init__()
        self.state = state
        self.setWindowTitle(f"PoS tool {__version__}")
        self.resize(1500, 900)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.import_tab = ImportTab(state)
        self.export_tab = ExportTab(state)
        self.certificates_tab = CertificatesTab(state)
        self.tranches_tab = TranchesTab(state)
        self.contracts_tab = ContractsTab(state)
        self.overview_tab = OverviewTab(state)
        self.prediction_tab = PredictionTab(state)
        self.settings_tab = SettingsTab(state, on_theme=self.set_theme)
        for title, widget in (("Import", self.import_tab), ("Export", self.export_tab),
                              ("Certificates", self.certificates_tab), ("Tranches", self.tranches_tab),
                              ("Contracts", self.contracts_tab), ("Overview", self.overview_tab),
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
        if not getattr(self, "_shown", False):
            self._shown = True
            if self.state.db is None and self.state.settings.get("database_path"):
                from PySide6.QtCore import QTimer
                from PySide6.QtWidgets import QMessageBox
                QTimer.singleShot(0, lambda: QMessageBox.warning(
                    self, "Database not loaded", self.state.load_error or "Unknown error."))

    def _confirm_settings(self) -> bool:
        """Offer to save unsaved settings. Returns False to stay on the Settings tab."""
        from PySide6.QtWidgets import QMessageBox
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

    def set_theme(self, name: str) -> None:
        apply_theme(QApplication.instance(), name)

    def update_status(self) -> None:
        if self.state.db is None:
            self.status.setText(self.state.load_error or "No database loaded.")
            return
        db = self.state.db
        text = (f"{db.path}  |  contracts {len(db.contracts.rows)}, tranches {len(db.tranches.rows)}, "
                f"PoS lines {len(db.pos.rows)}")
        if self.state.parties_error:
            text += f"  |  counterparty list: {self.state.parties_error}"
        self.status.setText(text)
