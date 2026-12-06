"""One sheet of the workbook in memory: rows as dicts keyed by the header text.

The sheet also keeps the raw cell values of the file (``Sheet.disk``) and computes which cells a
save has to write (``Sheet.changes``): a cell the user did not change keeps its original value,
even when its row moves (rows are kept dense below the header).
"""
from __future__ import annotations

import re
from datetime import date, datetime, time as day_time, timedelta

from . import schema
from .ooxml import column_letter, serial
from .schema import SheetDef
from .util import is_blank, month_start, to_datetime, to_float, to_int, to_text, yes_no
from .workbook import StoreError
from .writers import CellOp, SheetOps


def coerce(kind: str, value):
    if is_blank(value):
        return None
    if kind == schema.INT:
        return to_int(value)
    if kind == schema.NUMBER:
        return to_float(value)
    if kind in (schema.DATE, schema.DATETIME):
        moment = to_datetime(value)
        if moment is not None and kind == schema.DATE:
            moment = datetime(moment.year, moment.month, moment.day)
        return moment
    if kind == schema.MONTH:
        return month_start(value)
    if kind == schema.BOOL_TEXT:
        return {True: schema.YES, False: schema.NO}.get(yes_no(value), to_text(value))
    return to_text(value)


_NUMBER_TEXT = re.compile(r"^[+-]?\d+(\.\d+)?$")


def cell_key(value):
    """Comparison key of a raw cell value: the file may return a date as a serial number, a
    number as float, text with spaces around; Excel turns text like '123' into a number."""
    if is_blank(value):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 9)
    if isinstance(value, (datetime, date, day_time, timedelta)):
        return round(serial(value), 6)
    text = str(value).strip()
    return round(float(text), 9) if _NUMBER_TEXT.match(text) else text


