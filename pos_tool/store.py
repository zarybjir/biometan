"""Reading and writing the Biomethane Register workbook.

Supported formats:
* .xlsx / .xlsm  read and write through openpyxl (no Excel needed)
* .xlsb          read through pyxlsb, write through Excel (xlwings, Windows only)

Every sheet is loaded into memory as a list of dict rows keyed by the header
text. Saving rewrites the data area (row 2 onwards) of the Contracts, Tranches
and PoS sheets; header row, formatting and other sheets stay untouched.
"""
from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path

from . import schema
from .schema import SheetDef
from .util import is_blank, to_datetime, to_float, to_int, to_text


class StoreError(Exception):
    pass


class ConflictError(StoreError):
    """The workbook was changed on disk after it was loaded."""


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
        moment = to_datetime(value)
        return datetime(moment.year, moment.month, 1) if moment else None
    if kind == schema.BOOL_TEXT:
        text = (to_text(value) or "").casefold()
        if text in ("yes", "y", "true", "1", "ano"):
            return schema.YES
        if text in ("no", "n", "false", "0", "ne"):
            return schema.NO
        return to_text(value)
    return to_text(value)


def column_letter(index: int) -> str:
    """1-based column index -> Excel letter."""
    letters = ""
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


class Sheet:
    def __init__(self, definition: SheetDef, headers: list[str], rows: list[dict]):
        self.definition = definition
        self.headers = headers
        self.rows = rows

    @property
    def name(self) -> str:
        return self.definition.name

    def type_of(self, column: str) -> str:
        return self.definition.type_of(column)

    def new_row(self) -> dict:
        return {header: None for header in self.headers}

    def coerce_row(self, row: dict) -> dict:
        return {header: coerce(self.type_of(header), row.get(header)) for header in self.headers}

    def editable_headers(self) -> list[str]:
        hidden = set(self.definition.read_only) | set(self.definition.formulas)
        return [h for h in self.headers if not h.startswith("_col") and h not in hidden]

    def next_id(self, column: str = "Id") -> int:
        values = [to_int(row.get(column)) for row in self.rows]
        values = [v for v in values if v is not None]
        return (max(values) if values else 0) + 1


def _clean_header(value, index: int) -> str:
    text = to_text(value)
    return text if text else f"_col{index}"


def _rows_from_matrix(definition: SheetDef, matrix: list[list]) -> Sheet:
    if not matrix:
        raise StoreError(f"Sheet '{definition.name}' is empty (missing header row).")
    header_row = matrix[0]
    last = max((i for i, v in enumerate(header_row) if not is_blank(v)), default=-1)
    headers = [_clean_header(header_row[i], i + 1) for i in range(last + 1)]
    missing = [col for col in definition.required if col not in headers]
    if missing:
        raise StoreError(
            f"Sheet '{definition.name}' is missing columns: {', '.join(missing)}")
    rows = []
    for raw in matrix[1:]:
        values = list(raw) + [None] * (len(headers) - len(raw))
        if all(is_blank(values[i]) for i in range(len(headers))
               if headers[i] not in definition.read_only):
            continue
        row = {h: coerce(definition.type_of(h), values[i]) for i, h in enumerate(headers)}
        rows.append(row)
    sheet = Sheet(definition, headers, rows)
    _recompute(sheet)
    return sheet


def _recompute(sheet: Sheet) -> None:
    """Recompute formula columns in memory (cached values may be missing)."""
    if sheet.name == schema.TRANCHES:
        for row in sheet.rows:
            qty = to_float(row.get(schema.T.QUANTITY))
            price = to_float(row.get(schema.T.UNIT_PRICE))
            row[schema.T.VALUE] = round(qty * price, 2) if qty is not None and price is not None else None


def recompute(sheet: Sheet) -> None:
    _recompute(sheet)


