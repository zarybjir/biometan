"""Qt table models for sheet rows and pandas frames."""
from __future__ import annotations

import math
from datetime import datetime

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QFont

from .. import schema
from ..sheet import Sheet
from ..util import fmt_date, fmt_month, fmt_number, is_blank, to_float
from .column_filter import matches

SORT_ROLE = Qt.UserRole + 1


def display(kind: str, value) -> str:
    if is_blank(value):
        return ""
    if kind == schema.DATE:
        return fmt_date(value)
    if kind == schema.DATETIME:
        return value.strftime("%d.%m.%Y %H:%M") if isinstance(value, datetime) else str(value)
    if kind == schema.MONTH:
        return fmt_month(value)
    if kind == schema.NUMBER:
        number = to_float(value)
        if number is not None:
            return fmt_number(number, 4, trim=True)
    return str(value)


def sort_key(kind: str, value):
    if is_blank(value):
        return "" if kind in (schema.TEXT, schema.BOOL_TEXT) else float("-inf")
    if kind in (schema.NUMBER, schema.INT):
        number = to_float(value)
        return float("-inf") if number is None else number
    if kind in (schema.DATE, schema.DATETIME, schema.MONTH):
        return value.timestamp() if isinstance(value, datetime) else float("-inf")
    return str(value).casefold()


class SheetModel(QAbstractTableModel):
    """Rows of a Sheet; optional leading checkbox column."""

    def __init__(self, sheet: Sheet | None = None, checkable: bool = False):
        super().__init__()
        self.sheet = sheet
        self.checkable = checkable
        self.checked: dict[int, dict] = {}  # id() -> checked row (held, so the id is not reused)
        self.columns = self._visible(sheet)
        self.kinds = [sheet.type_of(c) for c in self.columns] if sheet else []

    @staticmethod
    def _visible(sheet: Sheet | None) -> list[str]:
        if not sheet:
            return []
        return [h for h in sheet.headers if not h.startswith("_col") and h not in sheet.definition.read_only]

    def set_sheet(self, sheet: Sheet | None) -> None:
        self.beginResetModel()
        self.sheet = sheet
        self.columns = self._visible(sheet)
        self.kinds = [sheet.type_of(c) for c in self.columns] if sheet else []
        live = {id(r) for r in (sheet.rows if sheet else [])}
        self.checked = {key: row for key, row in self.checked.items() if key in live}
        self.endResetModel()

    def refresh(self) -> None:
        self.set_sheet(self.sheet)

    @property
    def offset(self) -> int:
        return 1 if self.checkable else 0

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() or not self.sheet else len(self.sheet.rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.columns) + self.offset

    def row_at(self, row: int) -> dict:
        return self.sheet.rows[row]

    def column_name(self, column: int) -> str | None:
        index = column - self.offset
        return self.columns[index] if 0 <= index < len(self.columns) else None

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.TextAlignmentRole and orientation == Qt.Horizontal and self.sheet:
            name = self.column_name(section)
            if name and self.sheet.type_of(name) in (schema.NUMBER, schema.INT):
                return int(Qt.AlignRight | Qt.AlignVCenter)
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Vertical:
            return str(section + 1)
        if self.checkable and section == 0:
            return ""
        return self.column_name(section)

    _ROLES = (Qt.DisplayRole, Qt.CheckStateRole, Qt.TextAlignmentRole, Qt.ToolTipRole, SORT_ROLE)

    def data(self, index, role=Qt.DisplayRole):
        if role not in self._ROLES:          # fonts, colours, icons ...: views ask for many roles
            return None
        column = index.column() - self.offset
        row = self.sheet.rows[index.row()]
        if column < 0:
            if role == Qt.CheckStateRole:
                return Qt.Checked if id(row) in self.checked else Qt.Unchecked
            if role == SORT_ROLE:
                return 1 if id(row) in self.checked else 0
            return None
        name = self.columns[column]
        kind = self.kinds[column]
        value = row.get(name)
        if role == Qt.DisplayRole:
            return display(kind, value)
        if role == SORT_ROLE:
            return sort_key(kind, value)
        if role == Qt.TextAlignmentRole and kind in (schema.NUMBER, schema.INT):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ToolTipRole and isinstance(value, str) and len(value) > 40:
            return value
        return None

    def flags(self, index):
        base = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if self.checkable and index.column() == 0:
            return base | Qt.ItemIsUserCheckable
        return base

    def setData(self, index, value, role=Qt.EditRole):
        if self.checkable and index.column() == 0 and role == Qt.CheckStateRole:
            row = self.sheet.rows[index.row()]
            state = Qt.CheckState(value) if not isinstance(value, Qt.CheckState) else value
            if state == Qt.Checked:
                self.checked[id(row)] = row
            else:
                self.checked.pop(id(row), None)
            self.dataChanged.emit(index, index, [Qt.CheckStateRole])
            return True
        return False

    def checked_rows(self) -> list[dict]:
        return [r for r in (self.sheet.rows if self.sheet else []) if id(r) in self.checked]

    def set_all_checked(self, rows: list[dict], checked: bool) -> None:
        for r in rows:
            if checked:
                self.checked[id(r)] = r
            else:
                self.checked.pop(id(r), None)
        if self.rowCount():
            self.dataChanged.emit(self.index(0, 0), self.index(self.rowCount() - 1, 0), [Qt.CheckStateRole])


