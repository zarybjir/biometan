"""Write only changed cells to the workbook with SQL (ACE OLEDB, Windows).

The workbook is opened as a database through the Microsoft ACE OLEDB provider (part of Office
or the "Microsoft Access Database Engine" redistributable). Excel itself is not started.

Each sheet is addressed without a header row (HDR=NO) and every statement targets one cell as a
one-cell range, e.g. ``UPDATE [PoS$G15:G15] SET F1='CZ20260301'``: with whole-row ranges the driver
drops empty columns at the end and then does not know e.g. F48.

Limits of the provider: formulas cannot be written (a new row gets the computed value, an existing
formula cell is left alone), rows cannot be deleted (the rows below move up cell by cell).
"""
from __future__ import annotations

import math
from datetime import date, datetime

from .ooxml import column_letter
from .writers import SheetOps


class SqlWriterUnavailable(Exception):
    """The ACE provider (or pywin32) is not available; another writer is used instead."""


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


def statements(plan: SheetOps) -> list[str]:
    """One UPDATE per written cell."""
    table = plan.sheet_name.replace("]", "")
    out = []
    for op in plan.ops:
        if op.formula is not None and not op.fresh:
            continue                    # keep the formula; Excel recalculates it
        ref = f"{column_letter(op.col + 1)}{op.row}"
        out.append(f"UPDATE [{table}${ref}:{ref}] SET F1={literal(op.value)}")
    return out


PROVIDERS = ("Microsoft.ACE.OLEDB.16.0", "Microsoft.ACE.OLEDB.12.0")


def _kind(path: str) -> str:
    suffix = path.lower().rsplit(".", 1)[-1]
    return {"xlsb": "Excel 12.0", "xlsm": "Excel 12.0 Macro"}.get(suffix, "Excel 12.0 Xml")


def _extended_properties(path: str) -> str:
    return f'"{_kind(path)};HDR=NO;IMEX=0"'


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


def execute(path: str, sql: list[str]) -> None:  # pragma: no cover - needs Windows with the ACE provider
    connection = connect(path)
    try:
        for statement in sql:
            try:
                connection.Execute(statement)
            except Exception as exc:
                raise RuntimeError(f"SQL statement failed:\n{statement[:200]}\n  -> {_short(exc)}") from exc
    finally:
        connection.Close()


def _short(exc: Exception) -> str:
    """The driver's message from a COM error, without the codes around it."""
    args = getattr(exc, "args", ())
    if len(args) >= 3 and isinstance(args[2], tuple) and len(args[2]) >= 3 and args[2][2]:
        return str(args[2][2])
    return str(exc)


def probe(path: str, table: str, row: int) -> list[str]:  # pragma: no cover - needs Windows + ACE
    """How the driver names the columns of a one-cell / one-row range (diagnostics)."""
    import win32com.client
    out = []
    kind = _kind(path)
    variants = {
        "double quotes": f'"{kind};HDR=NO;IMEX=0"',
        "single quotes": f"'{kind};HDR=NO;IMEX=0'",
        "no IMEX": f'"{kind};HDR=NO"',
        "HDR=YES": f'"{kind};HDR=YES"',
    }
    ranges = [f"A{row}:A{row}", f"A{row}:C{row}", f"A1:C{row}"]
    for provider in PROVIDERS:
        for label, props in variants.items():
            connection = win32com.client.Dispatch("ADODB.Connection")
            try:
                connection.Open(f"Provider={provider};Data Source={path};Extended Properties={props};")
            except Exception as exc:
                out.append(f"{provider} / {label}: cannot open - {_short(exc)}")
                continue
            try:
                for rng in ranges:
                    try:
                        rs = win32com.client.Dispatch("ADODB.Recordset")
                        rs.Open(f"SELECT * FROM [{table}${rng}]", connection)
                        names = [rs.Fields.Item(i).Name for i in range(rs.Fields.Count)]
                        count = 0
                        while not rs.EOF and count < 3:
                            count += 1
                            rs.MoveNext()
                        rs.Close()
                        out.append(f"{provider} / {label} / [{rng}]: fields {names[:5]}, rows {count}")
                    except Exception as exc:
                        out.append(f"{provider} / {label} / [{rng}]: {_short(exc)}")
            finally:
                connection.Close()
        if out and not all("cannot open" in line for line in out):
            break
    return out
