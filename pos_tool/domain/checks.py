"""Checks of the register: what follows from a corrected PoS line, and open points of a month.

``downstream``: outgoing PoS and tranches made from incoming PoS lines (after a supplier corrected
a value, they may have to be issued again; nothing is changed here).
``month_close``: open points up to a delivery month (not transferred volume, preliminary tranches
of past months, tranches without invoice, over-transferred lines, tranche quantity different from
its PoS lines, PoS documents missing in the archive).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from ..config import Settings
from ..schema import P, T
from ..store import Database
from ..util import fmt_month, fmt_number, is_blank, month_start, norm_key, split_refs, to_float, to_text
from . import register, transfer
from .transfer import ROUNDING, TransferIndex, by_pos, line_hhv, pos_label

# --------------------------------------------------------------------- downstream


@dataclass
class Follower:
    pos: str                     # outgoing PoS (label)
    tranche: str                 # its tranche <contract>#<number>, "" when none
    hhv: float                   # HHV of the outgoing lines made from the given lines
    lines: list[dict] = field(default_factory=list)


@dataclass
class Downstream:
    followers: list[Follower] = field(default_factory=list)
    over: list[tuple[str, float]] = field(default_factory=list)   # (line ref, MWh transferred above the line)

    @property
    def empty(self) -> bool:
        return not self.followers and not self.over

    def text(self) -> str:
        """Message for the user."""
        out = []
        if self.followers:
            out.append("Outgoing PoS made from the changed line(s); they were not changed:")
            out += [f"  {f.pos}  (tranche {f.tranche or '-'}, {fmt_number(f.hhv)} MWh from these lines)"
                    for f in self.followers]
        if self.over:
            out.append("More volume was transferred than the line now has:")
            out += [f"  {ref}: {fmt_number(mwh)} MWh above the line" for ref, mwh in self.over]
        return "\n".join(out)


def downstream(db: Database, settings: Settings, lines: list[dict],
               index: TransferIndex | None = None) -> Downstream:
    """Outgoing PoS (and their tranches) made from ``lines``, and lines transferred above their volume."""
    coefficient = settings.default("hhv_lhv_coefficient")
    index = index or TransferIndex(db, coefficient)
    result = Downstream()
    found: dict[str, Follower] = {}
    for line in lines:
        for row in index.followers(line):
            key = transfer.pos_key(row)
            follower = found.get(key)
            if follower is None:
                tranche = register.find_tranche(db, row.get(P.CONTRACT), row.get(P.TRANCHE))
                follower = found[key] = Follower(pos_label(row), register.tranche_ref(tranche) if tranche else "", 0.0)
            if all(row is not other for other in follower.lines):
                follower.lines.append(row)
                follower.hhv += line_hhv(row, coefficient)
        over = index.transferred(line) - line_hhv(line, coefficient)
        if over > ROUNDING:
            result.over.append((transfer.line_ref(line), round(over, 3)))
    result.followers = list(found.values())
    return result


# --------------------------------------------------------------------- month close
AREAS = ["Not transferred", "Over-transferred", "Preliminary", "Invoice", "Tranche volume", "Document",
         "Source"]


@dataclass
class Finding:
    area: str                    # one of AREAS
    month: datetime | None
    reference: str               # PoS or tranche
    detail: str
    row: dict | None = None      # PoS line or tranche to open
    kind: str = "pos"            # "pos" | "tranche"


def _line_month(line: dict) -> datetime | None:
    return month_start(line.get(P.DELIVERY_MONTH) or line.get(P.ISSUANCE))


def _in_scope(month: datetime | None, until: datetime, since: datetime | None) -> bool:
    if month is None:
        return since is None             # no month: shown when all months up to ``until`` are checked
    return month <= until and (since is None or month >= since)


def month_close(db: Database, settings: Settings, until: datetime, *, since: datetime | None = None,
                archive_root: str | None = None,
                find_documents: Callable[[str, list[dict]], list] | None = None) -> list[Finding]:
    """Open points of the delivery months ``since`` .. ``until`` (``since`` None = all months up to
    ``until``). Documents are looked for only when ``archive_root`` is given."""
    until = month_start(until)
    since = month_start(since) if since is not None else None
    coefficient = settings.default("hhv_lhv_coefficient")
    tolerance = max(float(settings.get("volume_tolerance", 0.001) or 0.0), ROUNDING)
    index = TransferIndex(db, coefficient)
    directions: dict[str, str | None] = {}

    def direction(contract) -> str | None:
        key = norm_key(contract)
        if key not in directions:
            directions[key] = register.direction(register.find_contract(db, contract))
        return directions[key]

    out: list[Finding] = []
    incoming = [r for r in db.pos.rows if direction(r.get(P.CONTRACT)) == "in"]
    for lines in by_pos(incoming).values():
        month = _line_month(lines[0])
        if not _in_scope(month, until, since):
            continue
        label = pos_label(lines[0])
        rest = sum(index.remaining(r) for r in lines)
        if rest > ROUNDING:
            total = sum(line_hhv(r, coefficient) for r in lines)
            out.append(Finding("Not transferred", month, label,
                               f"{fmt_number(rest)} of {fmt_number(total)} MWh not transferred "
                               f"(contract {to_text(lines[0].get(P.CONTRACT)) or '-'})", lines[0]))
        for line in lines:
            over = index.transferred(line) - line_hhv(line, coefficient)
            if over > ROUNDING:
                out.append(Finding("Over-transferred", month, f"{label} line {line.get(P.LINE) or 1}",
                                   f"{fmt_number(over)} MWh more transferred than the line has "
                                   f"({fmt_number(line_hhv(line, coefficient))} MWh)", line))
        if archive_root and find_documents is not None:
            try:
                found = find_documents(archive_root, lines)
            except Exception as exc:
                out.append(Finding("Document", month, label, f"Archive not searched: {exc}", lines[0]))
                archive_root = None
            else:
                if not found:
                    out.append(Finding("Document", month, label, "No document with the PoS number in the archive",
                                       lines[0]))
    outgoing = [r for r in db.pos.rows if direction(r.get(P.CONTRACT)) == "out"]
    for line in outgoing:
        month = _line_month(line)
        if not _in_scope(month, until, since):
            continue
        for ref in split_refs(line.get(P.PREVIOUS)):
            if "#" in ref and norm_key(ref) not in index.by_ref:
                out.append(Finding("Source", month, f"{pos_label(line)} line {line.get(P.LINE) or 1}",
                                   f"Previous PoS {ref} is not in the register", line))
    for tranche in db.tranches.rows:
        month = register.tranche_month(tranche)
        if not _in_scope(month, until, since):
            continue
        ref = register.tranche_ref(tranche)
        if register.is_preliminary(tranche):
            out.append(Finding("Preliminary", month, ref,
                               f"Preliminary tranche of {fmt_month(month) or 'no month'} not replaced by a delivery "
                               f"({fmt_number(tranche.get(T.QUANTITY))} MWh planned)", tranche, "tranche"))
            continue
        quantity = to_float(tranche.get(T.QUANTITY)) or 0.0
        if quantity > ROUNDING and is_blank(tranche.get(T.INVOICE)):
            out.append(Finding("Invoice", month, ref, f"No invoice number ({fmt_number(quantity)} MWh, "
                               f"{fmt_number(tranche.get(T.VALUE), 2) or '-'} EUR)", tranche, "tranche"))
        lines = register.pos_lines_of_tranche(db, tranche.get(T.CONTRACT), tranche.get(T.NUMBER))
        if lines:
            total = sum(line_hhv(r, coefficient) for r in lines)
            if abs(total - quantity) > tolerance:
                out.append(Finding("Tranche volume", month, ref,
                                   f"Tranche {fmt_number(quantity)} MWh, its PoS lines {fmt_number(total)} MWh",
                                   tranche, "tranche"))
    order = {area: i for i, area in enumerate(AREAS)}
    out.sort(key=lambda f: (order.get(f.area, 99), f.month or datetime.min, f.reference))
    return out
