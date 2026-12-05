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
from . import missing
from .counterparties import CounterpartyList, Party
from .missing import Ask, Cancelled, Question  # noqa: F401  (Cancelled re-exported for the UI)

EPS = 1e-6
ROUNDING = 0.0005   # MWh; volumes are entered and shown with 3 decimals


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


def _loose(value) -> str:
    return re.sub(r"[^0-9a-z]", "", norm_key(value))


def entity_code_for(settings: Settings, value) -> str | None:
    """Settings key of an entity given its code or name in any spelling."""
    wanted = _loose(value)
    if not wanted:
        return None
    for code, cfg in settings["entities"].items():
        if wanted in (_loose(code), _loose(cfg.get("name"))):
            return code
    return None


def resolve_entity_code(settings: Settings, *contracts: dict | None) -> tuple[str | None, str]:
    """(settings key, description) of our entity for a transfer.

    Order: Entity of the target contract, Entity of the source contract, default entity."""
    for contract in contracts:
        value = to_text((contract or {}).get(C.ENTITY))
        if value:
            code = entity_code_for(settings, value)
            if code:
                return code, value
            known = ", ".join(settings["entities"])
            raise TransferError(
                f"Entity '{value}' of contract {to_text(contract.get(C.NUMBER))} is not set up in Settings "
                f"(known entities: {known}). Enter it under 'Own entities' or correct the contract.")
    default = settings.get("default_entity")
    code = entity_code_for(settings, default)
    if code:
        return code, f"{code} (default, contract has no Entity)"
    raise TransferError("The contract has no Entity and no default entity is set in Settings.")


def resolve_entity(settings: Settings, parties: CounterpartyList, code) -> Party:
    entity_cfg = settings["entities"].get(to_text(code) or "", {})
    name = entity_cfg.get("name") or to_text(code) or ""
    party = parties.find(name) or parties.find(code)
    if party:
        return party
    return Party(name=name, code=to_text(code), address=entity_cfg.get("address"),
                 certificate=entity_cfg.get("certificate"))


def resolve_counterparty(parties: CounterpartyList, name, settings: Settings | None = None) -> Party:
    party = parties.find(name) or Party(name=to_text(name) or "")
    if settings is not None:
        stored = missing.remembered_party(settings, party.name or name)
        party.address = party.address or stored.get("address")
        party.certificate = party.certificate or stored.get("certificate")
    return party


