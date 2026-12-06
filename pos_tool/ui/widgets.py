"""Reusable widgets: filterable sheet table with a side editor."""
from __future__ import annotations

from datetime import datetime
from typing import Callable

from PySide6.QtCore import QDate, QLocale, QRegularExpression, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateEdit, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMenu, QMessageBox, QPushButton, QScrollArea, QSplitter, QTableView, QVBoxLayout, QWidget,
)

from .. import schema
from ..domain.missing import Cancelled
from ..sheet import Sheet, coerce
from ..util import fmt_number, is_blank, norm_key
from .column_filter import ColumnFilterRow, install_check_area as _install_area
from .models import FilterProxy, SheetModel, display
from .state import AppState
from .theme import style_table


def button(text: str, tooltip: str | None = None, variant: str | None = None) -> QPushButton:
    """Push button; variant: primary, danger or ghost."""
    widget = QPushButton(text)
    if variant:
        widget.setProperty("variant", variant)
    widget.setCursor(Qt.PointingHandCursor)
    if tooltip:
        widget.setToolTip(tooltip)
    return widget


def date_edit(value: datetime | None = None, month: bool = False) -> QDateEdit:
    """Date field with a calendar; ``month`` shows MM/yyyy (first day of the month)."""
    edit = QDateEdit()
    edit.setDisplayFormat("MM/yyyy" if month else "dd.MM.yyyy")
    edit.setCalendarPopup(True)
    moment = value or datetime.today()
    edit.setDate(QDate(moment.year, moment.month, 1 if month else moment.day))
    return edit


def month_edit(value: datetime | None = None) -> QDateEdit:
    return date_edit(value, month=True)


def attempt(parent, state, title: str, action):
    """Run a change of the data; on failure (or a cancelled question) the in-memory changes are
    discarded and the error is shown. Returns (True, result) or (False, None)."""
    try:
        return True, action()
    except Cancelled:
        state.discard()
    except Exception as exc:
        state.discard()
        QMessageBox.warning(parent, title, f"{exc}\n\nUnsaved changes were discarded.")
    return False, None


def qdate_to_datetime(value: QDate) -> datetime:
    return datetime(value.year(), value.month(), value.day())


def card(title: str) -> tuple[QFrame, QLabel]:
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(4)
    caption = QLabel(title)
    caption.setObjectName("cardTitle")
    value = QLabel("-")
    value.setObjectName("cardValue")
    layout.addWidget(caption)
    layout.addWidget(value)
    return frame, value


def editor_text(kind: str, value) -> str:
    if is_blank(value):
        return ""
    if kind == schema.NUMBER and isinstance(value, float):
        return fmt_number(value, 10, trim=True)
    return display(kind, value)


# numbers are shown with a space between thousands and a decimal comma (util.fmt_number);
# typed numbers may use a comma or a dot (util.to_float)
NUMBER_LOCALE = QLocale(QLocale.English, QLocale.Sweden)     # English texts, "1 234,5" (spin boxes)
NUMBER_INPUT = QRegularExpression(r"^-?[\d \u00a0]*([.,]\d*)?$")

PLACEHOLDERS = {
    schema.DATE: "dd.mm.yyyy",
    schema.DATETIME: "dd.mm.yyyy hh:mm",
    schema.MONTH: "mm/yyyy",
    schema.NUMBER: "number",
    schema.INT: "whole number",
}


def install_check_area(view, model: SheetModel, proxy) -> None:
    """Check a marked area at once (see column_filter.install_check_area)."""
    if not model.checkable:
        return
    _install_area(
        view,
        selected_rows=lambda: sorted({proxy.mapToSource(i).row() for i in view.selectionModel().selectedRows()}),
        is_checked=lambda r: id(model.row_at(r)) in model.checked,
        set_rows=lambda rows, checked: model.set_all_checked([model.row_at(r) for r in rows], checked),
        row_of=lambda index: proxy.mapToSource(index).row())


