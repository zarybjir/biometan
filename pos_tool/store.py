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
import sys
import time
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


def _fingerprint(sheet: "Sheet") -> list[tuple]:
    """Row values as tuples; used to find changed sheets and changed rows."""
    return [tuple(row.get(h) for h in sheet.headers) for row in sheet.rows]


def changed_row_runs(old: list[tuple], new: list[tuple]) -> list[tuple[int, int]]:
    """0-based (start, end) runs of rows that must be written: changed or added rows,
    plus rows that held data before and are now beyond the end (to clear them)."""
    indices = [i for i in range(min(len(old), len(new))) if old[i] != new[i]]
    indices += list(range(min(len(old), len(new)), max(len(old), len(new))))
    runs: list[tuple[int, int]] = []
    for i in indices:
        if runs and i == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], i)
        else:
            runs.append((i, i))
    return runs


def _comparable(value):
    """Normalise a cell value for read-back comparison (Excel stores numbers as doubles)."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return round(float(value), 9)
    if isinstance(value, datetime):
        return value.replace(microsecond=0)
    if isinstance(value, str):
        return value.strip() or None
    return value


def _data_columns(sheet: "Sheet") -> list[str]:
    skip = set(sheet.definition.formulas) | set(sheet.definition.read_only)
    return [h for h in sheet.headers if h not in skip and not h.startswith("_col")]


def _content(rows: list[dict], columns: list[str]) -> list[tuple]:
    return [tuple(_comparable(row.get(h)) for h in columns) for row in rows]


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
        self.data_end = 1 + len(rows)  # Excel row of the last data row in the file (load / last save)
        self.row_numbers: list[int] = list(range(2, 2 + len(rows)))  # Excel row of each loaded row
        self.file_name = definition.name  # name of the sheet in the workbook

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
    row_numbers = []
    data_end = header_index + 1
    for offset, raw in enumerate(matrix[header_index + 1:]):
        values = list(raw) + [None] * (len(headers) - len(raw))
        if all(is_blank(values[i]) for i in range(len(headers))
               if headers[i] not in definition.read_only and headers[i] not in definition.formulas):
            continue
        data_end = header_index + 2 + offset
        row = {h: coerce(definition.type_of(h), values[i]) for i, h in enumerate(headers)}
        rows.append(row)
        row_numbers.append(header_index + 2 + offset)
    sheet = Sheet(definition, headers, rows)
    sheet.header_row = header_index + 1
    sheet.data_end = data_end
    sheet.row_numbers = row_numbers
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
    _sql_failed = False     # SQL (ACE) saving failed once: 'auto' goes straight to Excel
    def __init__(self, path: str | os.PathLike):
        self.path = Path(clean_path(path))
        self.sheets: dict[str, Sheet] = {}
        self.loaded_mtime: float | None = None
        self.snapshot: dict[str, list[tuple]] = {}   # row values per sheet at load/save
        self.load_seconds = 0.0
        self.save_seconds = 0.0
        self.save_method = ""        # writer used by the last save
        self.save_note = ""          # e.g. why a fallback writer was used
        self._actual: dict[str, str] = {}   # schema sheet name -> name in the workbook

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
        if suffix not in (".xlsb", ".xlsx", ".xlsm"):
            raise StoreError(f"Unsupported database format: {suffix}")
        started = time.perf_counter()
        matrices = self._read_calamine()
        if matrices is None:
            matrices = self._read_xlsb() if suffix == ".xlsb" else self._read_openpyxl()
        self.sheets = {name: _rows_from_matrix(d, matrices[name]) for name, d in schema.SHEETS.items()}
        for name, sheet in self.sheets.items():
            sheet.file_name = self._actual.get(name, name)
        self.loaded_mtime = self.path.stat().st_mtime
        self.snapshot = {name: _fingerprint(sheet) for name, sheet in self.sheets.items()}
        self.load_seconds = time.perf_counter() - started
        return self

    def _read_calamine(self, names=None) -> dict[str, list[list]] | None:
        """Fast reader (Rust) for .xlsb/.xlsx/.xlsm; None when the package is missing."""
        try:
            from python_calamine import CalamineWorkbook
        except ImportError:
            return None
        workbook = CalamineWorkbook.from_path(str(self.path))
        try:
            out = {}
            for name in names or schema.SHEETS:
                actual = _match_sheet(name, workbook.sheet_names, self.path.name)
                self._actual[name] = actual
                out[name] = workbook.get_sheet_by_name(actual).to_python(skip_empty_area=False)
            return out
        finally:
            close = getattr(workbook, "close", None)
            if close:
                close()

    def _read_openpyxl(self) -> dict[str, list[list]]:
        import openpyxl
        workbook = openpyxl.load_workbook(self.path, data_only=True, read_only=True)
        try:
            out = {}
            for name in schema.SHEETS:
                actual = _match_sheet(name, workbook.sheetnames, self.path.name)
                self._actual[name] = actual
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
                self._actual[name] = actual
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

    def excel_has_it_open(self) -> bool:
        """Excel keeps a lock file ~$name next to an open workbook."""
        return self.path.with_name("~$" + self.path.name[2:]).exists() or \
            self.path.with_name("~$" + self.path.name).exists()

    def writers(self, method: str = "auto") -> list[str]:
        """Writers to try, in order.

        xml      - .xlsx/.xlsm: changed rows straight into the sheet XML (fast, no Excel)
        sql      - ACE OLEDB: only changed cells, Excel is not started (Windows + Office/ACE)
        excel    - xlwings: changed rows through Excel; used when the file is open in Excel
        openpyxl - rewrites the whole file; .xlsx/.xlsm only, works everywhere"""
        method = (os.environ.get("POS_TOOL_WRITER") or method or "auto").lower()
        if method != "auto":
            return [method]
        xlsb = self.path.suffix.lower() == ".xlsb"
        # .xlsx/.xlsm: the XML writer first (a fraction of a second, Excel not needed)
        first = [] if xlsb else ["xml"]
        if not sys.platform.startswith("win"):
            return [] if xlsb else first + ["openpyxl"]
        if Database._sql_failed:           # do not try a failing driver again in this session
            order = first + ["excel"]
            return order if xlsb else order + ["openpyxl"]
        # Excel next: with the hidden Excel already running a save takes under a second and keeps
        # every workbook feature; the ACE driver (sql) did not accept cell addressing on real files
        order = first + ["excel", "sql"]
        return order if xlsb else order + ["openpyxl"]

    def changed_by_others(self) -> list[str]:
        """Sheets whose content on disk differs from what was loaded / last saved.

        The file time alone is not enough: OneDrive sync, Excel AutoSave or the save itself
        touch the file without changing the data. Formula and read-only columns are ignored."""
        matrices = self._read_calamine(list(self.sheets))
        if matrices is None:
            matrices = self._read_xlsb() if self.path.suffix.lower() == ".xlsb" else self._read_openpyxl()
        others = []
        for name, sheet in self.sheets.items():
            disk = _rows_from_matrix(sheet.definition, matrices[name])
            columns = _data_columns(sheet)
            loaded = [dict(zip(sheet.headers, values)) for values in self.snapshot.get(name, [])]
            if _content(loaded, columns) != _content(disk.rows, columns):
                others.append(name)
            else:
                sheet.row_numbers, sheet.data_end = disk.row_numbers, disk.data_end
        if not others:
            self.loaded_mtime = self.path.stat().st_mtime
        return others

    def changed_sheets(self) -> list[str]:
        return [name for name, sheet in self.sheets.items()
                if self.snapshot.get(name) != _fingerprint(sheet)]

    def save(self, backup_dir: str | None = None, keep_backups: int = 20, force: bool = False,
             method: str = "auto") -> None:
        if not force and self.changed_on_disk():
            others = self.changed_by_others()
            if others:
                raise ConflictError(
                    f"The database file was changed by someone else after it was loaded "
                    f"(sheet {', '.join(others)}). Reload the data and repeat the change.")
        started = time.perf_counter()
        for sheet in self.sheets.values():
            _recompute(sheet)
        changed = self.changed_sheets()
        if not changed:
            self.save_seconds = 0.0
            return
        backup = self._backup(Path(backup_dir), keep_backups) if backup_dir else None
        before = self.path.stat().st_mtime
        writers = self.writers(method)
        if not writers:
            raise StoreError("Saving an .xlsb database needs Windows with Microsoft Excel or the "
                             "Microsoft Access Database Engine. Alternatively save the database as .xlsx.")
        notes = []
        for index, writer in enumerate(writers):
            try:
                if writer == "xml":
                    self._write_xml(changed, backup)
                elif writer == "sql":
                    self._write_sql(changed, backup)
                elif writer == "excel":
                    from . import excel_thread
                    excel_thread.call(self._write_xlwings, changed)
                elif writer == "openpyxl":
                    self._write_openpyxl(changed)
                else:
                    raise StoreError(f"Unknown save method: {writer}")
                self.save_method = writer
                break
            except Exception as exc:
                if writer == "sql" and method == "auto":
                    Database._sql_failed = True
                if index == len(writers) - 1 or isinstance(exc, ConflictError):
                    raise
                notes.append(f"{writer}: {exc}")
        self.save_note = "; ".join(notes)
        after = self.path.stat().st_mtime
        if after == before:
            raise StoreError("The database file was not written (the modification time did not change). "
                             "Check that the file is not open read-only and that you can write to the folder.")
        self.loaded_mtime = after
        for name in changed:
            sheet = self.sheets[name]
            self.snapshot[name] = _fingerprint(sheet)
            if self.save_method != "sql":   # sql refreshes positions from the file itself
                sheet.data_end = sheet.header_row + len(sheet.rows)
                sheet.row_numbers = list(range(sheet.header_row + 1, sheet.data_end + 1))
        self.save_seconds = time.perf_counter() - started

    def _backup(self, folder: Path, keep: int) -> Path:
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
        return target

    def _write_xml(self, names: list[str], backup: Path | None) -> None:
        """Changed rows straight into the worksheet XML (.xlsx/.xlsm). Verified by reading back."""
        from . import xmlwriter
        if self.path.suffix.lower() not in (".xlsx", ".xlsm"):
            raise StoreError("The XML writer works with .xlsx/.xlsm files only.")
        if self.excel_has_it_open():
            raise StoreError("The workbook is open in Excel, so the change is written through Excel.")
        plans = []
        for name in names:
            sheet = self.sheets[name]
            old = self.snapshot.get(name, [])
            if len(sheet.row_numbers) != len(old):
                raise StoreError(f"Row positions of sheet '{name}' are unknown.")
            definition = sheet.definition
            letters = {h: column_letter(i + 1) for i, h in enumerate(sheet.headers)}
            formulas = {}
            for i, header in enumerate(sheet.headers):
                if header in definition.formulas:
                    template = definition.formulas[header]
                    for other, letter in letters.items():
                        template = template.replace("{col:" + other + "}", letter)
                    formulas[i] = template.lstrip("=")
            plans.append(xmlwriter.SheetPlan(
                sheet_name=sheet.file_name, header_row=sheet.header_row, width=len(sheet.headers),
                writable=[i for i, h in enumerate(sheet.headers)
                          if h not in definition.read_only and not h.startswith("_col")],
                formulas=formulas, old_rows=dict(zip(sheet.row_numbers, old)),
                new_rows=_fingerprint(sheet), old_end=max(sheet.data_end, sheet.header_row)))
        written = xmlwriter.write(str(self.path), plans)
        try:
            self._verify_rows(names, written)
        except Exception:
            if backup is not None:
                shutil.copy2(backup, self.path)     # undo, then let the next writer try
            raise

    def _verify_rows(self, names: list[str], written: dict[str, list[int]]) -> None:
        """Read the file back and compare the rows that were written (data columns)."""
        matrices = self._read_calamine(names)
        if matrices is None:
            self._verify(names)
            return
        for name in names:
            sheet = self.sheets[name]
            matrix = matrices[name]
            skip = set(sheet.definition.formulas) | set(sheet.definition.read_only)
            columns = [(i, h) for i, h in enumerate(sheet.headers) if h not in skip and not h.startswith("_col")]
            first = sheet.header_row + 1
            if len(matrix) < sheet.header_row or [_header_key(v) for v in matrix[sheet.header_row - 1][:3]] != \
                    [_header_key(h) for h in sheet.headers[:3]]:
                raise StoreError(f"Sheet '{name}': header row not found after saving.")
            for number in written.get(sheet.file_name, []):
                index = number - first
                expected = sheet.rows[index] if 0 <= index < len(sheet.rows) else {}
                raw = matrix[number - 1] if number - 1 < len(matrix) else []
                for i, header in columns:
                    kind = sheet.type_of(header)
                    value = coerce(kind, raw[i] if i < len(raw) else None)
                    if _comparable(value) != _comparable(coerce(kind, expected.get(header))):
                        raise StoreError(f"Sheet '{name}', row {number}, column '{header}': "
                                         f"expected {expected.get(header)!r}, found {value!r} after saving.")

    def _write_sql(self, names: list[str], backup: Path | None) -> None:
        """Changed cells only, through ACE OLEDB. Verified by reading the sheets back."""
        from . import sqlwriter
        plans = {}
        for name in names:
            sheet = self.sheets[name]
            old = self.snapshot.get(name, [])
            if len(sheet.row_numbers) != len(old):
                raise StoreError(f"Row positions of sheet '{name}' are unknown.")
            definition = sheet.definition
            change = sqlwriter.SheetChange(
                sheet_name=sheet.file_name, width=len(sheet.headers),
                writable=[i for i, h in enumerate(sheet.headers)
                          if h not in definition.read_only and not h.startswith("_col")],
                formulas={i for i, h in enumerate(sheet.headers) if h in definition.formulas},
                old_rows=old, new_rows=_fingerprint(sheet), row_numbers=sheet.row_numbers,
                next_row=max(sheet.data_end, sheet.header_row) + 1)
            plans[name] = sqlwriter.statements(change)
        safety = backup
        if safety is None:
            safety = self.path.with_name(f"~tmp_{self.path.name}")
            shutil.copy2(self.path, safety)
        try:
            sqlwriter.execute(str(self.path), [item for name in names for item in plans[name]])
            self._verify(names)
        except sqlwriter.SqlWriterUnavailable:
            raise
        except Exception:
            shutil.copy2(safety, self.path)     # undo a partial write, then let the next writer try
            raise
        finally:
            if backup is None and safety.exists():
                safety.unlink()

    def _verify(self, names: list[str]) -> None:
        """Read the written sheets back; compare everything except formula columns."""
        matrices = self._read_calamine(names)
        if matrices is None:
            matrices = self._read_xlsb() if self.path.suffix.lower() == ".xlsb" else self._read_openpyxl()
        for name in names:
            sheet = self.sheets[name]
            written = _rows_from_matrix(sheet.definition, matrices[name])
            columns = _data_columns(sheet)
            mine, theirs = _content(sheet.rows, columns), _content(written.rows, columns)
            if mine != theirs:
                bad = next((i for i, (a, b) in enumerate(zip(mine, theirs)) if a != b), min(len(mine), len(theirs)))
                raise StoreError(f"Sheet '{name}' does not contain the expected data after saving "
                                 f"(first difference in data row {bad + 1}).")
            sheet.row_numbers = written.row_numbers
            sheet.data_end = written.data_end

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

    def _write_openpyxl(self, names: list[str]) -> None:
        import openpyxl
        from copy import copy
        keep_vba = self.path.suffix.lower() == ".xlsm"
        workbook = openpyxl.load_workbook(self.path, keep_vba=keep_vba)
        for name in names:
            sheet = self.sheets[name]
            ws = workbook[_match_sheet(name, workbook.sheetnames, self.path.name)]
            old_max = max(sheet.data_end, sheet.header_row + len(sheet.rows))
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

    def _write_xlwings(self, names: list[str]) -> None:  # pragma: no cover - needs Excel on Windows
        try:
            import xlwings as xw
        except ImportError as exc:
            raise StoreError(
                "Saving an .xlsb database needs Microsoft Excel and the 'xlwings' package "
                "(pip install xlwings). Alternatively save the database as .xlsx.") from exc
        book, own_app = self._xlwings_book(xw)
        app = book.app
        old_calc, old_screen = None, None
        try:
            try:
                read_only = bool(book.api.ReadOnly)
            except Exception:
                read_only = False
            if read_only:
                raise StoreError("The database is open read-only in Excel (probably opened by another user). "
                                 "Close it there and repeat the change.")
            try:
                old_calc, old_screen = app.calculation, app.screen_updating
                app.calculation = "manual"
                app.screen_updating = False
            except Exception:
                pass
            sheet_names = [sh.name for sh in book.sheets]
            for name in names:
                sheet = self.sheets[name]
                ws = book.sheets[_match_sheet(name, sheet_names, self.path.name)]
                first = sheet.header_row + 1
                width = len(sheet.headers)
                planned: dict[int, list] = {}
                for excel_row, excel_col, value in self._cell_plan(sheet):
                    planned.setdefault(excel_row, [None] * width)[excel_col - 1] = value
                old = self.snapshot.get(name, [])
                if sheet.data_end > first + len(old) - 1:
                    # blank rows inside the data at load: positions shifted, rewrite the whole area
                    runs = [(0, max(len(sheet.rows), sheet.data_end - first + 1) - 1)]
                else:
                    runs = changed_row_runs(old, _fingerprint(sheet))
                writable = [i for i, h in enumerate(sheet.headers)
                            if h not in sheet.definition.read_only and not h.startswith("_col")]
                col_runs, start = [], None
                for i in range(width + 1):
                    inside = i in writable
                    if inside and start is None:
                        start = i
                    elif not inside and start is not None:
                        col_runs.append((start, i - 1))
                        start = None
                for r0, r1 in runs:
                    rows = [planned.get(first + r, [None] * width) for r in range(r0, r1 + 1)]
                    for a, b in col_runs:
                        ws.range((first + r0, a + 1), (first + r1, b + 1)).value = [row[a:b + 1] for row in rows]
            book.save()
        finally:
            try:
                if old_calc is not None:
                    app.calculation = old_calc
                if old_screen is not None:
                    app.screen_updating = old_screen
            except Exception:
                pass
            if own_app is not None:
                book.close()          # the hidden Excel keeps running for the next save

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
        from .certificate import _excel_app   # one hidden Excel shared with PDF export
        app = _excel_app()
        return app.books.open(str(self.path), update_links=False), app
