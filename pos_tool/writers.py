"""What to write into the workbook (cell operations) and the openpyxl / Excel writers.

``Sheet.changes`` (sheet.py) compares the file content with the rows in memory and returns the
cells to write; every writer (xml, sql, excel, openpyxl) just carries them out.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from .workbook import StoreError


@dataclass(frozen=True)
class CellOp:
    row: int                    # Excel row
    col: int                    # 0-based column
    value: object               # new value; None empties the cell (for a formula: its cached value)
    formula: str | None = None  # formula without '=' (the cell keeps or gets it)
    fresh: bool = False         # the row held no data before (a formula cell is new)


@dataclass
class SheetOps:
    sheet_name: str             # name of the sheet in the workbook
    header_row: int             # Excel row of the header
    width: int                  # number of columns
    old_end: int                # last Excel row with data before the save
    new_end: int                # last Excel row with data after the save
    ops: list[CellOp] = field(default_factory=list)
    planned: dict[int, tuple | None] = field(default_factory=dict)  # Excel row -> full row (None: emptied)
    formulas: set[int] = field(default_factory=set)                  # 0-based formula columns
    writable: set[int] = field(default_factory=set)                  # 0-based columns that may be written


def _match(name: str, names: list[str]) -> str:
    return next((n for n in names if n == name), None) or \
        next(n for n in names if n.strip().casefold() == name.strip().casefold())


def write_openpyxl(path, plans: list[SheetOps]) -> None:
    """Rewrites the whole file (slow, but works everywhere for .xlsx/.xlsm)."""
    import openpyxl
    from copy import copy
    keep_vba = str(path).lower().endswith(".xlsm")
    workbook = openpyxl.load_workbook(path, keep_vba=keep_vba)
    for plan in plans:
        ws = workbook[_match(plan.sheet_name, workbook.sheetnames)]
        first = plan.header_row + 1
        for op in plan.ops:
            cell = ws.cell(row=op.row, column=op.col + 1)
            cell.value = "=" + op.formula if op.formula else op.value
            if op.row > first and not cell.has_style:
                above = ws.cell(row=op.row - 1, column=op.col + 1)
                if above.has_style:
                    cell._style = copy(above._style)
    tmp = os.path.join(os.path.dirname(os.fspath(path)), f"~tmp_{os.path.basename(os.fspath(path))}")
    try:
        workbook.save(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def blocks(plan: SheetOps, max_gap: int = 4) -> list[tuple[int, int, int, list[list]]]:
    """Cell operations grouped into rectangles (first row, last row, first column, values) for Excel:
    one call per rectangle instead of per cell. Small gaps between changed cells of a row are filled
    with the planned value (equal to the file content), never across formula or read-only columns."""
    by_row: dict[int, dict[int, object]] = {}
    for op in plan.ops:
        by_row.setdefault(op.row, {})[op.col] = "=" + op.formula if op.formula else op.value
    fillable = plan.writable - plan.formulas
    runs_by_row: dict[int, list[tuple[int, list]]] = {}
    for number, cells in by_row.items():
        planned = plan.planned.get(number)
        runs: list[tuple[int, list]] = []
        for col in sorted(cells):
            if runs:
                start, values = runs[-1]
                end = start + len(values) - 1
                gap = range(end + 1, col)
                if len(gap) <= max_gap and all(c in fillable for c in gap):
                    values += [planned[c] if planned else None for c in gap] + [cells[col]]
                    continue
            runs.append((col, [cells[col]]))
        runs_by_row[number] = runs
    out: list[tuple[int, int, int, list[list]]] = []
    open_blocks: dict[tuple[int, int], tuple[int, list[list]]] = {}    # (col, width) -> (first row, rows)
    for number in sorted(runs_by_row):
        current = {}
        for col, values in runs_by_row[number]:
            key = (col, len(values))
            start, rows = open_blocks.get(key, (None, None))
            if start is not None and start + len(rows) == number:
                rows.append(values)
                current[key] = (start, rows)
            else:
                current[key] = (number, [values])
        for key, (start, rows) in open_blocks.items():
            if current.get(key, (None,))[0] != start:
                out.append((start, start + len(rows) - 1, key[0], rows))
        open_blocks = current
    out += [(start, start + len(rows) - 1, key[0], rows) for key, (start, rows) in open_blocks.items()]
    return sorted(out)


def write_xlwings(path, plans: list[SheetOps]) -> None:  # pragma: no cover - needs Excel on Windows
    try:
        import xlwings as xw
    except ImportError as exc:
        raise StoreError("Saving an .xlsb database needs Microsoft Excel and the 'xlwings' package "
                         "(pip install xlwings). Alternatively save the database as .xlsx.") from exc
    book, own = _xlwings_book(xw, path)
    app = book.app
    old_calc = old_screen = None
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
        names = [sh.name for sh in book.sheets]
        for plan in plans:
            ws = book.sheets[_match(plan.sheet_name, names)]
            for r0, r1, c0, values in blocks(plan):
                ws.range((r0, c0 + 1), (r1, c0 + len(values[0]))).value = values
        book.save()
    finally:
        try:
            if old_calc is not None:
                app.calculation = old_calc
            if old_screen is not None:
                app.screen_updating = old_screen
        except Exception:
            pass
        if own:
            book.close()          # the hidden Excel keeps running for the next save


def _xlwings_book(xw, path):  # pragma: no cover - needs Excel on Windows
    """The workbook if it is already open in Excel, otherwise opened in the hidden instance."""
    from pathlib import Path
    from .excel_thread import excel_app
    path = Path(path)
    target = os.path.normcase(os.path.abspath(path))
    same_name = None
    for app in xw.apps:
        for book in app.books:
            try:
                full = book.fullname
            except Exception:
                continue
            if "://" in full:  # OneDrive/SharePoint path reported as URL
                if book.name.casefold() == path.name.casefold():
                    same_name = book
                continue
            if os.path.normcase(os.path.abspath(full)) == target:
                return book, False
    if same_name is not None:
        return same_name, False
    return excel_app().books.open(str(path), update_links=False), True
