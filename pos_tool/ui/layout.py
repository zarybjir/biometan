"""Save / restore the window layout on request (Settings: Save layout / Reset layout).

Saved: window size, splitter positions, column widths of the record tables, filters (search,
column filters, Direction, Show preliminary). Nothing is saved automatically on exit.
Widgets are identified by their order in the window; an entry whose widget kind differs
(e.g. after an update of the program) is skipped.
"""
from __future__ import annotations

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtWidgets import QSplitter

from .column_filter import ColumnFilterRow
from .widgets import SheetTab


def _sheet_tabs(window) -> list:
    return window.findChildren(SheetTab)


def _hex(data: QByteArray) -> str:
    return bytes(data.toHex()).decode()


def _bytes(text: str) -> QByteArray:
    return QByteArray.fromHex(text.encode())


def _headers(row: ColumnFilterRow) -> list[str]:
    model = row.view.model()
    return [str(model.headerData(c, Qt.Horizontal) or "") for c in range(model.columnCount())]


def capture(window) -> dict:
    data: dict = {
        "window": _hex(window.saveGeometry()),
        "maximized": window.isMaximized(),
        "splitters": [[s.objectName() or s.parent().__class__.__name__, _hex(s.saveState())]
                      for s in window.findChildren(QSplitter)],
        "column_filters": [row.conditions() for row in window.findChildren(ColumnFilterRow)],
        # headers at the time of saving: filters follow their column when columns are added or moved
        "column_filter_headers": [_headers(row) for row in window.findChildren(ColumnFilterRow)],
        "tabs": {},
    }
    for tab in _sheet_tabs(window):
        entry = {"header": _hex(tab.table.horizontalHeader().saveState()),
                 "search": tab.filter_bar.search.text(),
                 "search_column": tab.filter_bar.column.currentText()}
        if hasattr(tab, "direction"):
            entry["direction"] = tab.direction.currentText()
        if hasattr(tab, "show_preliminary"):
            entry["show_preliminary"] = tab.show_preliminary.isChecked()
        if hasattr(tab, "certs_toggle"):
            entry["pos_list"] = tab.certs_toggle.isChecked()
        data["tabs"][tab.sheet_name] = entry
    return data


def apply(window, data: dict) -> None:
    if not data:
        return
    if data.get("window"):
        window.restoreGeometry(_bytes(data["window"]))
    if data.get("maximized"):
        window.showMaximized()
    for tab in _sheet_tabs(window):
        entry = data.get("tabs", {}).get(tab.sheet_name)
        if not entry:
            continue
        if "pos_list" in entry and hasattr(tab, "_toggle_certs"):
            tab.certs_toggle.setChecked(bool(entry["pos_list"]))
            tab._toggle_certs(bool(entry["pos_list"]))
        if entry.get("header"):
            tab.table.horizontalHeader().restoreState(_bytes(entry["header"]))
        if "direction" in entry and hasattr(tab, "direction"):
            index = tab.direction.findText(entry["direction"])
            if index >= 0:
                tab.direction.setCurrentIndex(index)
        if "show_preliminary" in entry and hasattr(tab, "show_preliminary"):
            tab.show_preliminary.setChecked(bool(entry["show_preliminary"]))
        index = tab.filter_bar.column.findText(entry.get("search_column") or "")
        if index >= 0:
            tab.filter_bar.column.setCurrentIndex(index)
        tab.filter_bar.search.setText(entry.get("search") or "")
    splitters = window.findChildren(QSplitter)
    for splitter, saved in zip(splitters, data.get("splitters", [])):
        name, state = saved
        if name == (splitter.objectName() or splitter.parent().__class__.__name__):
            splitter.restoreState(_bytes(state))
    rows = window.findChildren(ColumnFilterRow)
    saved_headers = data.get("column_filter_headers") or [None] * len(rows)
    for row, conditions, headers in zip(rows, data.get("column_filters", []), saved_headers):
        conditions = {str(k): v for k, v in conditions.items()}
        if headers is not None:       # by header text; a filter of a column that is gone is dropped
            by_name = {headers[int(k)]: v for k, v in conditions.items() if int(k) < len(headers)}
            conditions = {str(i): by_name[name] for i, name in enumerate(_headers(row)) if name in by_name}
        for column, edit in row.edits.items():
            edit.setText(conditions.get(str(column), ""))
        row.changed.emit(row.conditions())


def reset(window) -> None:
    """Default sizes and no filters."""
    for splitter in window.findChildren(QSplitter):
        horizontal = splitter.orientation() == Qt.Horizontal
        total = sum(splitter.sizes()) or (splitter.width() if horizontal else splitter.height())
        weights = []
        for i in range(splitter.count()):
            policy = splitter.widget(i).sizePolicy()
            weights.append((policy.horizontalStretch() if horizontal else policy.verticalStretch()) or 1)
        if total and splitter.count():
            splitter.setSizes([int(total * w / sum(weights)) for w in weights])
    for row in window.findChildren(ColumnFilterRow):
        for edit in row.edits.values():
            edit.blockSignals(True)
            edit.clear()
            edit.blockSignals(False)
        row.changed.emit({})
    for tab in _sheet_tabs(window):
        tab.clear_filters()
        tab.filter_bar.column.setCurrentIndex(0)
        if hasattr(tab, "show_preliminary"):
            tab.show_preliminary.setChecked(True)
        if hasattr(tab, "certs_toggle"):
            tab.certs_toggle.setChecked(False)
            tab._toggle_certs(False)
        tab._sized_for = None
        tab.on_data_changed()