class Database:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.sheets: dict[str, Sheet] = {}
        self.loaded_mtime: float | None = None

    # ------------------------------------------------------------------ load
    def load(self) -> "Database":
        if not self.path.exists():
            raise StoreError(f"Database file not found: {self.path}")
        suffix = self.path.suffix.lower()
        if suffix == ".xlsb":
            matrices = self._read_xlsb()
        elif suffix in (".xlsx", ".xlsm"):
            matrices = self._read_openpyxl()
        else:
            raise StoreError(f"Unsupported database format: {suffix}")
        self.sheets = {name: _rows_from_matrix(d, matrices[name]) for name, d in schema.SHEETS.items()}
        self.loaded_mtime = self.path.stat().st_mtime
        return self

    def _read_openpyxl(self) -> dict[str, list[list]]:
        import openpyxl
        workbook = openpyxl.load_workbook(self.path, data_only=True, read_only=True)
        try:
            out = {}
            for name in schema.SHEETS:
                if name not in workbook.sheetnames:
                    raise StoreError(f"Sheet '{name}' not found in {self.path.name}")
                out[name] = [list(r) for r in workbook[name].iter_rows(values_only=True)]
            return out
        finally:
            workbook.close()

    def _read_xlsb(self) -> dict[str, list[list]]:
        try:
            from pyxlsb import open_workbook
        except ImportError as exc:  # pragma: no cover
            raise StoreError("Reading .xlsb needs the 'pyxlsb' package.") from exc
        out = {}
        with open_workbook(str(self.path)) as workbook:
            for name in schema.SHEETS:
                if name not in workbook.sheets:
                    raise StoreError(f"Sheet '{name}' not found in {self.path.name}")
                matrix = []
                with workbook.get_sheet(name) as sheet:
                    for row in sheet.rows():
                        values = [None] * (max((c.c for c in row), default=-1) + 1)
                        for cell in row:
                            values[cell.c] = cell.v
                        matrix.append(values)
                out[name] = matrix
        return out

    def sheet(self, name: str) -> Sheet:
        return self.sheets[name]

    @property
    def contracts(self) -> Sheet:
        return self.sheets[schema.CONTRACTS]

    @property
    def tranches(self) -> Sheet:
        return self.sheets[schema.TRANCHES]

    @property
    def pos(self) -> Sheet:
        return self.sheets[schema.POS]

    # ------------------------------------------------------------------ save
    def changed_on_disk(self) -> bool:
        return (self.loaded_mtime is not None and self.path.exists()
                and abs(self.path.stat().st_mtime - self.loaded_mtime) > 1e-6)

    def save(self, backup_dir: str | None = None, keep_backups: int = 20, force: bool = False) -> None:
        if not force and self.changed_on_disk():
            raise ConflictError(
                "The database file was changed by someone else after it was loaded. "
                "Reload the data and repeat the change.")
        for sheet in self.sheets.values():
            _recompute(sheet)
        if backup_dir:
            self._backup(Path(backup_dir), keep_backups)
        suffix = self.path.suffix.lower()
        if suffix == ".xlsb":
            self._write_xlwings()
        else:
            self._write_openpyxl()
        self.loaded_mtime = self.path.stat().st_mtime

    def _backup(self, folder: Path, keep: int) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target = folder / f"{self.path.stem}_{stamp}{self.path.suffix}"
        shutil.copy2(self.path, target)
        backups = sorted(folder.glob(f"{self.path.stem}_*{self.path.suffix}"))
        for old in backups[:-keep] if keep > 0 else []:
            try:
                old.unlink()
            except OSError:
                pass

    def _cell_plan(self, sheet: Sheet):
        """Yield (excel_row, excel_col, value) for every writable cell."""
        definition = sheet.definition
        letters = {h: column_letter(i + 1) for i, h in enumerate(sheet.headers)}
        for offset, row in enumerate(sheet.rows):
            excel_row = offset + 2
            for col_index, header in enumerate(sheet.headers):
                if header in definition.read_only or header.startswith("_col"):
                    continue
                if header in definition.formulas:
                    template = definition.formulas[header]
                    for name, letter in letters.items():
                        template = template.replace("{col:" + name + "}", letter)
                    value = template.replace("{row}", str(excel_row))
                else:
                    value = row.get(header)
                yield excel_row, col_index + 1, value

    def _write_openpyxl(self) -> None:
        import openpyxl
        from copy import copy
        keep_vba = self.path.suffix.lower() == ".xlsm"
        workbook = openpyxl.load_workbook(self.path, keep_vba=keep_vba)
        for name, sheet in self.sheets.items():
            ws = workbook[name]
            old_max = ws.max_row
            writable = [i + 1 for i, h in enumerate(sheet.headers)
                        if h not in sheet.definition.read_only and not h.startswith("_col")]
            for excel_row, excel_col, value in self._cell_plan(sheet):
                cell = ws.cell(row=excel_row, column=excel_col)
                cell.value = value
                if excel_row > 2 and not cell.has_style:
                    template = ws.cell(row=2, column=excel_col)
                    if template.has_style:
                        cell._style = copy(template._style)
            for excel_row in range(len(sheet.rows) + 2, old_max + 1):
                for col in writable:
                    ws.cell(row=excel_row, column=col).value = None
        tmp = self.path.with_name(f"~tmp_{self.path.name}")
        workbook.save(tmp)
        os.replace(tmp, self.path)

    def _write_xlwings(self) -> None:  # pragma: no cover - needs Excel on Windows
        try:
            import xlwings as xw
        except ImportError as exc:
            raise StoreError(
                "Saving an .xlsb database needs Microsoft Excel and the 'xlwings' package "
                "(pip install xlwings). Alternatively save the database as .xlsx.") from exc
        app = xw.App(visible=False, add_book=False)
        app.display_alerts = False
        try:
            book = app.books.open(str(self.path))
            for name, sheet in self.sheets.items():
                ws = book.sheets[name]
                last_used = ws.used_range.last_cell.row
                cells: dict[tuple[int, int], object] = {}
                for excel_row, excel_col, value in self._cell_plan(sheet):
                    cells[(excel_row, excel_col)] = value
                writable = sorted({c for _, c in cells} or
                                  {i + 1 for i, h in enumerate(sheet.headers)
                                   if h not in sheet.definition.read_only})
                last_row = max(len(sheet.rows) + 1, last_used)
                for col in writable:
                    column_values = [[cells.get((r, col))] for r in range(2, last_row + 1)]
                    if column_values:
                        ws.range((2, col), (last_row, col)).value = column_values
            book.save()
            book.close()
        finally:
            app.quit()