def _comparable(value):
    """Normalised in-memory value (numbers as rounded floats, text stripped)."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 9)
    if isinstance(value, datetime):
        return value.replace(microsecond=0)
    if isinstance(value, str):
        return value.strip() or None
    return value


def cell_at(values, index: int):
    return values[index] if values is not None and index < len(values) else None


class Sheet:
    def __init__(self, definition: SheetDef, headers: list[str], rows: list[dict]):
        self.definition = definition
        self.headers = headers
        self.rows = rows
        self.header_row = 1                 # Excel row of the header
        self.header_keys = [header_key(h) for h in headers]   # header cells as in the file
        self.file_name = definition.name    # name of the sheet in the workbook
        self.disk: dict[int, tuple] = {}    # Excel row -> raw cell values in the file (rows with content)
        self.data_end = 1 + len(rows)       # last Excel row with data in the file
        self.row_numbers: list[int] = list(range(2, 2 + len(rows)))   # Excel row of each loaded row
        self._origin: dict[int, tuple[dict, int, tuple]] = {}         # id(row) -> (row, Excel row, values)
        columns = {h: i for i, h in enumerate(headers)}
        self.formula_columns = {columns[h] for h in definition.formulas if h in columns}
        self.writable = [i for i, h in enumerate(headers) if h not in definition.read_only]

    @property
    def name(self) -> str:
        return self.definition.name

    def type_of(self, column: str) -> str:
        return self.definition.type_of(column)

    def new_row(self) -> dict:
        return {header: None for header in self.headers}

    def editable_headers(self) -> list[str]:
        hidden = set(self.definition.read_only) | set(self.definition.formulas)
        return [h for h in self.headers if not h.startswith("_col") and h not in hidden]

    def data_columns(self) -> list[int]:
        """Columns compared with the file: written and not formulas."""
        return [i for i in self.writable if i not in self.formula_columns]

    def next_id(self, column: str = "Id") -> int:
        values = [to_int(row.get(column)) for row in self.rows]
        values = [v for v in values if v is not None]
        return (max(values) if values else 0) + 1

    def values(self, row: dict) -> tuple:
        return tuple(row.get(h) for h in self.headers)

    def fingerprint(self) -> list[tuple]:
        return [self.values(row) for row in self.rows]

    def formula(self, column: int, excel_row: int) -> str:
        """Formula of a formula column for one row, without '='."""
        template = self.definition.formulas[self.headers[column]]
        for i, header in enumerate(self.headers):
            template = template.replace("{col:" + header + "}", column_letter(i + 1))
        return template.replace("{row}", str(excel_row)).lstrip("=")

    def output(self, row: dict) -> tuple:
        """Cell values to write for a row: a cell unchanged since loading keeps its value from the
        file (text in a number column, a number in a text column, time of day ...)."""
        origin = self._origin.get(id(row))
        if origin is None or origin[0] is not row:
            return self.values(row)
        raw, loaded = self.disk.get(origin[1]), origin[2]
        out = []
        for i, header in enumerate(self.headers):
            value = row.get(header)
            if raw is not None and (loaded[i] == value or _comparable(loaded[i]) == _comparable(value)):
                value = cell_at(raw, i)
            out.append(value)
        return tuple(out)

    def changes(self) -> SheetOps:
        """Cells to write so that the file holds the rows in memory (dense below the header)."""
        first = self.header_row + 1
        new_end = self.header_row + len(self.rows)
        old_end = max(self.data_end, self.header_row)
        plan = SheetOps(self.file_name, self.header_row, len(self.headers), old_end, new_end,
                        formulas=set(self.formula_columns), writable=set(self.writable))
        for number in range(first, max(new_end, old_end) + 1):
            old = self.disk.get(number)
            row = self.rows[number - first] if number <= new_end else None
            if row is None:
                if old is not None:
                    plan.planned[number] = None
                    plan.ops += [CellOp(number, c, None) for c in self.writable
                                 if c in self.formula_columns or not is_blank(cell_at(old, c))]
                continue
            origin = self._origin.get(id(row))
            if origin is not None and origin[0] is row and origin[1] == number and origin[2] == self.values(row):
                continue                                    # unchanged and in place
            new = self.output(row)
            plan.planned[number] = new
            for c in self.writable:
                same = old is not None and cell_key(cell_at(old, c)) == cell_key(new[c])
                if c in self.formula_columns:
                    if not same:
                        plan.ops.append(CellOp(number, c, new[c], self.formula(c, number), fresh=old is None))
                elif not same:
                    plan.ops.append(CellOp(number, c, new[c]))
        return plan

    def row_changes(self) -> tuple[list[dict], list[tuple[tuple, dict]], list[tuple]]:
        """Rows since loading / the last save: (added rows, (old values, row) of changed rows,
        old values of deleted rows). Values are tuples in the order of ``headers``."""
        current = {id(row) for row in self.rows}
        added, changed = [], []
        for row in self.rows:
            origin = self._origin.get(id(row))
            if origin is None or origin[0] is not row:
                added.append(row)
            elif origin[2] != self.values(row):
                changed.append((origin[2], row))
        deleted = [values for key, (row, _, values) in self._origin.items() if key not in current]
        return added, changed, deleted

    def saved(self, plan: SheetOps) -> None:
        """The plan is in the file now."""
        for number, values in plan.planned.items():
            if values is None:
                self.disk.pop(number, None)
            else:
                self.disk[number] = values
        self._remember(self.header_row + 1)

    def _remember(self, first: int) -> None:
        self.data_end = self.header_row + len(self.rows)
        self.row_numbers = list(range(first, first + len(self.rows)))
        self._origin = {id(row): (row, first + i, self.values(row)) for i, row in enumerate(self.rows)}


def _clean_header(value, index: int) -> str:
    text = to_text(value)
    return text if text else f"_col{index}"


def header_key(value) -> str:
    """Comparison key for headers: case, spaces, '_' and '-' ignored."""
    text = (to_text(value) or "").casefold()
    return "".join(ch for ch in text if ch.isalnum() or ch in "[]/()")


def _find_header_row(definition: SheetDef, matrix: list[list]) -> int:
    wanted = {header_key(c) for c in definition.required}
    best, best_hits = 0, -1
    for index, row in enumerate(matrix[:15]):
        hits = len(wanted & {header_key(v) for v in row if not is_blank(v)})
        if hits > best_hits:
            best, best_hits = index, hits
    return best


_COLUMN_NAMES = {schema.CONTRACTS: schema.C, schema.TRANCHES: schema.T, schema.POS: schema.P}


def _known_columns(definition: SheetDef) -> dict[str, str]:
    """Header key -> column name used by the tool (headers differing in case/spacing are mapped)."""
    names = [v for k, v in vars(_COLUMN_NAMES.get(definition.name, object)).items()
             if not k.startswith("_") and isinstance(v, str)]
    names += list(definition.required) + list(definition.types) + list(definition.formulas) \
        + list(definition.read_only) + list(definition.key_columns)
    return {header_key(name): name for name in names}


def rows_from_matrix(definition: SheetDef, matrix: list[list], warnings: list[str] | None = None) -> Sheet:
    if not matrix:
        raise StoreError(f"Sheet '{definition.name}' is empty (missing header row).")
    header_index = _find_header_row(definition, matrix)
    header_row = matrix[header_index]
    # columns: up to the last header or the last value in the data (unnamed columns move with the row)
    width = max((i + 1 for i, v in enumerate(header_row) if not is_blank(v)), default=0)
    for raw in matrix[header_index + 1:]:
        for i in range(len(raw) - 1, width - 1, -1):
            if not is_blank(raw[i]):
                width = i + 1
                break
    known = _known_columns(definition)
    headers, seen = [], set()
    for i in range(width):
        header = _clean_header(cell_at(header_row, i), i + 1)
        if not header.startswith("_col"):
            header = known.get(header_key(header), header)
        if header in seen:
            base, n = header, 2
            while f"{base} ({n})" in seen:
                n += 1
            header = f"{base} ({n})"
            if warnings is not None:
                warnings.append(f"Sheet '{definition.name}': column '{base}' appears more than once; "
                                f"column {column_letter(i + 1)} is read as '{header}'.")
        seen.add(header)
        headers.append(header)
    missing = [col for col in definition.required if col not in headers]
    if missing:
        found = ", ".join(h for h in headers if not h.startswith("_col"))
        raise StoreError(
            f"Sheet '{definition.name}' is missing columns: {', '.join(missing)}.\n"
            f"Header row {header_index + 1} contains: {found}")
    kinds = [definition.type_of(h) for h in headers]
    data = [i for i, h in enumerate(headers) if h not in definition.read_only and h not in definition.formulas]
    rows, row_numbers, disk = [], [], {}
    data_end = header_index + 1
    for offset, raw in enumerate(matrix[header_index + 1:]):
        number = header_index + 2 + offset
        values = tuple(raw[:width]) + (None,) * (width - len(raw))
        if all(is_blank(v) for v in values):
            continue
        disk[number] = values
        if all(is_blank(values[i]) for i in data):
            continue
        data_end = number
        rows.append({h: coerce(kinds[i], values[i]) for i, h in enumerate(headers)})
        row_numbers.append(number)
    sheet = Sheet(definition, headers, rows)
    sheet.header_row = header_index + 1
    sheet.header_keys = [header_key(v) for v in list(header_row[:width]) + [None] * (width - len(header_row))]
    sheet.disk = {n: v for n, v in disk.items() if n <= data_end}
    sheet.data_end = data_end
    sheet.row_numbers = row_numbers
    recompute_values(sheet)
    sheet._origin = {id(row): (row, n, sheet.values(row)) for row, n in zip(rows, row_numbers)}
    return sheet


def recompute_values(sheet: Sheet) -> None:
    """Recompute formula columns in memory (cached values may be missing)."""
    if sheet.name == schema.TRANCHES:
        for row in sheet.rows:
            row[schema.T.VALUE] = tranche_value(row)


def tranche_value(row: dict) -> float | None:
    """Value [EUR] = quantity x unit price (the formula of the column)."""
    qty = to_float(row.get(schema.T.QUANTITY))
    price = to_float(row.get(schema.T.UNIT_PRICE))
    return round(qty * price, 2) if qty is not None and price is not None else None
