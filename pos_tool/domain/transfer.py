"""Export: transfer incoming certificates (PoS lines) to an outgoing contract.

Link convention
---------------
An outgoing PoS line stores its source in ``Previous PoS`` as ``<PoS_Number>#<Line>``;
the source line gets the new PoS number appended to ``Following PoS`` (";" separated).
The untransferred volume of an incoming line is its HHV minus the HHV of all lines
referencing it. Legacy lines that have ``Following PoS`` filled but no
``#``-references are treated as fully transferred.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime

from ..config import Settings
from ..schema import C, P, T
from ..store import Database
from ..util import is_blank, join_refs, norm_key, split_refs, to_float, to_int, to_text
from . import register
from .counterparties import CounterpartyList, Party

EPS = 1e-6


def line_ref(row: dict) -> str:
    return f"{to_text(row.get(P.NUMBER))}#{to_int(row.get(P.LINE)) or 1}"


def line_hhv(row: dict, default_coefficient: float = 1.1) -> float:
    hhv = to_float(row.get(P.HHV))
    if hhv is not None:
        return hhv
    lhv = to_float(row.get(P.LHV))
    if lhv is None:
        return 0.0
    coefficient = to_float(row.get(P.COEFFICIENT)) or default_coefficient
    return lhv * coefficient


class TransferIndex:
    """Transferred HHV per source line reference."""

    def __init__(self, db: Database, default_coefficient: float = 1.1):
        self.default_coefficient = default_coefficient
        self.used: dict[str, float] = {}
        for row in db.pos.rows:
            for ref in split_refs(row.get(P.PREVIOUS)):
                if "#" in ref:
                    self.used[ref] = self.used.get(ref, 0.0) + line_hhv(row, default_coefficient)

    def transferred(self, row: dict) -> float:
        return self.used.get(line_ref(row), 0.0)

    def remaining(self, row: dict) -> float:
        total = line_hhv(row, self.default_coefficient)
        ref = line_ref(row)
        if ref not in self.used and not is_blank(row.get(P.FOLLOWING)):
            return 0.0  # legacy link without line reference
        return max(total - self.used.get(ref, 0.0), 0.0)


@dataclass
class IncomingTranche:
    tranche: dict
    contract: dict | None
    lines: list[dict]
    total: float
    remaining: float

    @property
    def certificate_count(self) -> int:
        return len({norm_key(r.get(P.NUMBER)) for r in self.lines})


def incoming_tranches(db: Database, month: datetime, settings: Settings) -> list[IncomingTranche]:
    """Real tranches of purchase contracts delivered in the given month."""
    index = TransferIndex(db, settings.default("hhv_lhv_coefficient"))
    result = []
    for tranche in db.tranches.rows:
        if register.is_preliminary(tranche):
            continue
        tranche_month = register.tranche_month(tranche)
        if not tranche_month or (tranche_month.year, tranche_month.month) != (month.year, month.month):
            continue
        contract = register.find_contract(db, tranche.get(T.CONTRACT))
        if register.direction(contract) != "in":
            continue
        lines = register.pos_lines_of_tranche(db, tranche.get(T.CONTRACT), tranche.get(T.NUMBER))
        total = to_float(tranche.get(T.QUANTITY))
        if total is None:
            total = sum(line_hhv(r) for r in lines)
        remaining = sum(index.remaining(r) for r in lines)
        result.append(IncomingTranche(tranche, contract, lines, total, remaining))
    result.sort(key=lambda t: (norm_key(t.tranche.get(T.CONTRACT)), to_int(t.tranche.get(T.NUMBER)) or 0))
    return result


# ---------------------------------------------------------------- numbering
def next_pos_number(db: Database, pattern: str, when: datetime, reserved: set[str] | None = None) -> str:
    """Next PoS number for a pattern like 'CZ{yyyy}{mm}{seq:02d}'."""
    if "{seq" not in pattern:
        raise ValueError("The PoS number pattern must contain {seq}, e.g. CZ{yyyy}{mm}{seq:02d}.")
    head, tail = pattern.split("{seq", 1)
    seq_format = "{seq" + tail.split("}", 1)[0] + "}"
    suffix = tail.split("}", 1)[1].format(yyyy=when.year, yy=f"{when.year % 100:02d}", mm=f"{when.month:02d}")
    prefix = head.format(yyyy=when.year, yy=f"{when.year % 100:02d}", mm=f"{when.month:02d}")
    pattern_re = re.compile(re.escape(prefix) + r"(\d+)" + re.escape(suffix) + r"$")
    used = set(reserved or set())
    highest = 0
    for number in [to_text(r.get(P.NUMBER)) for r in db.pos.rows] + list(used):
        match = pattern_re.match(number or "")
        if match:
            highest = max(highest, int(match.group(1)))
    return prefix + seq_format.format(seq=highest + 1) + suffix


# ----------------------------------------------------------------- transfer
@dataclass
class Selection:
    line: dict          # incoming PoS row (object from db.pos.rows)
    hhv: float          # HHV volume to transfer


@dataclass
class TransferResult:
    pos_numbers: list[str]
    tranche: dict
    tranche_action: str
    new_rows: list[dict]
    warnings: list[str] = field(default_factory=list)


class TransferError(Exception):
    pass


def resolve_entity(settings: Settings, parties: CounterpartyList, code) -> Party:
    entity_cfg = settings["entities"].get(to_text(code) or "", {})
    name = entity_cfg.get("name") or to_text(code) or ""
    party = parties.find(name) or parties.find(code)
    if party:
        return party
    return Party(name=name, code=to_text(code), address=entity_cfg.get("address"),
                 certificate=entity_cfg.get("certificate"))


def resolve_counterparty(parties: CounterpartyList, name) -> Party:
    return parties.find(name) or Party(name=to_text(name) or "")


def transfer(db: Database, settings: Settings, parties: CounterpartyList, *,
             source_tranche: dict, selections: list[Selection], target_contract_number,
             issue_date: datetime, decide: register.ReplaceDecision | None = None) -> TransferResult:
    selections = [s for s in selections if s.hhv and s.hhv > EPS]
    if not selections:
        raise TransferError("No certificate volume selected.")
    target = register.find_contract(db, target_contract_number)
    if target is None:
        raise TransferError(f"Target contract '{target_contract_number}' not found.")
    warnings: list[str] = []
    if register.direction(target) != "out":
        warnings.append(f"Contract {target.get(C.NUMBER)} is not a sales contract (Entity_Position).")

    coefficient_default = settings.default("hhv_lhv_coefficient")
    index = TransferIndex(db, coefficient_default)
    for sel in selections:
        remaining = index.remaining(sel.line)
        if sel.hhv > remaining + 1e-6:
            raise TransferError(
                f"{line_ref(sel.line)}: requested {sel.hhv:.3f} MWh, available {remaining:.3f} MWh.")

    entity_code = target.get(C.ENTITY)
    pattern = settings["entities"].get(to_text(entity_code) or "", {}).get("pos_number_pattern")
    if not pattern:
        raise TransferError(f"No PoS number pattern set for entity '{entity_code}' (Settings).")
    supplier = resolve_entity(settings, parties, entity_code)
    recipient = resolve_counterparty(parties, target.get(C.COUNTERPARTY))
    if not supplier.certificate:
        warnings.append(f"No certificate number found for {supplier.name or entity_code}.")
    if not recipient.address:
        warnings.append(f"No address found for {recipient.name}.")

    total = sum(s.hhv for s in selections)
    weighted = [(to_float(s.line.get(P.CI)), s.hhv) for s in selections]
    known = [(ci, v) for ci, v in weighted if ci is not None]
    ci = round(sum(ci * v for ci, v in known) / sum(v for _, v in known), 2) if known else None
    if register.ci_out_of_range(target, ci):
        warnings.append(f"CI {ci} is outside the contract range "
                        f"{target.get(C.CI_MIN)} .. {target.get(C.CI_MAX)}.")
    month = register.tranche_month(source_tranche) or datetime(issue_date.year, issue_date.month, 1)

    tranche, action = register.insert_real_tranche(
        db, target, month=month, volume=round(total, 3), ci=ci, delivery_date=issue_date,
        decide=decide, tolerance=settings.get("volume_tolerance", 0.001),
        entity_name=supplier.name or None, counterparty_name=recipient.name or None)

    groups: "OrderedDict[str, list[Selection]]" = OrderedDict()
    for sel in selections:
        groups.setdefault(norm_key(sel.line.get(P.NUMBER)), []).append(sel)

    reserved: set[str] = set()
    new_rows: list[dict] = []
    numbers: list[str] = []
    for group in groups.values():
        number = next_pos_number(db, pattern, issue_date, reserved)
        reserved.add(number)
        numbers.append(number)
        for line_no, sel in enumerate(group, start=1):
            src = sel.line
            coefficient = to_float(src.get(P.COEFFICIENT)) or coefficient_default
            lhv = round(sel.hhv / coefficient, 3)
            row = dict(src)
            row.update({
                P.NUMBER: number,
                P.LINE: line_no,
                P.CONTRACT: target.get(C.NUMBER),
                P.TRANCHE: tranche.get(T.NUMBER),
                P.DELIVERY_MONTH: src.get(P.DELIVERY_MONTH) or month,
                P.ISSUANCE: datetime(issue_date.year, issue_date.month, issue_date.day),
                P.SUPPLIER: supplier.name or to_text(entity_code),
                P.SUPPLIER_ADDRESS: supplier.address,
                P.RECIPIENT: recipient.name,
                P.RECIPIENT_ADDRESS: recipient.address,
                P.CERTIFICATE: supplier.certificate,
                P.HHV: round(sel.hhv, 3),
                P.LHV: lhv,
                P.MJ: round(lhv * 3600, 3),
                P.COEFFICIENT: coefficient,
                P.PREVIOUS: line_ref(src),
                P.FOLLOWING: None,
            })
            if P.FILTER in row:
                row[P.FILTER] = None
            src[P.FOLLOWING] = join_refs(split_refs(src.get(P.FOLLOWING)) + [number])
            db.pos.rows.append(row)
            new_rows.append(row)

    return TransferResult(numbers, tranche, action, new_rows, warnings)
