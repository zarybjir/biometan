"""Shared application state: settings, database and counterparty list."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox, QWidget

from .. import changelog
from ..config import Settings
from ..domain.counterparties import CounterpartyList
from ..store import ConflictError, Database, StoreError
from ..util import clean_path


class AppState(QObject):
    data_changed = Signal()       # database content changed (reloaded or saved)
    settings_changed = Signal()

    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings
        self.db: Database | None = None
        self.parties = CounterpartyList()
        self.load_error: str | None = None
        self.parties_error: str | None = None

    # ------------------------------------------------------------- loading
    def reload(self) -> bool:
        path = self.settings.get("database_path")
        self.load_error = None
        if not path:
            self.db = None
            self.load_error = "No database selected. Set the database path in Settings."
        else:
            try:
                self.db = Database(path).load()
                self.db.change_log = self.change_log_path()
            except (StoreError, OSError) as exc:
                self.db = None
                self.load_error = str(exc)
        self.reload_parties()
        self.data_changed.emit()
        return self.db is not None

    def reload_parties(self) -> None:
        self.parties_error = None
        try:
            self.parties = CounterpartyList.load(self.settings.get("counterparty_list", {}))
        except Exception as exc:  # file missing, wrong columns ...
            self.parties = CounterpartyList()
            self.parties_error = str(exc)

    def change_log_path(self) -> Path | None:
        """CSV of saved changes: Settings ``change_log_path`` or next to the database; None when off."""
        if self.db is None or not self.settings.get("change_log", True):
            return None
        custom = clean_path(self.settings.get("change_log_path") or "")
        return Path(custom) if custom else changelog.default_path(self.db.path)

    # -------------------------------------------------------------- saving
    def save(self, parent: QWidget | None = None, action: str = "Edit") -> bool:
        """Write the database (``action`` names the change in the change log). On failure the
        in-memory changes are discarded."""
        if self.db is None:
            return False
        self.db.change_log = self.change_log_path()
        try:
            self.db.save(self.settings.backup_dir(), int(self.settings.get("keep_backups", 20)),
                         method=self.settings.get("save_method", "auto"), action=action)
        except ConflictError as exc:
            QMessageBox.warning(parent, "Database changed", f"{exc}\n\nThe data will be reloaded.")
            self.reload()
            return False
        except Exception as exc:
            QMessageBox.critical(parent, "Save failed",
                                 f"The database could not be saved:\n{exc}\n\nUnsaved changes were discarded.")
            self.reload()
            return False
        self.data_changed.emit()
        return True

    def discard(self) -> None:
        self.reload()
