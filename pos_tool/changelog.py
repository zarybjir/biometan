"""Change log: every saved change of the database as rows of a CSV file.

One row per changed cell (changed records), one row per added or deleted record (its values in one
cell). The file is next to the database (``<database>_changes.csv``) unless Settings ``change_log_path``
names another file; ``change_log`` false switches the log off. Written after a successful save only;
a log that cannot be written does not stop the save (``Database.save_note``).
"""
from __future__ import annotations

import csv
import getpass
from datetime import datetime
from pathlib import Path

from . import schema
from .schema import C, P, T
from .util import is_blank, to_int, to_text

HEADER = ["Time", "User", "Action", "Sheet", "Record", "Column", "Old value", "New value"]


def default_path(database: Path) -> Path:
    return database.with_name(f"{database.stem}_changes.csv")


def user_name() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return ""


def text(value) -> str:
    """Value as written to the log: dates dd.mm.yyyy (with time when not midnight), decimal comma."""
    if is_blank(value):
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d.%m.%Y %H:%M" if (value.hour, value.minute) != (0, 0) else "%d.%m.%Y")
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return (str(int(value)) if value.is_integer() else repr(value)).replace(".", ",")
    return str(value).strip()


def record_name(sheet_name: str, row: dict) -> str:
    """Readable identity of a record."""
    if sheet_name == schema.CONTRACTS:
        return to_text(row.get(C.NUMBER)) or ""
    if sheet_name == schema.TRANCHES:
        return f"{to_text(row.get(T.CONTRACT)) or ''}#{to_int(row.get(T.NUMBER)) or ''}"
    if sheet_name == schema.POS:
        batch = to_int(row.get(P.BATCH)) or 1
        number = to_text(row.get(P.NUMBER)) or ""
        label = number if batch == 1 else f"{number} batch {batch}"
        return f"{label} line {to_int(row.get(P.LINE)) or ''}".strip()
    return ""


def collect(sheets: dict, action: str = "", user: str | None = None,
            when: datetime | None = None) -> list[list[str]]:
    """Log rows of the unsaved changes of the sheets (``Database.sheets``)."""
    stamp = (when or datetime.now()).strftime("%d.%m.%Y %H:%M:%S")
    user = user_name() if user is None else user
    out = []
    for name, sheet in sheets.items():
        columns = [sheet.headers[i] for i in sheet.data_columns() if not sheet.headers[i].startswith("_col")]
        index = {h: i for i, h in enumerate(sheet.headers)}

        def summary(values: tuple) -> str:
            return "; ".join(f"{h.strip()}={text(values[index[h]])}" for h in columns
                             if not is_blank(values[index[h]]))

        def entry(record, column="", old="", new=""):
            out.append([stamp, user, action, name, record, column, old, new])

        added, changed, deleted = sheet.row_changes()
        for old, row in changed:
            new = sheet.values(row)
            for h in columns:
                before, after = text(old[index[h]]), text(new[index[h]])
                if before != after:
                    entry(record_name(name, row), h.strip(), before, after)
        for row in added:
            entry(record_name(name, row), "(added)", "", summary(sheet.values(row)))
        for old in deleted:
            entry(record_name(name, dict(zip(sheet.headers, old))), "(deleted)", summary(old), "")
    return out


def append(path: Path, rows: list[list[str]]) -> None:
    """Add the rows to the CSV (; separated, UTF-8 with BOM for Excel); the header for a new file."""
    if not rows:
        return
    new = not path.exists() or path.stat().st_size == 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as handle:
        writer = csv.writer(handle, delimiter=";")
        if new:
            writer.writerow(HEADER)
        writer.writerows(rows)


def read(path: Path) -> list[list[str]]:
    """Rows of the log without the header (newest last)."""
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.reader(handle, delimiter=";"))
    return rows[1:] if rows and rows[0] == HEADER else rows
