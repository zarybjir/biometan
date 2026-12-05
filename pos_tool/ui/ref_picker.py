"""Fields with a fixed choice for the record editor: a value list (Buy / Sell) and tranche references
(Source / Destination) picked from a searchable list of tranches."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QVBoxLayout, QWidget,
)

from ..util import join_refs, norm_key, split_refs
from .theme import smooth_scroll
from .widgets import button

# (reference as written in the cell, text shown in the list and searched)
Choices = Callable[[], list[tuple[str, str]]]


def choice_field(items: list[str]) -> QComboBox:
    """Drop-down with an empty entry and the given values; a different value from the file is kept
    as an extra entry (RecordEditor.set_value)."""
    combo = QComboBox()
    combo.addItems([""] + items)
    combo.setProperty("choices", [""] + items)
    return combo


class RefsField(QWidget):
    """References separated by ';' chosen in RefPicker. text()/setText() as a QLineEdit."""

    def __init__(self, title: str, choices: Choices, parent=None):
        super().__init__(parent)
        self.title, self.choices = title, choices
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit()
        self.edit.setReadOnly(True)
        self.edit.setPlaceholderText("none")
        pick = button("Select...", tooltip=f"Choose {title.lower()} from the list of tranches")
        layout.addWidget(self.edit, 1)
        layout.addWidget(pick)
        pick.clicked.connect(self.pick)

    def text(self) -> str:
        return self.edit.text()

    def setText(self, text: str) -> None:
        self.edit.setText(text or "")
        self.edit.setCursorPosition(0)

    def pick(self) -> None:
        dialog = RefPicker(self.title, self.choices(), split_refs(self.text()), self)
        if dialog.exec() == QDialog.Accepted:
            self.setText(join_refs(dialog.selected()) or "")


class RefPicker(QDialog):
    """Checkable list of tranches with a full-text search (all words must match)."""

    def __init__(self, title: str, choices: list[tuple[str, str]], current: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(640, 520)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search…  (all words must match)")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.list = QListWidget()
        smooth_scroll(self.list)
        layout.addWidget(self.list, 1)
        self.count = QLabel()
        self.count.setObjectName("muted")
        layout.addWidget(self.count)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        known = {norm_key(ref) for ref, _ in choices}
        chosen = {norm_key(ref) for ref in current}
        # references not in the list (tranche deleted, typing error) stay visible and can be unchecked
        entries = [(ref, f"{ref}  (not in Tranches)") for ref in current if norm_key(ref) not in known] + choices
        for ref, text in entries:
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, ref)
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsSelectable)
            item.setCheckState(Qt.Checked if norm_key(ref) in chosen else Qt.Unchecked)
            self.list.addItem(item)
        self.order = [norm_key(ref) for ref in current]       # keep the order of existing references
        self.list.itemChanged.connect(self._update_count)
        self.list.itemActivated.connect(self._toggle)
        self.search.textChanged.connect(self._filter)
        self._update_count()
        self.search.setFocus()

    def _toggle(self, item: QListWidgetItem) -> None:
        item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)

    def _filter(self, text: str) -> None:
        words = text.casefold().split()
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setHidden(not all(word in item.text().casefold() for word in words))
        self._update_count()

    def _update_count(self, *_) -> None:
        shown = sum(not self.list.item(i).isHidden() for i in range(self.list.count()))
        self.count.setText(f"{len(self.selected())} selected, {shown} of {self.list.count()} shown")

    def selected(self) -> list[str]:
        refs = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() == Qt.Checked]
        position = {key: i for i, key in enumerate(self.order)}
        return sorted(refs, key=lambda ref: position.get(norm_key(ref), len(position)))