class FilterBar(QWidget):
    changed = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search…  (all words must match)")
        self.search.setClearButtonEnabled(True)
        self.column = QComboBox()
        self.column.setMinimumWidth(180)
        layout.addWidget(self.search, 1)
        layout.addWidget(QLabel("in"))
        layout.addWidget(self.column)
        self.search.textChanged.connect(self._emit)
        self.column.currentIndexChanged.connect(self._emit)

    def set_columns(self, names: list[str], offset: int) -> None:
        current = self.column.currentText()
        self.column.blockSignals(True)
        self.column.clear()
        self.column.addItem("All columns", None)
        for i, name in enumerate(names):
            self.column.addItem(name, i + offset)
        index = self.column.findText(current)
        self.column.setCurrentIndex(max(index, 0))
        self.column.blockSignals(False)

    def _emit(self, *_):
        self.changed.emit(self.search.text(), self.column.currentData())


class RecordEditor(QWidget):
    """Form with one field per column of a sheet. ``custom`` gives other widgets for some columns:
    a QComboBox or a widget with text()/setText()."""

    def __init__(self, sheet: Sheet, custom: dict[str, Callable[[], QWidget]] | None = None, parent=None):
        super().__init__(parent)
        self.sheet = sheet
        self.custom = custom or {}
        self.fields: dict[str, QWidget] = {}
        self.loaded: dict[str, tuple[str, object]] = {}    # field -> (text, value) when the row was loaded
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel()
        self.title.setObjectName("sectionTitle")
        outer.addWidget(self.title)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        self.form = QFormLayout(host)
        self.form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.form.setHorizontalSpacing(14)
        self.form.setVerticalSpacing(8)
        scroll.setWidget(host)
        outer.addWidget(scroll, 1)
        self.build(sheet)

    def build(self, sheet: Sheet) -> None:
        self.sheet = sheet
        while self.form.rowCount():
            self.form.removeRow(0)
        self.fields.clear()
        for name in sheet.editable_headers():
            kind = sheet.type_of(name)
            if name in self.custom:
                widget = self.custom[name]()
            elif kind == schema.BOOL_TEXT:
                widget = QComboBox()
                widget.setEditable(True)
                widget.addItems(["", schema.YES, schema.NO])
            else:
                widget = QLineEdit()
                widget.setPlaceholderText(PLACEHOLDERS.get(kind, ""))
            self.fields[name] = widget
            self.form.addRow(name.strip(), widget)
        for name in sheet.definition.formulas:
            if name in sheet.headers:
                widget = QLineEdit()
                widget.setReadOnly(True)
                widget.setPlaceholderText("calculated")
                self.fields[name] = widget
                self.form.addRow(name, widget)

    def load(self, row: dict | None) -> None:
        self.loaded = {}
        for name in self.fields:
            value = row.get(name) if row else None
            self.set_value(name, value)
            self.loaded[name] = (self._text(name), value)

    def _text(self, name: str) -> str:
        widget = self.fields[name]
        return widget.currentText() if isinstance(widget, QComboBox) else widget.text()

    def values(self) -> tuple[dict, list[str]]:
        """Values of the fields. A field whose text was not changed keeps the exact loaded value
        (the text shows a number with 10 digits, a date without seconds ...)."""
        values, errors = {}, []
        for name in self.fields:
            if name in self.sheet.definition.formulas:
                continue
            text = self._text(name)
            if name in self.loaded and self.loaded[name][0] == text:
                values[name] = self.loaded[name][1]
                continue
            kind = self.sheet.type_of(name)
            value = coerce(kind, text)
            if value is None and not is_blank(text):
                errors.append(f"{name.strip()}: '{text}' is not a valid {PLACEHOLDERS.get(kind, kind)}.")
            values[name] = value
        return values, errors

    def set_value(self, name: str, value) -> None:
        widget = self.fields.get(name)
        if widget is None:
            return
        text = editor_text(self.sheet.type_of(name), value)
        if isinstance(widget, QComboBox):
            if not widget.isEditable():
                choices = widget.property("choices")
                if choices is not None and widget.count() != len(choices):
                    widget.clear()              # an extra value of the previous record goes away
                    widget.addItems(choices)
                if widget.findText(text) < 0:
                    widget.addItem(text)        # a value from the file outside the choices
            widget.setCurrentText(text)
        else:
            widget.setText(text)


