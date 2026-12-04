"""Write only changed cells to the workbook with SQL (ACE OLEDB, Windows).

The workbook is opened as a database through the Microsoft ACE OLEDB provider (part of Office
or the "Microsoft Access Database Engine" redistributable). Excel itself is not started.

Each sheet is addressed without a header row (HDR=NO), so columns are named F1, F2, ... and
every statement targets one exact row range, e.g. ``UPDATE [PoS$A15:BA15] SET F7='CZ20260301'``.

- changed existing row  -> UPDATE of the changed cells only
- removed row           -> UPDATE setting the row's writable cells to NULL
- new row               -> INSERT (appended below the data by the provider)
- deleted row           -> the following rows move up (UPDATE) and the last row is emptied,
                           so no gap is left inside the data

Limits of the provider: formulas cannot be written (a new row gets the computed value), rows
cannot be deleted by the provider (DELETE is not supported by the Excel driver), the empty row
at the end keeps only its formatting.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime


class SqlWriterUnavailable(Exception):
    """The ACE provider (or pywin32) is not available; another writer is used instead."""


def column_letter(index: int) -> str:
    letters = ""
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def literal(value) -> str:
    """SQL literal for the Excel ISAM driver."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return "NULL"
        return repr(value)
    if isinstance(value, datetime):
        return value.strftime("#%Y-%m-%d %H:%M:%S#")
    if isinstance(value, date):
        return value.strftime("#%Y-%m-%d#")
    text = str(value)
    if text == "":
        return "NULL"
    return "'" + text.replace("'", "''") + "'"


@dataclass
class SheetChange:
    """What to write in one sheet; positions are Excel row numbers."""
    sheet_name: str                 # name of the sheet in the file
    width: int                      # number of columns (A .. width)
    writable: list[int]             # 0-based writable column indices
    formulas: set[int]              # 0-based formula columns (value written only on INSERT)
    old_rows: list[tuple]           # row values at load / last save
    new_rows: list[tuple]           # row values now
    row_numbers: list[int]          # Excel row of each old row
    next_row: int = 0               # first free Excel row below the data (0: after the last old row)


def statements(change: SheetChange) -> list:
    """SQL statements that turn old_rows into new_rows in the file.

    An item is a statement or a tuple of alternatives tried in order (new rows: UPDATE of the
    free row below the data, else INSERT; drivers differ in what they accept)."""
    last = column_letter(change.width)
    table = change.sheet_name.replace("]", "")
    out: list[str] = []
    old, new = change.old_rows, change.new_rows
    for i in range(max(len(old), len(new))):
        if i < len(old):
            excel_row = change.row_numbers[i]
            before = old[i]
            after = new[i] if i < len(new) else (None,) * change.width
            removed = i >= len(new)     # a removed row is emptied, its formula cells too
            sets = [f"F{c + 1}={literal(after[c])}" for c in change.writable
                    if (removed or c not in change.formulas) and (removed or before[c] != after[c])]
            if sets:
                out.append(f"UPDATE [{table}${'A'}{excel_row}:{last}{excel_row}] SET {', '.join(sets)}")
        else:
            row = new[i]
            columns = [c for c in change.writable if row[c] is not None]
            if not columns:
                continue
            names = ", ".join(f"F{c + 1}" for c in columns)
            values = ", ".join(literal(row[c]) for c in columns)
            start = change.next_row or ((change.row_numbers[-1] + 1) if change.row_numbers else 2)
            excel_row = start + i - len(old)
            sets = ", ".join(f"F{c + 1}={literal(row[c])}" for c in columns)
            out.append((
                f"UPDATE [{table}$A{excel_row}:{last}{excel_row}] SET {sets}",
                f"INSERT INTO [{table}$A1:{last}1048576] ({names}) VALUES ({values})",
                f"INSERT INTO [{table}$] ({names}) VALUES ({values})",
            ))
    return out


PROVIDERS = ("Microsoft.ACE.OLEDB.16.0", "Microsoft.ACE.OLEDB.12.0")


def _extended_properties(path: str) -> str:
    suffix = path.lower().rsplit(".", 1)[-1]
    kind = {"xlsb": "Excel 12.0", "xlsm": "Excel 12.0 Macro"}.get(suffix, "Excel 12.0 Xml")
    return f'"{kind};HDR=NO;IMEX=0"'


def connect(path: str):  # pragma: no cover - needs Windows with the ACE provider
    try:
        import pythoncom
        import win32com.client
    except ImportError as exc:
        raise SqlWriterUnavailable("pywin32 is not installed") from exc
    pythoncom.CoInitialize()
    errors = []
    for provider in PROVIDERS:
        connection = win32com.client.Dispatch("ADODB.Connection")
        try:
            connection.Open(f"Provider={provider};Data Source={path};"
                            f"Extended Properties={_extended_properties(path)};")
            return connection
        except Exception as exc:
            errors.append(f"{provider}: {exc}")
    raise SqlWriterUnavailable("ACE OLEDB provider not available (" + "; ".join(errors) + ")")


def execute(path: str, sql: list) -> None:  # pragma: no cover - needs Windows with the ACE provider
    connection = connect(path)
    try:
        for item in sql:
            alternatives = item if isinstance(item, tuple) else (item,)
            errors = []
            for statement in alternatives:
                try:
                    connection.Execute(statement)
                    break
                except Exception as exc:
                    errors.append(f"{statement[:200]}\n  -> {_short(exc)}")
            else:
                raise RuntimeError("SQL statement failed:\n" + "\n".join(errors))
    finally:
        connection.Close()


def _short(exc: Exception) -> str:
    """The driver's message from a COM error, without the codes around it."""
    args = getattr(exc, "args", ())
    if len(args) >= 3 and isinstance(args[2], tuple) and len(args[2]) >= 3 and args[2][2]:
        return str(args[2][2])
    return str(exc)