class FilterProxy(QSortFilterProxyModel):
    """Text filter over all columns or one column; sorting by typed keys."""

    def __init__(self):
        super().__init__()
        self.setSortRole(SORT_ROLE)
        self.text = ""
        self.column: int | None = None
        self.extra = None  # callable(row_dict) -> bool
        self.column_filters: dict[int, str] = {}   # source column -> condition (column_filter.matches)

    def _refilter(self) -> None:
        if hasattr(self, "beginFilterChange"):  # Qt 6.10+
            self.beginFilterChange()
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self.invalidateRowsFilter()

    def set_filter(self, text: str, column: int | None) -> None:
        self.text = text.casefold().strip()
        self.column = column
        self._refilter()

    def set_column_filters(self, conditions: dict[int, str]) -> None:
        self.column_filters = dict(conditions)
        self._refilter()

    def set_extra(self, predicate) -> None:
        self.extra = predicate
        self._refilter()

    def filterAcceptsRow(self, source_row, source_parent):
        model = self.sourceModel()
        if self.extra is not None and isinstance(model, SheetModel):
            if not self.extra(model.row_at(source_row)):
                return False
        if self.column_filters:
            for column, condition in self.column_filters.items():
                index = model.index(source_row, column)
                shown = str(model.data(index, Qt.DisplayRole) or "")
                value = None
                if isinstance(model, SheetModel):
                    name = model.column_name(column)
                    value = model.row_at(source_row).get(name) if name else None
                if not matches(condition, shown, value):
                    return False
        if not self.text:
            return True
        columns = [self.column] if self.column is not None else range(model.columnCount())
        terms = self.text.split()
        haystack = " ".join(
            str(model.data(model.index(source_row, c), Qt.DisplayRole) or "") for c in columns).casefold()
        return all(term in haystack for term in terms)

    def lessThan(self, left, right):
        a, b = left.data(SORT_ROLE), right.data(SORT_ROLE)
        try:
            return a < b
        except TypeError:
            return str(a) < str(b)


class FrameModel(QAbstractTableModel):
    """Read-only pandas DataFrame model."""

    def __init__(self, frame=None, formats: dict | None = None, blank_zero: bool = False):
        super().__init__()
        self.frame = frame                # pandas.DataFrame or None (pandas is loaded on first use)
        self.formats = formats or {}
        self.blank_zero = blank_zero      # 0 shown as an empty cell (sparse tables)

    def set_frame(self, frame) -> None:
        self.beginResetModel()
        self.frame = frame
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() or self.frame is None else len(self.frame)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() or self.frame is None else len(self.frame.columns)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if self.frame is None:
            return None
        if role == Qt.TextAlignmentRole and orientation == Qt.Horizontal and len(self.frame.columns) > section:
            from pandas.api.types import is_numeric_dtype
            numeric = is_numeric_dtype(self.frame[self.frame.columns[section]])
            return int((Qt.AlignRight if numeric else Qt.AlignLeft) | Qt.AlignVCenter)
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return str(self.frame.columns[section])
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or self.frame is None:
            return None
        value = self.frame.iat[index.row(), index.column()]
        column = self.frame.columns[index.column()]
        if role == Qt.DisplayRole:
            if value is None or (isinstance(value, float) and math.isnan(value)) or str(value) == "NaT":
                return ""
            if isinstance(value, float):
                if self.blank_zero and value == 0:
                    return ""
                return fmt_number(value, self.formats.get(column, 2))
            return str(value)
        if role == Qt.TextAlignmentRole and isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.FontRole and str(self.frame.iat[index.row(), 0]).startswith("Total"):
            font = QFont()
            font.setBold(True)
            return font
        return None
