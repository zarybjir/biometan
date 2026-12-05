"""Reading and writing the Biomethane Register workbook (.xlsx/.xlsm/.xlsb).

Every sheet is loaded into memory as a list of dict rows keyed by the header text. The sheet
also keeps the raw cell values of the file (``Sheet.disk``). Saving writes only the cells whose
content differs from the file (``Sheet.changes``): a cell the user did not change keeps its
original value, even when its row moves (rows are kept dense below the header).

Writers (``Database.writers``): xml (.xlsx/.xlsm, ``xmlwriter.py``), excel (xlwings), sql (ACE),
openpyxl. Every save: safety copy -> write -> read back the written cells -> on failure restore
the file and try the next writer.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import time
from datetime import date, datetime, time as day_time, timedelta
from pathlib import Path

from . import schema
from .ooxml import column_letter, serial
from .schema import SheetDef
from .util import clean_path, is_blank, month_start, to_datetime, to_float, to_int, to_text, yes_no
from .writers import CellOp, SheetOps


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


def _match_sheet(name: str, available: list[str], file_name: str) -> str:
    if name in available:
        return name
    for candidate in available:
        if candidate.strip().casefold() == name.casefold():
            return candidate
    raise StoreError(f"Sheet '{name}' not found in {file_name}. "
                     f"Sheets in the file: {', '.join(available)}")


def _cell(values, index: int):
    return values[index] if values is not None and index < len(values) else None


class Sheet:
    def __init__(self, definition: SheetDef, headers: list[str], rows: list[dict]):
        self.definition = definition
        self.headers = headers
        self.rows = rows
        self.header_row = 1                 # Excel row of the header
        self.header_keys = [_header_key(h) for h in headers]   # header cells as in the file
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
                value = _cell(raw, i)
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
                                 if c in self.formula_columns or not is_blank(_cell(old, c))]
                continue
            origin = self._origin.get(id(row))
            if origin is not None and origin[0] is row and origin[1] == number and origin[2] == self.values(row):
                continue                                    # unchanged and in place
            new = self.output(row)
            plan.planned[number] = new
            for c in self.writable:
                same = old is not None and cell_key(_cell(old, c)) == cell_key(new[c])
                if c in self.formula_columns:
                    if not same:
                        plan.ops.append(CellOp(number, c, new[c], self.formula(c, number), fresh=old is None))
                elif not same:
                    plan.ops.append(CellOp(number, c, new[c]))
        return plan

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


_COLUMN_NAMES = {schema.CONTRACTS: schema.C, schema.TRANCHES: schema.T, schema.POS: schema.P}


def _known_columns(definition: SheetDef) -> dict[str, str]:
    """Header key -> column name used by the tool (headers differing in case/spacing are mapped)."""
    names = [v for k, v in vars(_COLUMN_NAMES.get(definition.name, object)).items()
             if not k.startswith("_") and isinstance(v, str)]
    names += list(definition.required) + list(definition.types) + list(definition.formulas) \
        + list(definition.read_only) + list(definition.key_columns)
    return {_header_key(name): name for name in names}


def _rows_from_matrix(definition: SheetDef, matrix: list[list], warnings: list[str] | None = None) -> Sheet:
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
        header = _clean_header(_cell(header_row, i), i + 1)
        if not header.startswith("_col"):
            header = known.get(_header_key(header), header)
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
    sheet.header_keys = [_header_key(v) for v in list(header_row[:width]) + [None] * (width - len(header_row))]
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


def _stamp(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_mtime_ns, info.st_size


class Database:
    _sql_failed = False     # SQL (ACE) saving failed once: 'auto' does not try it again

    def __init__(self, path: str | os.PathLike):
        self.path = Path(clean_path(path))
        self.sheets: dict[str, Sheet] = {}
        self.loaded_stamp: tuple[int, int] | None = None
        self.snapshot: dict[str, list[tuple]] = {}   # row values per sheet at load/save
        self.warnings: list[str] = []                # found while loading (shown in the status bar)
        self.load_seconds = 0.0
        self.save_seconds = 0.0
        self.save_method = ""        # writer used by the last save
        self.save_note = ""          # e.g. why a fallback writer was used
        self._actual: dict[str, str] = {}   # schema sheet name -> name in the workbook

    # ------------------------------------------------------------------ load
    def load(self) -> "Database":
        if str(self.path).lower().startswith(("http:", "https:")):
            raise StoreError("The database path is a web link. Use the path of the file on disk "
                             "(e.g. a synchronised OneDrive/SharePoint folder or a network drive).")
        if not self.path.exists():
            raise StoreError(f"Database file not found: {self.path}")
        if self.path.name.startswith("~$"):
            raise StoreError(f"'{self.path.name}' is an Excel lock file, select the database itself.")
        if self.path.suffix.lower() not in (".xlsb", ".xlsx", ".xlsm"):
            raise StoreError(f"Unsupported database format: {self.path.suffix.lower()}")
        started = time.perf_counter()
        matrices = self.read(list(schema.SHEETS))
        self.warnings = []
        self.sheets = {name: _rows_from_matrix(d, matrices[name], self.warnings)
                       for name, d in schema.SHEETS.items()}
        for name, sheet in self.sheets.items():
            sheet.file_name = self._actual.get(name, name)
        self.loaded_stamp = _stamp(self.path)
        self.snapshot = {name: sheet.fingerprint() for name, sheet in self.sheets.items()}
        self.load_seconds = time.perf_counter() - started
        return self

    def read(self, names: list[str]) -> dict[str, list[list]]:
        """Cell values of the sheets; reader errors become StoreError."""
        try:
            found = read_sheets(self.path, names)
        except StoreError:
            raise
        except Exception as exc:
            raise StoreError(f"The database file cannot be read ({self.path.name}): {exc}") from exc
        self._actual.update({name: actual for name, (actual, _) in found.items()})
        return {name: matrix for name, (_, matrix) in found.items()}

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
        return self.loaded_stamp is not None and self.path.exists() and _stamp(self.path) != self.loaded_stamp

    def excel_has_it_open(self) -> bool:
        """Excel keeps a lock file ~$name next to an open workbook."""
        return self.path.with_name("~$" + self.path.name[2:]).exists() or \
            self.path.with_name("~$" + self.path.name).exists()

    def writers(self, method: str = "auto") -> list[str]:
        """Writers to try, in order.

        xml      - .xlsx/.xlsm: changed cells straight into the sheet XML (fast, no Excel)
        excel    - xlwings: changed cells through Excel; used when the file is open in Excel
        sql      - ACE OLEDB: changed cells, Excel is not started (Windows + Office/ACE)
        openpyxl - rewrites the whole file; .xlsx/.xlsm only, works everywhere"""
        method = (os.environ.get("POS_TOOL_WRITER") or method or "auto").lower()
        if method != "auto":
            return [method]
        xlsb = self.path.suffix.lower() == ".xlsb"
        order = [] if xlsb else ["xml"]
        if sys.platform.startswith("win"):
            # with the hidden Excel already running a save takes under a second; the ACE driver (sql)
            # did not accept cell addressing on real files
            order += ["excel"] if Database._sql_failed else ["excel", "sql"]
        return order if xlsb else order + ["openpyxl"]

    def changed_by_others(self) -> list[str]:
        """Sheets whose content on disk differs from what was loaded / last saved.

        The file time alone is not enough: OneDrive sync, Excel AutoSave or the save itself touch
        the file without changing the data. A moved header, inserted column or row counts as a
        change; formula and read-only columns are ignored."""
        matrices = self.read(list(self.sheets))
        others = []
        for name, sheet in self.sheets.items():
            fresh = _rows_from_matrix(sheet.definition, matrices[name])
            columns = sheet.data_columns()
            same = fresh.header_row == sheet.header_row and fresh.header_keys == sheet.header_keys and all(
                cell_key(_cell(fresh.disk.get(n), c)) == cell_key(_cell(sheet.disk.get(n), c))
                for n in set(fresh.disk) | set(sheet.disk) for c in columns)
            if not same:
                others.append(name)
        if not others:
            self.loaded_stamp = _stamp(self.path)
        return others

    def changed_sheets(self) -> list[str]:
        return [name for name, sheet in self.sheets.items() if self.snapshot.get(name) != sheet.fingerprint()]

    def save(self, backup_dir: str | None = None, keep_backups: int = 20, method: str = "auto") -> None:
        if self.changed_on_disk():
            others = self.changed_by_others()
            if others:
                raise ConflictError(
                    f"The database file was changed by someone else after it was loaded "
                    f"(sheet {', '.join(others)}). Reload the data and repeat the change.")
        started = time.perf_counter()
        for sheet in self.sheets.values():
            recompute_values(sheet)
        plans = {name: self.sheets[name].changes() for name in self.changed_sheets()}
        self.save_seconds, self.save_note = 0.0, ""
        if any(plan.ops for plan in plans.values()):
            self._write(plans, backup_dir, keep_backups, method)
        for name, plan in plans.items():
            self.sheets[name].saved(plan)
            self.snapshot[name] = self.sheets[name].fingerprint()
        self.loaded_stamp = _stamp(self.path)
        self.save_seconds = time.perf_counter() - started

    def _write(self, plans: dict[str, SheetOps], backup_dir, keep: int, method: str) -> None:
        """Safety copy -> write -> read back -> on failure restore and try the next writer."""
        writers = self.writers(method)
        if not writers:
            raise StoreError("Saving an .xlsb database needs Windows with Microsoft Excel or the "
                             "Microsoft Access Database Engine. Alternatively save the database as .xlsx.")
        backup = self._backup(Path(backup_dir), keep) if backup_dir else None
        safety = backup or self.path.with_name(f"~safety_{self.path.name}")
        if backup is None:
            shutil.copy2(self.path, safety)
        notes = []
        try:
            for index, writer in enumerate(writers):
                before = _stamp(self.path)
                try:
                    self._run_writer(writer, list(plans.values()))
                    if writer == "excel" and _stamp(self.path) == before:
                        raise StoreError("The database file was not written (Excel saved another copy?). "
                                         "Check that the file is not open read-only.")
                    self._verify(plans)
                    self.save_method = writer
                    break
                except Exception as exc:
                    if writer == "sql" and method == "auto":
                        Database._sql_failed = True
                    if _stamp(self.path) != before:
                        try:
                            shutil.copy2(safety, self.path)      # undo a partial write
                        except OSError as copy_exc:
                            raise StoreError(f"{exc}\nThe file could not be restored from {safety}: "
                                             f"{copy_exc}") from exc
                    if index == len(writers) - 1:
                        raise
                    notes.append(f"{writer}: {exc}")
        finally:
            if backup is None and safety.exists():
                safety.unlink()
        self.save_note = "; ".join(notes)

    def _run_writer(self, writer: str, plans: list[SheetOps]) -> None:
        if writer == "xml":
            from . import xmlwriter
            if self.path.suffix.lower() not in (".xlsx", ".xlsm"):
                raise StoreError("The XML writer works with .xlsx/.xlsm files only.")
            if self.excel_has_it_open():
                raise StoreError("The workbook is open in Excel, so the change is written through Excel.")
            xmlwriter.write(str(self.path), plans)
        elif writer == "sql":
            from . import sqlwriter
            sqlwriter.execute(str(self.path), [s for plan in plans for s in sqlwriter.statements(plan)])
        elif writer == "excel":
            from . import excel_thread
            from .writers import write_xlwings
            excel_thread.call(write_xlwings, self.path, plans)
        elif writer == "openpyxl":
            from .writers import write_openpyxl
            write_openpyxl(self.path, plans)
        else:
            raise StoreError(f"Unknown save method: {writer}")

    def _verify(self, plans: dict[str, SheetOps]) -> None:
        """Read the file back: header in place, every written cell holds the value written."""
        matrices = self.read(list(plans))
        for name, plan in plans.items():
            sheet, matrix = self.sheets[name], matrices[name]
            header = matrix[sheet.header_row - 1] if len(matrix) >= sheet.header_row else []
            if any(key and _header_key(_cell(header, i)) != key for i, key in enumerate(sheet.header_keys)):
                raise StoreError(f"Sheet '{name}': the header row changed after saving.")
            for op in plan.ops:
                if op.formula is not None:
                    continue
                found = _cell(matrix[op.row - 1] if op.row <= len(matrix) else None, op.col)
                if cell_key(found) != cell_key(op.value):
                    raise StoreError(f"Sheet '{name}', cell {column_letter(op.col + 1)}{op.row}: "
                                     f"expected {op.value!r}, found {found!r} after saving.")

    def _backup(self, folder: Path, keep: int) -> Path:
        """Copy as <name>_YYYYMMDD_HHMMSS[_n]<suffix>; only such copies of this database are pruned."""
        folder.mkdir(parents=True, exist_ok=True)
        stem, suffix = self.path.stem, self.path.suffix
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target, n = folder / f"{stem}_{stamp}{suffix}", 1
        while target.exists():
            n += 1
            target = folder / f"{stem}_{stamp}_{n}{suffix}"
        shutil.copy2(self.path, target)
        pattern = re.compile(re.escape(stem) + r"_(\d{8}_\d{6})(?:_(\d+))?" + re.escape(suffix) + "$",
                             re.IGNORECASE)
        found = [(m.group(1), int(m.group(2) or 1), p) for p in folder.iterdir()
                 if p != target and (m := pattern.match(p.name))]
        backups = [p for *_, p in sorted(found)]
        for old in backups[:max(len(backups) - keep + 1, 0)] if keep > 0 else []:
            try:
                old.unlink()
            except OSError:
                pass
        return target


def read_sheets(path: Path, names: list[str | None]) -> dict:
    """Cell values of workbook sheets: name (None = first sheet) -> (name in the file, rows).
    python-calamine (fast, all formats), else pyxlsb (.xlsb) or openpyxl."""
    path = Path(path)
    result = _read_calamine(path, names)
    if result is None:
        result = _read_xlsb(path, names) if path.suffix.lower() == ".xlsb" else _read_openpyxl(path, names)
    return result


def _pick(name: str | None, available: list[str], file_name: str) -> str:
    if name is None:
        if not available:
            raise StoreError(f"{file_name} has no sheets.")
        return available[0]
    return _match_sheet(name, available, file_name)


def _read_calamine(path: Path, names) -> dict | None:
    try:
        from python_calamine import CalamineWorkbook
    except ImportError:
        return None
    workbook = CalamineWorkbook.from_path(str(path))
    try:
        out = {}
        for name in names:
            actual = _pick(name, workbook.sheet_names, path.name)
            out[name] = (actual, workbook.get_sheet_by_name(actual).to_python(skip_empty_area=False))
        return out
    finally:
        getattr(workbook, "close", lambda: None)()


def _read_openpyxl(path: Path, names) -> dict:
    import openpyxl
    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        out = {}
        for name in names:
            actual = _pick(name, workbook.sheetnames, path.name)
            out[name] = (actual, [list(r) for r in workbook[actual].iter_rows(values_only=True)])
        return out
    finally:
        workbook.close()


def _read_xlsb(path: Path, names) -> dict:
    try:
        from pyxlsb import open_workbook
    except ImportError as exc:  # pragma: no cover
        raise StoreError("Reading .xlsb needs the 'pyxlsb' package.") from exc
    out = {}
    with open_workbook(str(path)) as workbook:
        for name in names:
            actual = _pick(name, workbook.sheets, path.name)
            matrix = []
            with workbook.get_sheet(actual) as sheet:
                for row in sheet.rows():
                    values = [None] * (max((c.c for c in row), default=-1) + 1)
                    for cell in row:
                        values[cell.c] = cell.v
                    matrix.append(values)
            out[name] = (actual, matrix)
    return out
