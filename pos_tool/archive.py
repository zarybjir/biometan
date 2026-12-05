"""Find documents (PDF, scan, xlsx) of PoS, invoices and contracts in archive folders.

Certificate archive: ``<archive>/<year>/<month>/`` for older certificates and ``<archive>/<month>/``
for current ones. Month folders may be named e.g. ``11``, ``2026-11``, ``11_2026``, ``November`` or
``listopad``. Invoices are stored with the PoS documents (same month folders).
Contract archive: ``<archive>/<year>/``.
A file belongs to a PoS / invoice / contract when its name contains the number (case, spaces,
dashes, dots and underscores ignored).
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from .schema import C, P, T
from .util import month_start, split_refs, to_datetime, to_text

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
            month = month_start(row.get(column))
            if month is not None:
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


def name_contains(name: str, number: str) -> bool:
    """``number`` in a file name; spaces, dashes, dots, slashes and underscores are ignored, but the
    number is not a part of a longer number: 'S-1' is not found in 'S-12 Gasco', 'FV 2026 015' is
    found in 'Invoice FV-2026-015' and 'LV-001' in 'LV-001 2026'."""
    wanted = _loose(number)
    if not wanted:
        return False
    pattern = r"[\s_\-./]*".join(re.escape(ch) for ch in wanted)
    if wanted[0].isdigit():
        pattern = r"(?<!\d)" + pattern
    if wanted[-1].isdigit():
        pattern += r"(?!\d)"
    return re.search(pattern, name.casefold()) is not None


def _files_for(folder: Path, number: str, recursive: bool) -> list[Path]:
    pattern = folder.rglob("*") if recursive else folder.iterdir()
    found = []
    try:
        for path in pattern:
            if path.is_file() and path.suffix.lower() in DOCUMENT_SUFFIXES and name_contains(path.stem, number):
                found.append(path)
    except OSError:
        pass
    return found


def _check_root(root: str | Path, what: str) -> Path:
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"{what} folder not found: {root}")
    return root


def find_files(root: Path, numbers: list[str], folders: list[Path]) -> list[Path]:
    """Files whose name contains one of the numbers; for each number in ``folders`` first, then
    directly in the root, then anywhere below it. PDF first."""
    found: list[Path] = []
    for number in [n for n in numbers if n]:
        for search in ([(f, False) for f in folders], [(root, False)], [(root, True)]):
            hits = [p for folder, recursive in search for p in _files_for(folder, number, recursive)]
            if hits:
                found += hits
                break
    order = {".pdf": 0}
    return sorted(dict.fromkeys(found), key=lambda p: (order.get(p.suffix.lower(), 1), p.name.casefold()))


def find_documents(root: str | Path, lines: list[dict]) -> list[Path]:
    """Documents of the PoS (lines of one PoS number), month folders first, PDF first."""
    number = to_text(lines[0].get(P.NUMBER)) if lines else None
    if not number or not root:
        return []
    root = _check_root(root, "Certificate")
    return find_files(root, [number], candidate_folders(root, _months(lines)))


def find_invoices(root: str | Path, tranche: dict, lines: list[dict]) -> list[Path]:
    """Invoice documents of a tranche (``Invoice number``, several separated by ;), stored with the
    PoS documents: month folders of the PoS lines and of the tranche first."""
    numbers = split_refs(tranche.get(T.INVOICE))
    if not numbers or not root:
        return []
    root = _check_root(root, "Certificate")
    months = _months(lines)
    for column in (T.DELIVERY_MONTH, T.ACCOUNTING_MONTH, T.DELIVERY_DATE):
        month = month_start(tranche.get(column))
        if month is not None and month not in months:
            months.append(month)
    return find_files(root, numbers, candidate_folders(root, months))


def year_folders(root: Path, years: list[int]) -> list[Path]:
    """Subfolders of the root named by one of the years (e.g. ``2026``, ``Contracts 2026``)."""
    try:
        children = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return []
    return [child for year in years for child in children if str(year) in re.findall(r"\d{4}", child.name)]


def find_contract_documents(root: str | Path, contract: dict) -> list[Path]:
    """Documents of a contract (our or the counterparty's contract number in the file name), year
    folders of the deal, start and end date first."""
    numbers = [to_text(contract.get(C.NUMBER)), to_text(contract.get(C.CP_NUMBER))]
    if not any(numbers) or not root:
        return []
    root = _check_root(root, "Contract")
    years: list[int] = []
    for column in (C.DEAL_DATE, C.START, C.END):
        moment = to_datetime(contract.get(column))
        if moment is not None and moment.year not in years:
            years.append(moment.year)
    return find_files(root, [n for n in numbers if n], year_folders(root, years))
