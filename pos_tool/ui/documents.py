"""Opening documents from the archive folders (certificates, invoices, contracts)."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox, QWidget


def open_path(path: str | Path) -> None:
    """Open a file or folder with the program the system uses for it."""
    if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
        raise OSError(f"No program opened {path}")


def open_document(parent: QWidget, title: str, root: str, setting: str, what: str,
                  find: Callable[[], list[Path]]) -> None:
    """Find the documents (``find``), let the user choose when there are several, open the file.

    ``setting`` names the Settings field of the folder, ``what`` the document in the messages."""
    if not root:
        QMessageBox.information(parent, title, f"Set the folder '{setting}' in Settings first.")
        return
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        found, error = find(), None
    except Exception as exc:
        found, error = [], str(exc)
    finally:
        QApplication.restoreOverrideCursor()
    if error:
        QMessageBox.information(parent, title, error)
        return
    if not found:
        QMessageBox.information(parent, title, f"No document for {what} found in {root}.")
        return
    path = found[0]
    if len(found) > 1:
        base = Path(root)
        names = [str(p.relative_to(base)) if p.is_relative_to(base) else str(p) for p in found]
        choice, ok = QInputDialog.getItem(parent, title, f"{len(found)} documents found for {what}:", names, 0, False)
        if not ok:
            return
        path = found[names.index(choice)]
    try:
        open_path(path)
    except Exception as exc:
        QMessageBox.warning(parent, title, f"The file could not be opened:\n{path}\n{exc}")
