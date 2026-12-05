"""Self-test on the user's PC: saving methods, certificate and PDF on a copy of the database.

Nothing is written to the real database: it is copied to a temporary folder first.
The report is plain text meant to be sent to the developer.
"""
from __future__ import annotations

import platform
import shutil
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import __version__, certificate, schema
from .config import Settings
from .domain import transfer
from .store import Database
from .util import fmt_number, norm_key, to_text


def _versions() -> list[str]:
    out = []
    for name in ("PySide6", "openpyxl", "python_calamine", "pyxlsb", "xlwings", "win32com", "pandas"):
        try:
            module = __import__(name)
            out.append(f"{name} {getattr(module, '__version__', 'installed')}")
        except Exception as exc:
            out.append(f"{name}: missing ({exc.__class__.__name__})")
    return out


def _short(exc: BaseException) -> str:
    text = f"{exc.__class__.__name__}: {exc}"
    return text if len(text) < 1500 else text[:1500] + " ..."


def _modify(db: Database) -> str:
    """Typical changes of a transfer: edit a cell, append a row, remove a row."""
    pos = db.pos.rows
    if pos:
        row = pos[-1]
        row[schema.P.FOLLOWING] = ((to_text(row.get(schema.P.FOLLOWING)) or "") + ";DIAG").lstrip(";")
    tranches = db.tranches.rows
    if tranches:
        new = dict(tranches[-1])
        new[schema.T.NUMBER] = 9999
        tranches.append(new)
    if len(pos) > 2:
        pos.pop(len(pos) // 2)
    return "edited the last PoS line, appended tranche 9999, removed one PoS line in the middle"


def _check(path: Path, expected: Database) -> str:
    again = Database(path).load()
    problems = []
    for name in expected.sheets:
        if len(again.sheets[name].rows) != len(expected.sheets[name].rows):
            problems.append(f"{name}: {len(again.sheets[name].rows)} rows, expected {len(expected.sheets[name].rows)}")
    if expected.pos.rows and again.pos.rows:
        if norm_key(again.pos.rows[-1].get(schema.P.FOLLOWING)) != norm_key(expected.pos.rows[-1].get(schema.P.FOLLOWING)):
            problems.append("PoS: edited cell not found")
    return "data OK" if not problems else "DATA DIFFER: " + "; ".join(problems)


def run(settings: Settings, progress: Callable[[str], None] | None = None) -> str:
    lines: list[str] = []

    def log(text: str) -> None:
        lines.append(text)
        if progress:
            progress(text)

    log(f"PoS tool {__version__} diagnostics, {datetime.now():%Y-%m-%d %H:%M}")
    log(f"Python {sys.version.split()[0]} {platform.architecture()[0]}, {platform.platform()}")
    log("Packages: " + ", ".join(_versions()))
    source = Path(settings.get("database_path") or "")
    if not source.is_file():
        log(f"Database not found: {source}")
        return "\n".join(lines)
    log(f"Database: {source.suffix}, {fmt_number(source.stat().st_size / 1e6, 1)} MB, "
        f"{'OneDrive' if 'onedrive' in str(source).lower() else 'local/network'} folder")
    log(f"Excel lock file present (open in Excel): {Database(source).excel_has_it_open()}")

    started = time.perf_counter()
    original = Database(source).load()
    log(f"Read: {fmt_number(time.perf_counter() - started, 2)} s; contracts {len(original.contracts.rows)}, "
        f"tranches {len(original.tranches.rows)}, PoS lines {len(original.pos.rows)}")
    for name, sheet in original.sheets.items():
        log(f"  {name}: sheet '{sheet.file_name}', header row {sheet.header_row}, {len(sheet.headers)} columns, "
            f"last data row {sheet.data_end}")

    folder = Path(tempfile.mkdtemp(prefix="pos_tool_diag_"))
    try:
        started = time.perf_counter()
        shutil.copy2(source, folder / "copy_time_test")
        log(f"Copy of the database (like a backup): {fmt_number(time.perf_counter() - started, 2)} s")

        methods = ["sql", "excel"] if sys.platform.startswith("win") else []
        if source.suffix.lower() != ".xlsb":
            methods = ["xml"] + methods + ["openpyxl"]
        for method in methods:
            copy = folder / f"{method}{source.suffix}"
            shutil.copy2(source, copy)
            try:
                db = Database(copy).load()
                what = _modify(db)
                started = time.perf_counter()
                db.save(method=method)
                elapsed = time.perf_counter() - started
                log(f"Save '{method}': OK in {fmt_number(elapsed, 2)} s ({what}); {_check(copy, db)}")
            except Exception as exc:
                log(f"Save '{method}': FAILED - {_short(exc)}")
                if method == "sql":
                    try:
                        from . import sqlwriter
                        sheet = original.pos
                        row = sheet.row_numbers[0] if sheet.row_numbers else 2
                        log("  SQL driver probe (column names it reports):")
                        for line in sqlwriter.probe(str(copy), sheet.file_name, row):
                            log("    " + line)
                    except Exception as probe_exc:
                        log(f"  SQL probe failed - {_short(probe_exc)}")

        number = None
        for row in reversed(original.pos.rows):
            if to_text(row.get(schema.P.NUMBER)):
                number = transfer.pos_key(row)
                break
        if number:
            pos_lines = [r for r in original.pos.rows if transfer.pos_key(r) == number]
            out = folder / "certificates"
            out.mkdir()
            test_settings = Settings(dict(settings.data), path=folder / "settings.json")
            test_settings["pdf_export"] = "none"
            try:
                started = time.perf_counter()
                path, warnings = certificate.generate(pos_lines, test_settings, out)
                log(f"Certificate (xlsx): OK in {fmt_number(time.perf_counter() - started, 2)} s, "
                    f"{len(warnings)} note(s)")
                mode = settings.get("pdf_export", "none")
                if not mode or mode == "none":
                    log("PDF: switched off in Settings")
                else:
                    for attempt in ("first", "second"):
                        started = time.perf_counter()
                        try:
                            certificate.export_pdf(path, mode)
                            log(f"PDF ({mode}, {attempt}): OK in {fmt_number(time.perf_counter() - started, 2)} s")
                        except Exception as exc:
                            log(f"PDF ({mode}, {attempt}): FAILED - {_short(exc)}")
                            break
            except Exception as exc:
                log(f"Certificate: FAILED - {_short(exc)}")
    except Exception:
        log("Unexpected error:\n" + traceback.format_exc())
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    log("Done. The real database was not changed.")
    return "\n".join(lines)
