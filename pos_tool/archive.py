"""Find the document (PDF, scan, xlsx) of a PoS in the certificate archive folder.

Folder layout as used by the user: ``<archive>/<year>/<month>/`` for older certificates and
``<archive>/<month>/`` for current ones. Month folders may be named e.g. ``11``, ``2026-11``,
``11_2026``, ``November`` or ``listopad``. A file belongs to a PoS when its name contains the
PoS number (case, spaces, dashes and underscores ignored).
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from .schema import P
from .util import to_datetime, to_text

DOCUMENT_SUFFIXES = {".pdf", ".xlsx", ".xlsm", ".xls", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".msg", ".eml",
                     ".docx", ".doc"}
MONTH_NAMES = [
    ("january", "jan", "leden", "ledna"), ("february", "feb", "unor", "února", "únor"), ("march", "mar", "brezen",
    "březen", "března"), ("april", "apr", "duben", "dubna"), ("may", "kveten", "květen", "května"),
    ("june", "jun", "cerven", "červen", "června"), ("july", "jul", "cervenec", "červenec", "července"),
    ("august", "aug", "srpen", "srpna"), ("september", "sep", "zari", "září"), ("october", "oct", "rijen",
    "říjen", "října"), ("november", "nov", "listopad", "listopadu"), ("december", "dec", "prosinec", "prosince"),
]


def _loose(text: str) -> str:
    return re.sub(r"[\s_\-./]+", "", text).casefold()


def _is_month_folder(name: str, month: int, year: int | None = None) -> bool:
    text = name.casefold()
    numbers = [int(n) for n in re.findall(r"\d+", text)]
    if year is not None and any(n > 31 for n in numbers) and year not in numbers:
        return False                      # folder of another year, e.g. 2025-11
    if month in [n for n in numbers if n <= 12]:
        return True
    words = re.findall(r"[^\W\d_]+", text)
    return any(word in MONTH_NAMES[month - 1] for word in words)


def _months(lines: list[dict]) -> list[datetime]:
    out = []
    for row in lines:
        for column in (P.ISSUANCE, P.DELIVERY_MONTH):
            value = to_datetime(row.get(column))
            if value is not None:
                month = datetime(value.year, value.month, 1)
                if month not in out:
                    out.append(month)
    return out


def candidate_folders(root: Path, months: list[datetime]) -> list[Path]:
    """Month folders for the given months: <root>/<year>/<month> and <root>/<month>."""
    folders: list[Path] = []
    try:
        children = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return folders
    for month in months:
        for child in children:
            if str(month.year) in child.name and not _is_month_folder(child.name, month.month, month.year):
                # year folder (2026) -> month folders inside
                try:
                    folders += [p for p in child.iterdir() if p.is_dir() and _is_month_folder(p.name, month.month)]
                except OSError:
                    pass
                folders.append(child)
            elif _is_month_folder(child.name, month.month, month.year):
                folders.append(child)
    seen, unique = set(), []
    for folder in folders:
        if folder not in seen:
            seen.add(folder)
            unique.append(folder)
    return unique


def _files_for(folder: Path, number: str, recursive: bool) -> list[Path]:
    wanted = _loose(number)
    pattern = folder.rglob("*") if recursive else folder.iterdir()
    found = []
    try:
        for path in pattern:
            if path.is_file() and path.suffix.lower() in DOCUMENT_SUFFIXES and wanted in _loose(path.stem):
                found.append(path)
    except OSError:
        pass
    return found


def find_documents(root: str | Path, lines: list[dict], search_all: bool = True) -> list[Path]:
    """Documents of the PoS (lines of one PoS number), month folders first, PDF first."""
    number = to_text(lines[0].get(P.NUMBER)) if lines else None
    if not number or not root:
        return []
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"Certificate folder not found: {root}")
    found: list[Path] = []
    for folder in candidate_folders(root, _months(lines)):
        found += _files_for(folder, number, recursive=False)
    if not found:
        found = _files_for(root, number, recursive=False)
    if not found and search_all:
        found = _files_for(root, number, recursive=True)
    order = {".pdf": 0}
    return sorted(dict.fromkeys(found), key=lambda p: (order.get(p.suffix.lower(), 1), p.name.casefold()))