class SheetTab(QWidget):
    """1:1 view of a database sheet: filter, sort, add, edit, delete."""

    sheet_name = ""
    checkable = False

    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.state = state
        self.current: dict | None = None
        self.is_new = False

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        self.toolbar = QHBoxLayout()
        self.toolbar.setSpacing(8)
        self.add_btn = button("Add new")
        self.edit_btn = button("Edit")
        self.delete_btn = button("Delete", variant="danger")
        for widget in (self.add_btn, self.edit_btn, self.delete_btn):
            self.toolbar.addWidget(widget)
        self.toolbar.addStretch(1)
        if self.checkable:
            self.check_marked_btn = button("Check marked", tooltip="Check all marked (selected) rows. "
                                           "Mark rows by dragging or with Shift / Ctrl + click.")
            self.uncheck_marked_btn = button("Uncheck marked", variant="ghost")
            self.check_marked_btn.clicked.connect(lambda: self.check_marked(True))
            self.uncheck_marked_btn.clicked.connect(lambda: self.check_marked(False))
            self.uncheck_all_btn = button("Uncheck all", variant="ghost", tooltip="Remove all checks")
            self.uncheck_all_btn.clicked.connect(self.uncheck_all)
        self.count_label = QLabel()
        self.count_label.setObjectName("muted")
        self.toolbar.addWidget(self.count_label)
        layout.addLayout(self.toolbar)

        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)
        if self.checkable:
            self.filter_bar.layout().addWidget(self.check_marked_btn)
            self.filter_bar.layout().addWidget(self.uncheck_marked_btn)
            self.filter_bar.layout().addWidget(self.uncheck_all_btn)
        self._filters_host = layout              # the column filter row is added once the table exists

        self.splitter = QSplitter(Qt.Horizontal)
        self.model = SheetModel(None, checkable=self.checkable)
        self.proxy = FilterProxy()
        self.proxy.setSourceModel(self.model)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(-1, Qt.AscendingOrder)  # workbook order until a header is clicked
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        style_table(self.table)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(lambda *_: self.edit_selected())
        self.splitter.addWidget(self.table)
        self.column_filters = ColumnFilterRow(self.table, skip={0} if self.checkable else set())
        self._filters_host.addWidget(self.column_filters)
        self.column_filters.changed.connect(self._column_filter)
        install_check_area(self.table, self.model, self.proxy)
        if self.checkable:
            self.table.setContextMenuPolicy(Qt.CustomContextMenu)
            self.table.customContextMenuRequested.connect(self._context_menu)

        self.side = QWidget()
        self.side.setObjectName("panel")
        side_layout = QVBoxLayout(self.side)
        side_layout.setContentsMargins(16, 14, 16, 14)
        side_layout.setSpacing(10)
        self.side_layout = side_layout
        self.editor: RecordEditor | None = None
        self._sized_for: tuple | None = None
        editor_box = QWidget()
        self.editor_host = QVBoxLayout(editor_box)
        self.editor_host.setContentsMargins(0, 0, 0, 0)
        # subclasses may add panels next to the editor; widths adjustable with the splitter bar
        self.editor_row = QSplitter(Qt.Horizontal)
        self.editor_row.setChildrenCollapsible(False)
        self.editor_row.addWidget(editor_box)
        side_layout.addWidget(self.editor_row, 1)
        buttons = QHBoxLayout()
        self.save_btn = button("Save", variant="primary")
        self.refresh_btn = button("Refresh", tooltip="Discard unsaved changes")
        self.side_delete_btn = button("Delete", variant="danger")
        self.close_btn = button("Close", variant="ghost")
        for widget in (self.save_btn, self.refresh_btn, self.side_delete_btn, self.close_btn):
            buttons.addWidget(widget)
        side_layout.addLayout(buttons)
        self.side.hide()
        self.splitter.addWidget(self.side)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        layout.addWidget(self.splitter, 1)

        self.add_btn.clicked.connect(self.add_new)
        self.edit_btn.clicked.connect(self.edit_selected)
        self.delete_btn.clicked.connect(self.delete_rows)
        self.save_btn.clicked.connect(self.save_current)
        self.refresh_btn.clicked.connect(self.refresh_current)
        self.side_delete_btn.clicked.connect(self.delete_current)
        self.close_btn.clicked.connect(self.close_editor)
        self.filter_bar.changed.connect(self._filter)
        self.proxy.layoutChanged.connect(self._update_count)
        self.proxy.rowsInserted.connect(self._update_count)
        self.proxy.rowsRemoved.connect(self._update_count)
        self.proxy.modelReset.connect(self._update_count)
        state.data_changed.connect(self.on_data_changed)
        self.on_data_changed()

    # --------------------------------------------------------------- data
    @property
    def sheet(self) -> Sheet | None:
        return self.state.db.sheet(self.sheet_name) if self.state.db else None

    def on_data_changed(self) -> None:
        sheet = self.sheet
        if self.current is not None and (sheet is None or (not self.is_new and
                                                            not any(r is self.current for r in sheet.rows))):
            self.close_editor()
        self.model.set_sheet(sheet)
        self.filter_bar.set_columns(self.model.columns, self.model.offset)
        if sheet is not None:
            if self.editor is None:
                self.editor = RecordEditor(sheet, self.custom_fields())
                self.editor_host.addWidget(self.editor)
            elif self.editor.sheet is not sheet:
                self.editor.build(sheet)
                if self.current is not None:
                    self.editor.load(self.current)
        layout_key = tuple(self.model.columns)
        if layout_key != self._sized_for:   # keep widths on refresh
            self._sized_for = layout_key
            self.table.resizeColumnsToContents()
            for column in range(self.model.columnCount()):
                if self.table.columnWidth(column) > 260:
                    self.table.setColumnWidth(column, 260)
        if len(self.column_filters.edits) + len(self.column_filters.skip) != self.model.columnCount():
            self.column_filters.rebuild()
        for widget in (self.add_btn, self.edit_btn, self.delete_btn):
            widget.setEnabled(sheet is not None)
        self._update_count()

    def check_marked(self, checked: bool) -> None:
        """Check / uncheck all marked (selected) rows."""
        rows = self.selected_rows()
        if rows:
            self.model.set_all_checked(rows, checked)

    def uncheck_all(self) -> None:
        self.model.set_all_checked(self.model.checked_rows(), False)

    def _context_menu(self, pos) -> None:
        menu = QMenu(self)
        count = len(self.selected_rows())
        menu.addAction(f"Check marked ({count})", lambda: self.check_marked(True))
        menu.addAction(f"Uncheck marked ({count})", lambda: self.check_marked(False))
        menu.addSeparator()
        menu.addAction("Uncheck all", self.uncheck_all)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _column_filter(self, conditions: dict) -> None:
        self.proxy.set_column_filters(conditions)
        self._update_count()

    def _filter(self, text: str, column) -> None:
        self.proxy.set_filter(text, column)
        self._update_count()

    def _update_count(self, *_) -> None:
        total = self.model.rowCount()
        shown = self.proxy.rowCount()
        self.count_label.setText(f"{shown} of {total} rows" if shown != total else f"{total} rows")

    def selected_rows(self) -> list[dict]:
        rows = sorted({self.proxy.mapToSource(i).row() for i in self.table.selectionModel().selectedRows()})
        return [self.model.row_at(r) for r in rows]

    # ------------------------------------------------------------- editor
    def open_editor(self, row: dict | None, is_new: bool) -> None:
        if self.editor is None:
            return
        self.current = row
        self.is_new = is_new
        self.editor.title.setText("New record" if is_new else self.describe(row))
        self.editor.load(row)
        self.side_delete_btn.setEnabled(not is_new)
        self.side.show()
        self.on_editor_opened()

    def describe(self, row: dict) -> str:
        keys = self.sheet.definition.key_columns
        return " / ".join(str(display(self.sheet.type_of(k), row.get(k))) for k in keys)

    def on_editor_opened(self) -> None:
        """Hook for subclasses."""

    def add_new(self) -> None:
        row = self.sheet.new_row()
        self.prepare_new(row)
        self.open_editor(row, True)

    def prepare_new(self, row: dict) -> None:
        if "Id" in self.sheet.headers:
            row["Id"] = self.sheet.next_id()

    def edit_selected(self) -> None:
        rows = self.selected_rows()
        if not rows:
            QMessageBox.information(self, "Edit", "Select a row first.")
            return
        self.open_editor(rows[0], False)

    def close_editor(self) -> None:
        self.current = None
        self.is_new = False
        self.side.hide()

    def refresh_current(self) -> None:
        if self.current is not None:
            self.editor.load(self.current)
            self.on_editor_opened()

    def validate(self, values: dict) -> list[str]:
        errors = []
        keys = self.sheet.definition.key_columns
        if all(not is_blank(values.get(k)) for k in keys):
            wanted = tuple(norm_key(values.get(k)) for k in keys)
            for row in self.sheet.rows:
                if row is self.current:
                    continue
                if tuple(norm_key(row.get(k)) for k in keys) == wanted:
                    errors.append(f"A record with the same {', '.join(k.strip() for k in keys)} already exists.")
                    break
        else:
            errors.append(f"Fill in {', '.join(k.strip() for k in keys)}.")
        return errors

    def custom_fields(self) -> dict[str, Callable[[], QWidget]]:
        """Hook: column -> factory of its editor widget (choices instead of free text)."""
        return {}

    def before_save(self, row: dict, values: dict) -> bool:
        """Hook: adjust values or other sheets before saving. Return False to cancel."""
        return True

    def save_current(self) -> None:
        if self.current is None:
            return
        values, errors = self.editor.values()
        errors += self.validate(values)
        if errors:
            QMessageBox.warning(self, "Check the values", "\n".join(errors))
            return
        if not self.before_save(self.current, values):
            return
        self.current.update(values)
        if self.is_new:
            self.sheet.rows.append(self.current)
        row = self.current
        if not attempt(self, self.state, "Save failed", lambda: self.after_apply(row))[0]:
            return
        added, self.is_new = self.is_new, False
        if self.state.save(self, f"{'Add' if added else 'Edit'} {self.sheet_name}"):
            self.open_editor(row, False)
            self.select_row(row)
            self.after_save(row)

    def after_apply(self, row: dict) -> None:
        """Hook: the edited row is in the sheet, the database is not saved yet."""

    def after_save(self, row: dict) -> None:
        """Hook: the edited row was saved."""

    def select_row(self, row: dict) -> bool:
        for r in range(self.model.rowCount()):
            if self.model.row_at(r) is row:
                index = self.proxy.mapFromSource(self.model.index(r, 0))
                if index.isValid():
                    self.table.selectRow(index.row())
                    self.table.scrollTo(index)
                    return True
                return False
        return False

    def clear_filters(self) -> None:
        self.filter_bar.search.clear()
        self.column_filters.clear()
        self.proxy.set_extra(None)

    def show_record(self, row: dict) -> None:
        """Select a row (filters hiding it are cleared) and open it in the detail panel."""
        if not self.select_row(row):
            self.clear_filters()
            self.select_row(row)
        self.open_editor(row, False)

    def marked_rows(self) -> list[dict]:
        if self.checkable and self.model.checked_rows():
            return self.model.checked_rows()
        return self.selected_rows()

    def delete_rows(self) -> None:
        self._delete(self.marked_rows())

    def delete_current(self) -> None:
        if self.current is not None and not self.is_new:
            self._delete([self.current])

    def _delete(self, rows: list[dict]) -> None:
        if not rows:
            QMessageBox.information(self, "Delete", "Select the rows to delete first.")
            return
        answer = QMessageBox.question(self, "Delete", f"Delete {len(rows)} record(s) from '{self.sheet_name}'?")
        if answer != QMessageBox.Yes:
            return
        if not self.remove(rows):
            self.state.discard()
            return
        if self.current is not None and not any(r is self.current for r in self.sheet.rows):
            self.close_editor()
        self.after_delete(rows)
        self.state.save(self, f"Delete {self.sheet_name}")

    def remove(self, rows: list[dict]) -> bool:
        """Take the rows out of the sheet; False (after a message) when nothing may change."""
        ids = {id(r) for r in rows}
        self.sheet.rows = [r for r in self.sheet.rows if id(r) not in ids]
        return True

    def after_delete(self, rows: list[dict]) -> None:
        """Hook for subclasses."""
