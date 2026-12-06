"""The Biomethane Register workbook (.xlsx/.xlsm/.xlsb): loading and saving.

Reading the cells: ``workbook.py``; one sheet in memory and what a save writes: ``sheet.py``.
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
from datetime import datetime
from pathlib import Path

from . import changelog, schema
from .ooxml import column_letter
from .sheet import Sheet, cell_at, cell_key, header_key, recompute_values, rows_from_matrix
from .util import clean_path
from .workbook import StoreError, read_sheets
from .writers import SheetOps


class ConflictError(StoreError):
    """The workbook was changed on disk after it was loaded."""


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
        self.change_log: Path | None = None  # CSV of saved changes (changelog.py); None = no log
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
        self.sheets = {name: rows_from_matrix(d, matrices[name], self.warnings)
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
            fresh = rows_from_matrix(sheet.definition, matrices[name])
            columns = sheet.data_columns()
            same = fresh.header_row == sheet.header_row and fresh.header_keys == sheet.header_keys and all(
                cell_key(cell_at(fresh.disk.get(n), c)) == cell_key(cell_at(sheet.disk.get(n), c))
                for n in set(fresh.disk) | set(sheet.disk) for c in columns)
            if not same:
                others.append(name)
        if not others:
            self.loaded_stamp = _stamp(self.path)
        return others

    def changed_sheets(self) -> list[str]:
        return [name for name, sheet in self.sheets.items() if self.snapshot.get(name) != sheet.fingerprint()]

    def save(self, backup_dir: str | None = None, keep_backups: int = 20, method: str = "auto",
             action: str = "") -> None:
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
        log = changelog.collect({name: self.sheets[name] for name in plans}, action) \
            if self.change_log is not None else []
        self.save_seconds, self.save_note = 0.0, ""
        if any(plan.ops for plan in plans.values()):
            self._write(plans, backup_dir, keep_backups, method)
        if log:
            try:
                changelog.append(self.change_log, log)
            except OSError as exc:
                self.save_note = "; ".join(filter(None, [self.save_note, f"change log not written: {exc}"]))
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
            if any(key and header_key(cell_at(header, i)) != key for i, key in enumerate(sheet.header_keys)):
                raise StoreError(f"Sheet '{name}': the header row changed after saving.")
            for op in plan.ops:
                if op.formula is not None:
                    continue
                found = cell_at(matrix[op.row - 1] if op.row <= len(matrix) else None, op.col)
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
