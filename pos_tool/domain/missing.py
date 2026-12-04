"""Information missing for issuing a PoS: questions for the user instead of stopping.

The domain code builds a list of ``Question`` objects; the UI shows them in one dialog and
returns the answers (``Ask``). An empty answer is allowed for optional questions; the PoS is
then issued with the field empty.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from ..config import Settings
from ..schema import P
from ..util import is_blank, norm_key, to_float, to_text

TEXT, NUMBER, CHOICE = "text", "number", "choice"


@dataclass
class Question:
    key: str                         # identifier of the answer
    label: str                       # shown to the user
    kind: str = TEXT
    choices: list[str] = field(default_factory=list)
    default: str = ""
    required: bool = False
    note: str = ""                   # e.g. which lines the answer is used for
    can_remember: bool = False       # offer to store the answer in Settings


class Cancelled(Exception):
    """The user closed the dialog without issuing."""


# ask(title, questions) -> {key: value} (value '' when left empty) and set of remembered keys,
# or None when cancelled
Ask = Callable[[str, list[Question]], "tuple[dict[str, str], set[str]] | None"]


def run(ask: Ask | None, title: str, questions: list[Question]) -> tuple[dict[str, str], set[str]]:
    if not questions or ask is None:
        return {q.key: q.default for q in questions}, set()
    result = ask(title, questions)
    if result is None:
        raise Cancelled()
    return result


# Fields of a PoS line that the certificate needs; asked when empty.
HEADER_FIELDS = [
    (P.SUPPLIER, "Supplier"),
    (P.SUPPLIER_ADDRESS, "Supplier address"),
    (P.CERTIFICATE, "Supplier certificate number"),
    (P.RECIPIENT, "Recipient"),
    (P.RECIPIENT_ADDRESS, "Recipient address"),
    (P.DISPATCH_ADDRESS, "Address of dispatch"),
    (P.RECEIPT_ADDRESS, "Address of receipt"),
    (P.PRODUCTION_COUNTRY, "Production country"),
]
LINE_FIELDS = [
    (P.FEEDSTOCK, "Feedstock", TEXT),
    (P.ORIGIN_COUNTRY, "Country of origin of the feedstock", TEXT),
    (P.CI, "Total emissions (CI) [gCO2eq/MJ]", NUMBER),
]


def line_questions(lines: list[dict], prefix: str = "") -> list[Question]:
    """Questions for empty fields of PoS lines (header fields from the first line)."""
    questions = []
    if not lines:
        return questions
    first = lines[0]
    for column, label in HEADER_FIELDS:
        if is_blank(first.get(column)):
            questions.append(Question(f"{prefix}{column}", label))
    for column, label, kind in LINE_FIELDS:
        empty = [to_text(r.get(P.LINE)) or "?" for r in lines if is_blank(r.get(column))]
        if empty:
            note = "" if len(empty) == len(lines) == 1 else f"lines {', '.join(empty)}"
            questions.append(Question(f"{prefix}{column}", label, kind, note=note))
    return questions


def apply_line_answers(lines: list[dict], answers: dict[str, str], prefix: str = "") -> int:
    """Write answers into empty fields of the lines; returns the number of changed cells."""
    changed = 0
    header = {column for column, _ in HEADER_FIELDS}
    kinds = {column: kind for column, _, kind in LINE_FIELDS}
    for key, value in answers.items():
        if not key.startswith(prefix) or is_blank(value):
            continue
        column = key[len(prefix):]
        if column not in header and column not in kinds:
            continue
        stored = to_float(value) if kinds.get(column) == NUMBER else value.strip()
        if stored is None:
            continue
        for row in lines:
            if is_blank(row.get(column)):
                row[column] = stored
                changed += 1
    return changed


def remember_party(settings: Settings, name: str, address: str | None = None,
                   certificate: str | None = None) -> None:
    """Store an address / certificate number for a counterparty in Settings."""
    if not name:
        return
    info = dict(settings.get("counterparty_info") or {})
    entry = dict(info.get(name) or {})
    if address:
        entry["address"] = address
    if certificate:
        entry["certificate"] = certificate
    info[name] = entry
    settings["counterparty_info"] = info


def remembered_party(settings: Settings, name) -> dict:
    wanted = norm_key(name)
    for key, value in (settings.get("counterparty_info") or {}).items():
        if norm_key(key) == wanted:
            return value or {}
    return {}
