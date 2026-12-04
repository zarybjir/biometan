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


def clean_path(path) -> str:
    """Strip whitespace and quotes (Windows 'Copy as path' adds them)."""
    return str(path).strip().strip('"').strip("'").strip()


def _match_sheet(name: str, available: list[str], file_name: str) -> str:
    if name in available:
        return name
    for candidate in available:
        if candidate.strip().casefold() == name.casefold():
            return candidate
    raise StoreError(f"Sheet '{name}' not found in {file_name}. "
                     f"Sheets in the file: {', '.join(available)}")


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
        self.header_row = 1  # Excel row number of the header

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


def _header_key(value) -> str:
    """Comparison key for headers: case, spaces, '_' and '-' ignored."""
    text = (to_text(value) or "").casefold()
    return "".join(ch for ch in text if ch.isalnum() or ch in "[]/()")


def _find_header_row(definition: SheetDef, matrix: list[list]) -> int:
    wanted = {_header_key(c) for c in definition.required}
    best, best_hits = 0, -1
    for index, row in enumerate(matrix[:15]):
        hits = len(wanted & {_header_key(v) for v in row if not is_blank(v)})
        if hits > best_hits:
            best, best_hits = index, hits
    return best


def _rows_from_matrix(definition: SheetDef, matrix: list[list]) -> Sheet:
    if not matrix:
        raise StoreError(f"Sheet '{definition.name}' is empty (missing header row).")
    header_index = _find_header_row(definition, matrix)
    header_row = matrix[header_index]
    last = max((i for i, v in enumerate(header_row) if not is_blank(v)), default=-1)
    headers = [_clean_header(header_row[i], i + 1) for i in range(last + 1)]
    # Map headers that differ only in case/spacing to the names used by the tool
    known = {_header_key(name): name for name in
             list(definition.required) + list(definition.types) + list(definition.formulas)
             + list(definition.read_only) + list(definition.key_columns)}
    headers = [known.get(_header_key(h), h) if not h.startswith("_col") else h for h in headers]
    missing = [col for col in definition.required if col not in headers]
    if missing:
        found = ", ".join(h for h in headers if not h.startswith("_col"))
        raise StoreError(
            f"Sheet '{definition.name}' is missing columns: {', '.join(missing)}.\n"
            f"Header row {header_index + 1} contains: {found}")
    rows = []
    for raw in matrix[header_index + 1:]:
        values = list(raw) + [None] * (len(headers) - len(raw))
        if all(is_blank(values[i]) for i in range(len(headers))
               if headers[i] not in definition.read_only):
            continue
        row = {h: coerce(definition.type_of(h), values[i]) for i, h in enumerate(headers)}
        rows.append(row)
    sheet = Sheet(definition, headers, rows)
    sheet.header_row = header_index + 1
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
        self.path = Path(clean_path(path))
        self.sheets: dict[str, Sheet] = {}
        self.loaded_mtime: float | None = None

    # ------------------------------------------------------------------ load
    def load(self) -> "Database":
        text = str(self.path)
        if text.lower().startswith(("http:", "https:")) or "sharepoint" in text.lower():
            raise StoreError("The database path is a web link. Use the path of the file on disk "
                             "(e.g. a synchronised OneDrive/SharePoint folder or a network drive).")
        if not self.path.exists():
            raise StoreError(f"Database file not found: {self.path}")
        if self.path.name.startswith("~$"):
            raise StoreError(f"'{self.path.name}' is an Excel lock file, select the database itself.")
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
                actual = _match_sheet(name, workbook.sheetnames, self.path.name)
                out[name] = [list(r) for r in workbook[actual].iter_rows(values_only=True)]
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
                actual = _match_sheet(name, workbook.sheets, self.path.name)
                matrix = []
                with workbook.get_sheet(actual) as sheet:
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
        before = self.path.stat().st_mtime
        suffix = self.path.suffix.lower()
        if suffix == ".xlsb":
            self._write_xlwings()
        else:
            self._write_openpyxl()
        after = self.path.stat().st_mtime
        if after == before:
            raise StoreError("The database file was not written (the modification time did not change). "
                             "Check that the file is not open read-only and that you can write to the folder.")
        self.loaded_mtime = after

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
            excel_row = offset + sheet.header_row + 1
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
            ws = workbook[_match_sheet(name, workbook.sheetnames, self.path.name)]
            old_max = ws.max_row
            writable = [i + 1 for i, h in enumerate(sheet.headers)
                        if h not in sheet.definition.read_only and not h.startswith("_col")]
            for excel_row, excel_col, value in self._cell_plan(sheet):
                cell = ws.cell(row=excel_row, column=excel_col)
                cell.value = value
                first = sheet.header_row + 1
                if excel_row > first and not cell.has_style:
                    template = ws.cell(row=first, column=excel_col)
                    if template.has_style:
                        cell._style = copy(template._style)
            for excel_row in range(len(sheet.rows) + sheet.header_row + 1, old_max + 1):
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
        book, own_app = self._xlwings_book(xw)
        try:
            try:
                read_only = bool(book.api.ReadOnly)
            except Exception:
                read_only = False
            if read_only:
                raise StoreError("The database is open read-only in Excel (probably opened by another user). "
                                 "Close it there and repeat the change.")
            names = [sh.name for sh in book.sheets]
            for name, sheet in self.sheets.items():
                ws = book.sheets[_match_sheet(name, names, self.path.name)]
                last_used = ws.used_range.last_cell.row
                cells: dict[tuple[int, int], object] = {}
                for excel_row, excel_col, value in self._cell_plan(sheet):
                    cells[(excel_row, excel_col)] = value
                writable = [i + 1 for i, h in enumerate(sheet.headers)
                            if h not in sheet.definition.read_only and not h.startswith("_col")]
                first = sheet.header_row + 1
                last_row = max(len(sheet.rows) + sheet.header_row, last_used)
                if last_row < first:
                    continue
                for col in writable:
                    column_values = [[cells.get((r, col))] for r in range(first, last_row + 1)]
                    ws.range((first, col), (last_row, col)).value = column_values
            book.save()
        finally:
            if own_app is not None:
                try:
                    book.close()
                finally:
                    own_app.quit()

    def _xlwings_book(self, xw):  # pragma: no cover - needs Excel on Windows
        """The workbook if it is already open in Excel, otherwise open it in a hidden instance."""
        target = os.path.normcase(os.path.abspath(self.path))
        same_name = None
        for app in xw.apps:
            for book in app.books:
                try:
                    full = book.fullname
                except Exception:
                    continue
                if "://" in full:  # OneDrive/SharePoint path reported as URL
                    if book.name.casefold() == self.path.name.casefold():
                        same_name = book
                    continue
                if os.path.normcase(os.path.abspath(full)) == target:
                    return book, None
        if same_name is not None:
            return same_name, None
        app = xw.App(visible=False, add_book=False)
        app.display_alerts = False
        try:
            return app.books.open(str(self.path), update_links=False), app
        except Exception:
            app.quit()
            raise