def transfer(db: Database, settings: Settings, parties: CounterpartyList, *,
             source_tranche: dict, selections: list[Selection], target_contract_number,
             issue_date: datetime, decide: register.ReplaceDecision | None = None,
             ask: Ask | None = None, target_tranche: dict | None = None) -> TransferResult:
    """Issue outgoing PoS for the selected lines.

    With ``ask`` the user is asked for everything that is missing (entity, PoS number pattern,
    addresses, certificate number, feedstock data) and the PoS is issued with whatever is
    answered; without it missing optional data only produce warnings."""
    selections = [s for s in selections if s.hhv and s.hhv > EPS]
    if not selections:
        raise TransferError("No certificate volume selected.")
    target = register.find_contract(db, target_contract_number)
    if target is None:
        raise TransferError(f"Target contract '{target_contract_number}' not found.")
    warnings: list[str] = []
    if register.direction(target) != "out":
        warnings.append(f"Contract {target.get(C.NUMBER)} is not a sales contract (Entity_Position).")
    # target_tranche: existing real tranche of the target contract that receives the volume;
    # without it a new tranche is created (replacing preliminary tranches in order)
    if target_tranche is not None:
        if norm_key(target_tranche.get(T.CONTRACT)) != norm_key(target.get(C.NUMBER)):
            raise TransferError(f"Tranche {register.tranche_ref(target_tranche)} does not belong to contract "
                                f"{to_text(target.get(C.NUMBER))}.")
        if register.is_preliminary(target_tranche):
            raise TransferError("Certificates can be added to a real tranche only, not to a preliminary one.")

    coefficient_default = settings.default("hhv_lhv_coefficient")
    index = TransferIndex(db, coefficient_default)
    for sel in selections:
        remaining = index.remaining(sel.line)
        if sel.hhv > remaining and sel.hhv - remaining < ROUNDING:
            sel.hhv = remaining        # the volume field shows 3 decimals; take the exact rest
        if sel.hhv > remaining + 1e-9:
            raise TransferError(
                f"{line_ref(sel.line)}: requested {sel.hhv:.3f} MWh, available {remaining:.3f} MWh.")

    source_contract = register.find_contract(db, source_tranche.get(T.CONTRACT))
    try:
        entity_code, _ = resolve_entity_code(settings, target, source_contract)
    except TransferError as exc:
        codes = list(settings["entities"])
        if ask is None or not codes:
            raise
        answers, _ = missing.run(ask, "Own entity", [Question(
            "entity", "Issuing entity", missing.CHOICE, choices=codes, required=True,
            default=entity_code_for(settings, settings.get("default_entity")) or codes[0], note=str(exc))])
        entity_code = answers["entity"]
    pattern = (settings["entities"].get(entity_code) or {}).get("pos_number_pattern")
    if not pattern:
        if ask is None:
            raise TransferError(f"No PoS number pattern set for entity '{entity_code}' (Settings).")
        answers, remember = missing.run(ask, "PoS number", [Question(
            "pattern", f"PoS number pattern of {entity_code}", default="CZ{yyyy}{mm}{seq:02d}",
            required=True, can_remember=True, note="{yyyy}, {mm} and {seq} are replaced")])
        pattern = answers["pattern"]
        if "{seq" not in pattern:
            raise TransferError("The PoS number pattern must contain {seq}, e.g. CZ{yyyy}{mm}{seq:02d}.")
        if "pattern" in remember:
            entities = dict(settings["entities"])
            entities[entity_code] = {**entities.get(entity_code, {}), "pos_number_pattern": pattern}
            settings["entities"] = entities
    supplier = resolve_entity(settings, parties, entity_code)
    recipient = resolve_counterparty(parties, target.get(C.COUNTERPARTY), settings)

    # Outgoing lines as they will be issued; empty fields are asked for before anything is changed
    previews = []
    for sel in selections:
        row = dict(sel.line)
        row.update({
            P.SUPPLIER: supplier.name or to_text(entity_code),
            P.SUPPLIER_ADDRESS: supplier.address,
            P.RECIPIENT: recipient.name or None,
            P.RECIPIENT_ADDRESS: recipient.address,
            P.CERTIFICATE: supplier.certificate,
        })
        previews.append(row)
    questions = missing.line_questions(previews)
    rememberable = {P.SUPPLIER_ADDRESS, P.CERTIFICATE, P.RECIPIENT_ADDRESS}
    for q in questions:
        q.can_remember = q.key in rememberable
    answers, remember = missing.run(ask, "Missing information", questions)
    missing.apply_line_answers(previews, answers)
    first = previews[0]
    if P.SUPPLIER_ADDRESS in remember or P.CERTIFICATE in remember:
        entities = dict(settings["entities"])
        entry = dict(entities.get(entity_code, {}))
        if P.SUPPLIER_ADDRESS in remember and first.get(P.SUPPLIER_ADDRESS):
            entry["address"] = first.get(P.SUPPLIER_ADDRESS)
        if P.CERTIFICATE in remember and first.get(P.CERTIFICATE):
            entry["certificate"] = first.get(P.CERTIFICATE)
        entities[entity_code] = entry
        settings["entities"] = entities
    if P.RECIPIENT_ADDRESS in remember and first.get(P.RECIPIENT):
        missing.remember_party(settings, first.get(P.RECIPIENT), address=first.get(P.RECIPIENT_ADDRESS))
    if is_blank(first.get(P.CERTIFICATE)):
        warnings.append(f"No certificate number for {supplier.name or entity_code}; the PoS was issued without it.")
    if is_blank(first.get(P.RECIPIENT_ADDRESS)):
        warnings.append(f"No address for {first.get(P.RECIPIENT) or 'the recipient'}; the PoS was issued without it.")

    total = sum(s.hhv for s in selections)
    weighted = [(to_float(row.get(P.CI)), s.hhv) for row, s in zip(previews, selections)]
    known = [(ci, v) for ci, v in weighted if ci is not None]
    ci = round(sum(ci * v for ci, v in known) / sum(v for _, v in known), 2) if known else None
    if ci is None:
        warnings.append("The selected lines have no CI; the tranche has no CI and no price.")
    if register.ci_out_of_range(target, ci):
        warnings.append(f"CI {ci} is outside the contract range "
                        f"{target.get(C.CI_MIN)} .. {target.get(C.CI_MAX)}.")
    month = register.tranche_month(source_tranche) or datetime(issue_date.year, issue_date.month, 1)

    if target_tranche is not None:
        tranche, action = target_tranche, "extended"
        register.add_to_tranche(target, tranche, round(total, 3), ci)
    else:
        tranche, action = register.insert_real_tranche(
            db, target, month=month, volume=round(total, 3), ci=ci, delivery_date=issue_date,
            decide=decide, tolerance=settings.get("volume_tolerance", 0.001),
            entity_name=first.get(P.SUPPLIER) or None, counterparty_name=first.get(P.RECIPIENT) or None)
    register.link_tranches(source_tranche, tranche)

    groups: "OrderedDict[str, list[tuple[Selection, dict]]]" = OrderedDict()
    for sel, preview in zip(selections, previews):
        groups.setdefault(norm_key(sel.line.get(P.NUMBER)), []).append((sel, preview))

    reserved: set[str] = set()
    new_rows: list[dict] = []
    numbers: list[str] = []
    for group in groups.values():
        number = next_pos_number(db, pattern, issue_date, reserved)
        reserved.add(number)
        numbers.append(number)
        for line_no, (sel, preview) in enumerate(group, start=1):
            src = sel.line
            coefficient = to_float(src.get(P.COEFFICIENT)) or coefficient_default
            lhv = round(sel.hhv / coefficient, 3)
            row = dict(preview)
            row.update({
                P.NUMBER: number,
                P.LINE: line_no,
                P.CONTRACT: target.get(C.NUMBER),
                P.TRANCHE: tranche.get(T.NUMBER),
                P.DELIVERY_MONTH: src.get(P.DELIVERY_MONTH) or month,
                P.ISSUANCE: datetime(issue_date.year, issue_date.month, issue_date.day),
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


# ------------------------------------------------------ tranche from PoS lines
@dataclass
class TrancheFromPos:
    contract: str
    month: datetime | None
    lines: list[dict]
    tranche: dict | None = None
    action: str = ""


def _line_month(line: dict) -> datetime | None:
    month = line.get(P.DELIVERY_MONTH) or line.get(P.ISSUANCE)
    return datetime(month.year, month.month, 1) if month else None


def group_lines_for_tranches(db: Database, lines: list[dict]) -> list[TrancheFromPos]:
    """One group per contract and delivery month, oldest month first.

    Month = Delivery_Month of the line (month of Date_of_issuance when it is empty)."""
    groups: "dict[tuple, TrancheFromPos]" = {}
    for line in lines:
        month = _line_month(line)
        key = (norm_key(line.get(P.CONTRACT)), month)
        if key not in groups:
            groups[key] = TrancheFromPos(to_text(line.get(P.CONTRACT)) or "", month, [])
        groups[key].lines.append(line)
    return sorted(groups.values(), key=lambda g: (g.month or datetime.max, norm_key(g.contract)))


def create_tranches_from_pos(db: Database, settings: Settings, lines: list[dict],
                             decide: register.ReplaceDecision | None = None) -> list[TrancheFromPos]:
    """One real tranche per contract and delivery month of the given PoS lines, oldest month first.

    Quantity = sum of HHV, CI = HHV weighted average, delivery date = latest date of issuance.
    The lines get the new tranche number. Preliminary tranches are consumed as in the export."""
    groups = group_lines_for_tranches(db, lines)
    coefficient = settings.default("hhv_lhv_coefficient")
    for group in groups:
        if not group.contract:
            raise TransferError("Some selected lines have no Contract_Number.")
        contract = register.find_contract(db, group.contract)
        if contract is None:
            raise TransferError(f"Contract '{group.contract}' is not in Contracts.")
        if group.month is None:
            raise TransferError(f"Lines of contract {group.contract} have neither Delivery_Month "
                                "nor Date_of_issuance.")
    for group in groups:
        contract = register.find_contract(db, group.contract)
        volumes = [(line_hhv(r, coefficient), to_float(r.get(P.CI))) for r in group.lines]
        volume = round(sum(v for v, _ in volumes), 3)
        known = [(v, ci) for v, ci in volumes if ci is not None and v]
        ci = round(sum(v * c for v, c in known) / sum(v for v, _ in known), 2) if known else None
        issued = [r.get(P.ISSUANCE) for r in group.lines if r.get(P.ISSUANCE)]
        first = group.lines[0]
        supplier, recipient = to_text(first.get(P.SUPPLIER)), to_text(first.get(P.RECIPIENT))
        if register.direction(contract) == "out":
            entity_name, counterparty_name = supplier, recipient
        else:
            entity_name, counterparty_name = recipient, supplier
        tranche, action = register.insert_real_tranche(
            db, contract, month=group.month, volume=volume, ci=ci,
            delivery_date=max(issued) if issued else None, decide=decide,
            tolerance=settings.get("volume_tolerance", 0.001),
            entity_name=entity_name, counterparty_name=counterparty_name)
        for line in group.lines:
            line[P.TRANCHE] = tranche.get(T.NUMBER)
        group.tranche, group.action = tranche, action
    return groups


# ------------------------------------------------------- removing from a tranche
@dataclass
class RemoveResult:
    removed: int                      # PoS lines deleted (outgoing) or unassigned (incoming)
    volume: float                     # HHV taken off the tranche
    pos_numbers: list[str]            # outgoing PoS numbers that no longer exist at all
    source_tranches: list[str]        # source tranches that got volume back
    empty: bool                       # the tranche has no PoS lines left
    zeroed: int = 0                   # lines kept with zero quantity (part of a multi-line PoS)


QUANTITY_COLUMNS = (P.HHV, P.LHV, P.MJ)


def pos_ci(lines: list[dict]) -> float | None:
    """CI of one PoS: line CI weighted by Sn (the line shares), not by the current quantity."""
    pairs = [(to_float(r.get(P.CI)), to_float(r.get(P.SN))) for r in lines]
    pairs = [(ci, sn) for ci, sn in pairs if ci is not None]
    if not pairs:
        return None
    if all(sn is not None and sn > 0 for _, sn in pairs):
        return sum(ci * sn for ci, sn in pairs) / sum(sn for _, sn in pairs)
    return sum(ci for ci, _ in pairs) / len(pairs)


def tranche_ci(lines: list[dict], coefficient: float) -> float | None:
    """CI of a tranche: CI of each PoS (by Sn) weighted by the PoS volume in the tranche."""
    groups: dict[str, list[dict]] = {}
    for line in lines:
        groups.setdefault(norm_key(line.get(P.NUMBER)), []).append(line)
    known = []
    for group in groups.values():
        ci, volume = pos_ci(group), sum(line_hhv(r, coefficient) for r in group)
        if ci is not None and volume > 0:
            known.append((ci, volume))
    if not known:
        return None
    return round(sum(ci * v for ci, v in known) / sum(v for _, v in known), 2)


def remove_from_tranche(db: Database, settings: Settings, tranche: dict, lines: list[dict]) -> RemoveResult:
    """Take PoS lines out of a tranche. A PoS is never split:

    Sales tranche: when all lines of a PoS are chosen (or the other lines already have zero
    quantity), the PoS is deleted as a whole. When only some
    lines of a multi-line PoS are chosen, these lines stay in the PoS with zero quantity
    (Sn, emissions and CI of the PoS do not change). Either way the incoming lines they came from
    get the volume back; Following PoS loses the number only when the PoS no longer exists, and
    Source/Destination links without remaining lines are removed.
    Purchase tranche: whole PoS only, the lines are unassigned from the tranche (not when already
    transferred). Quantity, CI (by PoS, see tranche_ci), price and value of the tranche are updated."""
    contract = register.find_contract(db, tranche.get(T.CONTRACT))
    coefficient = settings.default("hhv_lhv_coefficient")
    key, number = norm_key(tranche.get(T.CONTRACT)), to_int(tranche.get(T.NUMBER))
    chosen = [r for r in lines if norm_key(r.get(P.CONTRACT)) == key and to_int(r.get(P.TRANCHE)) == number]
    if not chosen:
        raise TransferError("The selected lines do not belong to this tranche.")
    volume = sum(line_hhv(r, coefficient) for r in chosen)
    outgoing = register.direction(contract) == "out"
    in_tranche = register.pos_lines_of_tranche(db, tranche.get(T.CONTRACT), number)
    chosen_ids = {id(r) for r in chosen}
    partial = {norm_key(r.get(P.NUMBER)) for r in in_tranche
               if id(r) not in chosen_ids and norm_key(r.get(P.NUMBER)) in
               {norm_key(c.get(P.NUMBER)) for c in chosen}}
    gone_numbers: list[str] = []
    returned: list[str] = []
    zeroed = 0
    if outgoing:
        # lines left from an earlier removal have zero quantity: when only those would stay,
        # the PoS ends as a whole
        for pos_key in list(partial):
            others = [r for r in in_tranche if id(r) not in chosen_ids and norm_key(r.get(P.NUMBER)) == pos_key]
            if all(line_hhv(r, coefficient) <= EPS for r in others):
                partial.discard(pos_key)
                chosen += others
                chosen_ids.update(id(r) for r in others)
        by_ref = {norm_key(line_ref(r)): r for r in db.pos.rows}
        delete = [r for r in chosen if norm_key(r.get(P.NUMBER)) not in partial]
        keep = [r for r in chosen if norm_key(r.get(P.NUMBER)) in partial]
        for line in keep:
            for column in QUANTITY_COLUMNS:
                if column in line or column in db.pos.headers:
                    line[column] = 0
            zeroed += 1
        delete_ids = {id(r) for r in delete}
        db.pos.rows = [r for r in db.pos.rows if id(r) not in delete_ids]
        for line in chosen:
            pos_number = to_text(line.get(P.NUMBER)) or ""
            for ref in split_refs(line.get(P.PREVIOUS)):
                source = by_ref.get(norm_key(ref))
                if source is None:
                    continue
                if id(line) in delete_ids:
                    still = any(norm_key(r.get(P.NUMBER)) == norm_key(pos_number)
                                and norm_key(ref) in {norm_key(x) for x in split_refs(r.get(P.PREVIOUS))}
                                for r in db.pos.rows)
                    if not still:
                        source[P.FOLLOWING] = join_refs([x for x in split_refs(source.get(P.FOLLOWING))
                                                         if norm_key(x) != norm_key(pos_number)])
                src_tranche = register.find_tranche(db, source.get(P.CONTRACT), source.get(P.TRANCHE))
                if src_tranche is not None and register.tranche_ref(src_tranche) not in returned:
                    returned.append(register.tranche_ref(src_tranche))
            if not any(norm_key(r.get(P.NUMBER)) == norm_key(pos_number) for r in db.pos.rows):
                if pos_number not in gone_numbers:
                    gone_numbers.append(pos_number)
        removed = len(delete)
    else:
        if partial:
            names = sorted({to_text(r.get(P.NUMBER)) or "" for r in chosen if norm_key(r.get(P.NUMBER)) in partial})
            raise TransferError("A PoS cannot be split. Select all lines of PoS " + ", ".join(names) + ".")
        index = TransferIndex(db, coefficient)
        moved = [line_ref(r) for r in chosen if index.transferred(r) > EPS]
        if moved:
            raise TransferError("These lines were already transferred and cannot leave the tranche: "
                                + ", ".join(moved))
        for line in chosen:
            line[P.TRANCHE] = None
        removed = len(chosen)

    remaining = register.pos_lines_of_tranche(db, tranche.get(T.CONTRACT), number)
    tranche[T.QUANTITY] = round(max((to_float(tranche.get(T.QUANTITY)) or 0.0) - volume, 0.0), 3)
    ci = tranche_ci(remaining, coefficient)
    if ci is not None:
        tranche[T.CI] = ci
    price = register.unit_price(contract, tranche.get(T.CI)) if contract else None
    if price is not None:
        tranche[T.UNIT_PRICE] = price
    register.update_tranche_value(tranche)

    if outgoing:
        # links to source tranches that no longer supply any line of this tranche
        by_ref = {norm_key(line_ref(r)): r for r in db.pos.rows}
        still_sources = set()
        for line in remaining:
            for ref in split_refs(line.get(P.PREVIOUS)):
                source = by_ref.get(norm_key(ref))
                if source is not None:
                    still_sources.add(norm_key(f"{to_text(source.get(P.CONTRACT))}#{to_int(source.get(P.TRANCHE))}"))
        mine = register.tranche_ref(tranche)
        for ref in split_refs(tranche.get(T.SOURCE)):
            if norm_key(ref) in still_sources:
                continue
            register.remove_link(tranche, T.SOURCE, ref)
            contract_no, src_no = register.parse_tranche_ref(ref)
            src = register.find_tranche(db, contract_no, src_no)
            if src is not None:
                register.remove_link(src, T.DESTINATION, mine)
    return RemoveResult(removed, round(volume, 3), gone_numbers, returned, not remaining, zeroed)


# ------------------------------------------------------- changing line quantities
@dataclass
class QuantityChange:
    line: dict
    hhv: float                        # new HHV of the line


def available_for(db: Database, settings: Settings, line: dict) -> float:
    """How much the line of an issued PoS can grow: the free volume of its source line(s)."""
    coefficient = settings.default("hhv_lhv_coefficient")
    index = TransferIndex(db, coefficient)
    by_ref = {norm_key(line_ref(r)): r for r in db.pos.rows}
    sources = [by_ref.get(norm_key(ref)) for ref in split_refs(line.get(P.PREVIOUS))]
    sources = [s for s in sources if s is not None]
    if len(sources) != 1:
        return 0.0
    return index.remaining(sources[0])


def set_line_quantities(db: Database, settings: Settings, tranche: dict,
                        changes: list[QuantityChange]) -> RemoveResult:
    """Change HHV of lines of issued PoS in a sales tranche (return part of the volume to the
    source, or take more from it). Sn, emissions and CI stay. Lines set to 0 stay in the PoS;
    a PoS with no line with quantity left ends as a whole (remove_from_tranche)."""
    contract = register.find_contract(db, tranche.get(T.CONTRACT))
    if register.direction(contract) != "out":
        raise TransferError("Quantities of incoming PoS lines cannot be changed here.")
    coefficient_default = settings.default("hhv_lhv_coefficient")
    key, number = norm_key(tranche.get(T.CONTRACT)), to_int(tranche.get(T.NUMBER))
    delta, returned = 0.0, []
    by_ref = {norm_key(line_ref(r)): r for r in db.pos.rows}
    for change in changes:
        line = change.line
        if norm_key(line.get(P.CONTRACT)) != key or to_int(line.get(P.TRANCHE)) != number:
            raise TransferError(f"{line_ref(line)} does not belong to this tranche.")
        old = line_hhv(line, coefficient_default)
        new = max(round(change.hhv, 3), 0.0)
        if new > old + EPS:
            free = available_for(db, settings, line)
            if new - old > free + ROUNDING:
                raise TransferError(f"{line_ref(line)}: {new - old:.3f} MWh more requested, "
                                    f"{free:.3f} MWh free in the source line.")
        if abs(new - old) <= EPS:
            continue
        coefficient = to_float(line.get(P.COEFFICIENT)) or coefficient_default
        lhv = round(new / coefficient, 3)
        line[P.HHV] = new
        line[P.LHV] = lhv
        line[P.MJ] = round(lhv * 3600, 3)
        delta += new - old
        for ref in split_refs(line.get(P.PREVIOUS)):
            source = by_ref.get(norm_key(ref))
            if source is not None:
                src = register.find_tranche(db, source.get(P.CONTRACT), source.get(P.TRANCHE))
                if src is not None and register.tranche_ref(src) not in returned:
                    returned.append(register.tranche_ref(src))
    tranche[T.QUANTITY] = round(max((to_float(tranche.get(T.QUANTITY)) or 0.0) + delta, 0.0), 3)
    # a PoS whose lines are all zero now ends as a whole
    lines = register.pos_lines_of_tranche(db, tranche.get(T.CONTRACT), number)
    groups: dict[str, list[dict]] = {}
    for line in lines:
        groups.setdefault(norm_key(line.get(P.NUMBER)), []).append(line)
    empty = [r for g in groups.values() if all(line_hhv(r, coefficient_default) <= EPS for r in g) for r in g]
    gone: list[str] = []
    if empty:
        result = remove_from_tranche(db, settings, tranche, empty)
        gone = result.pos_numbers
    remaining = register.pos_lines_of_tranche(db, tranche.get(T.CONTRACT), number)
    ci = tranche_ci(remaining, coefficient_default)
    if ci is not None:
        tranche[T.CI] = ci
    price = register.unit_price(contract, tranche.get(T.CI)) if contract else None
    if price is not None:
        tranche[T.UNIT_PRICE] = price
    register.update_tranche_value(tranche)
    return RemoveResult(len(empty), round(-delta, 3), gone, returned, not remaining,
                        sum(1 for c in changes if c.hhv <= EPS))
