"""Filter fields above the columns of a table, aligned with the header sections.

Syntax of a field (case is ignored):
    text      the cell contains all words
    !text     the cell does not contain the text
    =text     the cell equals the text
    >10  <10  >=10  <=10   numeric comparison (also dates: >1.11.2026, >2026-11-01)
    (empty)   no filter; a single "-" or "=" matches empty cells
"""
from __future__ import annotations

import re
from datetime import datetime

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtWidgets import QAbstractItemView, QLineEdit, QWidget

from ..util import to_datetime, to_float

_COMPARE = re.compile(r"^(>=|<=|>|<)\s*(.+)$")


def _comparable(text: str):
    number = to_float(text)
    if number is not None:
        return number
    return to_datetime(text)


def matches(condition: str, display: str, value=None) -> bool:
    """Does a cell (shown text, optional typed value) satisfy a filter condition?"""
    condition = condition.strip()
    if not condition:
        return True
    shown = (display or "").casefold()
    if condition in ("-", "="):
        return not shown.strip()
    match = _COMPARE.match(condition)
    if match:
        op, limit_text = match.groups()
        limit = _comparable(limit_text)
        actual = value if isinstance(value, (int, float, datetime)) and not isinstance(value, bool) else None
        if actual is None:
            actual = _comparable(display or "")
        if limit is None or actual is None:
            return False
        if isinstance(limit, datetime) != isinstance(actual, datetime):
            return False
        return {"<": actual < limit, ">": actual > limit, "<=": actual <= limit, ">=": actual >= limit}[op]
    if condition.startswith("!"):
        rest = condition[1:].strip().casefold()
        return not rest or rest not in shown
    if condition.startswith("="):
        return shown.strip() == condition[1:].strip().casefold()
    return all(word in shown for word in condition.casefold().split())


class ColumnFilterRow(QWidget):
    """A row of line edits placed exactly above the header sections of ``view``."""

    changed = Signal(dict)          # {column: condition}

    def __init__(self, view: QAbstractItemView, skip: set[int] | None = None, parent=None):
        super().__init__(parent)
        self.view = view
        self.skip = skip or set()   # columns without a filter (e.g. checkboxes)
        self.edits: dict[int, QLineEdit] = {}
        self.setObjectName("columnFilters")
        self.setFixedHeight(30)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(200)          # filter after typing stops
        self._timer.timeout.connect(lambda: self.changed.emit(self.conditions()))
        header = view.horizontalHeader()
        header.sectionResized.connect(lambda *_: self.place())
        header.sectionMoved.connect(lambda *_: self.place())
        header.geometriesChanged.connect(self.place)
        view.horizontalScrollBar().valueChanged.connect(lambda *_: self.place())
        self.rebuild()

    def rebuild(self) -> None:
        old = {c: e.text() for c, e in self.edits.items()}
        for edit in self.edits.values():
            edit.deleteLater()
        self.edits = {}
        model = self.view.model()
        count = model.columnCount() if model is not None else 0
        for column in range(count):
            if column in self.skip:
                continue
            edit = QLineEdit(self)
            edit.setObjectName("columnFilter")
            edit.setPlaceholderText("Filter")
            edit.setClearButtonEnabled(True)
            edit.setToolTip("text: contains · !text: does not contain · =text: equals · "
                            ">10, <=5, >1.11.2026: compare · '-': empty")
            edit.setText(old.get(column, ""))
            edit.textChanged.connect(lambda *_: self._timer.start())
            edit.show()
            self.edits[column] = edit
        self.place()

    def conditions(self) -> dict[int, str]:
        return {c: e.text() for c, e in self.edits.items() if e.text().strip()}

    def clear(self) -> None:
        for edit in self.edits.values():
            edit.blockSignals(True)
            edit.clear()
            edit.blockSignals(False)
        self.changed.emit({})

    def place(self) -> None:
        header = self.view.horizontalHeader()
        window = self.window()
        if header.window() is not window:       # not placed in the same window yet
            return
        origin = header.mapTo(window, QPoint(0, 0)).x() - self.mapTo(window, QPoint(0, 0)).x()
        visible_right = header.width()
        for column, edit in self.edits.items():
            if header.isSectionHidden(column):
                edit.hide()
                continue
            left = header.sectionViewportPosition(column)
            width = header.sectionSize(column)
            if left + width <= 0 or left >= visible_right:
                edit.hide()
                continue
            # clip to the visible part of the header
            start, end = max(left, 0), min(left + width, visible_right)
            edit.setGeometry(origin + start + 1, 2, max(end - start - 2, 0), self.height() - 4)
            edit.show()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.place)


def hide_rows(table, conditions: dict[int, str]) -> None:
    """Apply conditions to a QTableWidget by hiding rows (tables without a proxy model)."""
    for row in range(table.rowCount()):
        visible = True
        for column, condition in conditions.items():
            item = table.item(row, column)
            text = item.text() if item is not None else ""
            widget = table.cellWidget(row, column)
            if item is None and widget is not None and hasattr(widget, "value"):
                text = str(widget.value())
            if not matches(condition, text):
                visible = False
                break
        table.setRowHidden(row, not visible)


def install_check_area(view, selected_rows, is_checked, set_rows, column: int = 0,
                       row_of=lambda index: index.row()) -> None:
    """Check a marked area at once: clicking the checkbox of a row inside a selection of several
    rows sets all selected rows (the selection stays); Space toggles the selected rows.
    selected_rows() -> rows, is_checked(row), set_rows(rows, checked); row_of(index) -> row."""

    class AreaFilter(QObject):
        def eventFilter(self, obj, event):
            kind = event.type()
            if kind == QEvent.KeyPress and event.key() == Qt.Key_Space:
                rows = selected_rows()
                if rows:
                    set_rows(rows, not all(is_checked(r) for r in rows))
                    return True
            if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton \
                    and event.modifiers() == Qt.NoModifier:
                index = view.indexAt(event.position().toPoint())
                if index.isValid() and index.column() == column:
                    rows = selected_rows()
                    row = row_of(index)
                    if len(rows) > 1 and row in rows:
                        set_rows(rows, not is_checked(row))
                        return True
            return False

    view._area_filter = AreaFilter(view)
    view.installEventFilter(view._area_filter)
    view.viewport().installEventFilter(view._area_filter)


def install_check_area_widget(table, column: int = 0) -> None:
    """install_check_area for a QTableWidget with checkbox items in ``column``."""
    def selected_rows() -> list[int]:
        return sorted({i.row() for i in table.selectedIndexes() if not table.isRowHidden(i.row())})

    def set_rows(rows: list[int], checked: bool) -> None:
        for row in rows:
            item = table.item(row, column)
            if item is not None:
                item.setCheckState(Qt.Checked if checked else Qt.Unchecked)

    def is_checked(row: int) -> bool:
        item = table.item(row, column)
        return item is not None and item.checkState() == Qt.Checked

    install_check_area(table, selected_rows, is_checked, set_rows, column)
