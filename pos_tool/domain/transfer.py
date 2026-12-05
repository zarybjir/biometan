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
from dataclasses import dataclass, field
from datetime import datetime

from ..config import Settings
from ..schema import C, P, T
from ..store import Database
from ..util import fmt_number, is_blank, join_refs, month_start, norm_key, split_refs, to_float, to_int, to_text
from . import register
from . import missing
from .counterparties import CounterpartyList, Party
from .missing import Ask, Question

EPS = 1e-6
ROUNDING = 0.0005   # MWh; volumes are entered and shown with 3 decimals


def batch_of(row: dict) -> int:
    """Batch of a PoS line; an empty batch is batch 1."""
    return to_int(row.get(P.BATCH)) or 1


def pos_key(row: dict) -> str:
    """Identity of a PoS: PoS number + batch (one supplier document can hold several PoS as batches)."""
    return f"{norm_key(row.get(P.NUMBER))}#b{batch_of(row)}"


def pos_label(row: dict) -> str:
    """PoS number for display, with the batch when it is not 1."""
    number = to_text(row.get(P.NUMBER)) or ""
    return number if batch_of(row) == 1 else f"{number} (batch {batch_of(row)})"


def line_ref(row: dict) -> str:
    """Reference of a line in Previous PoS: <PoS>#<line>, for batch 2 and higher <PoS>#B<batch>#<line>."""
    number, line = to_text(row.get(P.NUMBER)), to_int(row.get(P.LINE)) or 1
    return f"{number}#{line}" if batch_of(row) == 1 else f"{number}#B{batch_of(row)}#{line}"


def line_hhv(row: dict, default_coefficient: float) -> float:
    """HHV of a line; from LHV x coefficient (of the line, else ``default_coefficient``) when empty."""
    hhv = to_float(row.get(P.HHV))
    if hhv is not None:
        return hhv
    lhv = to_float(row.get(P.LHV))
    if lhv is None:
        return 0.0
    coefficient = to_float(row.get(P.COEFFICIENT)) or default_coefficient
    return lhv * coefficient


def by_pos(lines: list[dict]) -> dict[str, list[dict]]:
    """Lines grouped by PoS (``pos_key``: number + batch), in order of appearance."""
    groups: dict[str, list[dict]] = {}
    for line in lines:
        groups.setdefault(pos_key(line), []).append(line)
    return groups


def by_pos_number(lines: list[dict]) -> dict[str, list[dict]]:
    """Lines grouped by PoS number only (normalised key); for older references without a line."""
    groups: dict[str, list[dict]] = {}
    for line in lines:
        groups.setdefault(norm_key(line.get(P.NUMBER)), []).append(line)
    return groups


class TransferIndex:
    """Transferred HHV per source line reference (references compared with norm_key)."""

    def __init__(self, db: Database, default_coefficient: float):
        self.default_coefficient = default_coefficient
        self.used: dict[str, float] = {}
        self.by_ref: dict[str, dict] = {}            # norm_key(<PoS>#<line>) -> line
        self.by_number = by_pos_number(db.pos.rows)  # older Previous PoS: the PoS number only
        self.next_lines: dict[str, list[dict]] = {}  # norm_key(ref in Previous PoS) -> lines with it
        for row in db.pos.rows:
            self.by_ref[norm_key(line_ref(row))] = row
            for ref in split_refs(row.get(P.PREVIOUS)):
                key = norm_key(ref)
                self.next_lines.setdefault(key, []).append(row)
                if "#" in ref:
                    self.used[key] = self.used.get(key, 0.0) + line_hhv(row, default_coefficient)

    def sources(self, line: dict) -> list[dict]:
        """Incoming lines an outgoing line came from (Previous PoS: <PoS>#<line>, or a PoS number)."""
        out: list[dict] = []
        for ref in split_refs(line.get(P.PREVIOUS)):
            key = norm_key(ref)
            found = [self.by_ref[key]] if key in self.by_ref else ([] if "#" in ref else self.by_number.get(key, []))
            out += [row for row in found if row is not line and all(row is not o for o in out)]
        return out

    def followers(self, line: dict) -> list[dict]:
        """Outgoing lines made from ``line`` (their Previous PoS names the line or its PoS number)."""
        found = self.next_lines.get(norm_key(line_ref(line)), []) + \
            self.next_lines.get(norm_key(line.get(P.NUMBER)), [])
        return [row for i, row in enumerate(found) if row is not line and all(row is not o for o in found[:i])]

    def transferred(self, row: dict) -> float:
        return self.used.get(norm_key(line_ref(row)), 0.0)

    def remaining(self, row: dict) -> float:
        key = norm_key(line_ref(row))
        if key not in self.used and not is_blank(row.get(P.FOLLOWING)):
            return 0.0  # legacy link without line reference
        return max(line_hhv(row, self.default_coefficient) - self.used.get(key, 0.0), 0.0)


@dataclass
class IncomingTranche:
    tranche: dict
    contract: dict | None
    lines: list[dict]
    total: float
    remaining: float

    @property
    def certificate_count(self) -> int:
        return len({pos_key(r) for r in self.lines})


def incoming_tranches(db: Database, month: datetime, settings: Settings,
                      index: TransferIndex | None = None) -> list[IncomingTranche]:
    """Real tranches of purchase contracts delivered in the given month."""
    index = index or TransferIndex(db, settings.default("hhv_lhv_coefficient"))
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
            total = sum(line_hhv(r, index.default_coefficient) for r in lines)
        remaining = sum(index.remaining(r) for r in lines)
        result.append(IncomingTranche(tranche, contract, lines, total, remaining))
    result.sort(key=lambda t: (norm_key(t.tranche.get(T.CONTRACT)), to_int(t.tranche.get(T.NUMBER)) or 0))
    return result


# ---------------------------------------------------------------- numbering
PATTERN_HELP = "{yyyy} = year, {yy} = year (2 digits), {mm} = month, {seq} or {seq:02d} = next free number"


def pattern_error(pattern: str | None) -> str | None:
    """Why a PoS number pattern cannot be used (None = it can)."""
    if not pattern or "{seq" not in pattern:
        return f"The PoS number pattern '{pattern or ''}' must contain {{seq}}, e.g. CZ{{yyyy}}{{mm}}{{seq:02d}}."
    try:
        pattern.format(yyyy=2026, yy="26", mm="01", seq=1)
    except (KeyError, IndexError, ValueError) as exc:
        return f"The PoS number pattern '{pattern}' cannot be used ({exc!r}). Allowed: {PATTERN_HELP}."
    return None


def next_pos_number(db: Database, pattern: str, when: datetime, reserved: set[str] | None = None) -> str:
    """Next PoS number for a pattern like 'CZ{yyyy}{mm}{seq:02d}'."""
    error = pattern_error(pattern)
    if error:
        raise TransferError(error)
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
    # answers marked "Remember": settings key -> new value, applied by the caller after saving
    remember: dict = field(default_factory=dict)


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


def resolve_counterparty(parties: CounterpartyList, name, settings: Settings) -> Party:
    party = parties.find(name) or Party(name=to_text(name) or "")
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
    answered; without it missing optional data only produce warnings. Three steps: check the
    request and find the parties, build the outgoing lines and ask, then change the data."""
    target, selections, warnings = _check_request(db, settings, selections, target_contract_number, target_tranche)
    sides = _sides(db, settings, parties, ask, target, source_tranche)
    previews = _previews(sides, selections, ask, settings, warnings)
    return _issue(db, settings, sides, source_tranche, target, target_tranche, selections, previews,
                  issue_date, decide, warnings)


@dataclass
class _Sides:
    """Issuing entity and recipient of a transfer, and answers to store after saving."""
    entity_code: str
    entities: dict                  # copy of Settings entities (changed by "Remember")
    pattern: str
    supplier: Party
    recipient: Party
    remember: dict

    @property
    def entry(self) -> dict:
        return self.entities[self.entity_code]


def _check_request(db: Database, settings: Settings, selections: list[Selection], target_contract_number,
                   target_tranche: dict | None) -> tuple[dict, list[Selection], list[str]]:
    for sel in selections:
        sel.hhv = max(sel.hhv or 0.0, 0.0)
    if sum(s.hhv for s in selections) <= EPS:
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
    index = TransferIndex(db, settings.default("hhv_lhv_coefficient"))
    for sel in selections:
        remaining = index.remaining(sel.line)
        if sel.hhv > remaining and sel.hhv - remaining < ROUNDING:
            sel.hhv = remaining        # the volume field shows 3 decimals; take the exact rest
        if sel.hhv > remaining + 1e-9:
            raise TransferError(
                f"{line_ref(sel.line)}: requested {fmt_number(sel.hhv)} MWh, available {fmt_number(remaining)} MWh.")
    return target, whole_pos(index, selections), warnings


def whole_pos(index: TransferIndex, selections: list[Selection]) -> list[Selection]:
    """A PoS (number + batch) is always transferred with all its lines: lines that were not selected
    are added with volume 0. A PoS with no volume at all is left out (no empty PoS is issued).
    Lines of each PoS are ordered by line number."""
    def same_pos(a: dict, b: dict) -> bool:
        return pos_key(a) == pos_key(b) and \
            all(norm_key(a.get(col)) == norm_key(b.get(col)) for col in (P.CONTRACT, P.TRANCHE))

    groups: dict[str, list[Selection]] = {}
    for sel in selections:
        groups.setdefault(pos_key(sel.line), []).append(sel)
    out: list[Selection] = []
    for group in groups.values():
        if sum(sel.hhv for sel in group) <= EPS:
            continue
        chosen = [sel.line for sel in group]
        for line in index.by_number.get(norm_key(group[0].line.get(P.NUMBER)), []):
            if same_pos(line, group[0].line) and all(line is not c for c in chosen):
                group.append(Selection(line, 0.0))
        group.sort(key=lambda sel: to_float(sel.line.get(P.LINE)) or 0.0)
        out += group
    return out


def _sides(db: Database, settings: Settings, parties: CounterpartyList, ask: Ask | None,
           target: dict, source_tranche: dict) -> _Sides:
    remember: dict = {}
    entities = {code: dict(cfg) for code, cfg in settings["entities"].items()}
    source_contract = register.find_contract(db, source_tranche.get(T.CONTRACT))
    try:
        entity_code, _ = resolve_entity_code(settings, target, source_contract)
    except TransferError as exc:
        codes = list(entities)
        if ask is None or not codes:
            raise
        answers, _ = missing.run(ask, "Own entity", [Question(
            "entity", "Issuing entity", missing.CHOICE, choices=codes, required=True,
            default=entity_code_for(settings, settings.get("default_entity")) or codes[0], note=str(exc))])
        entity_code = answers["entity"]
    entry = entities.setdefault(entity_code, {})
    pattern = entry.get("pos_number_pattern")
    if not pattern:
        if ask is None:
            raise TransferError(f"No PoS number pattern set for entity '{entity_code}' (Settings).")
        answers, remembered = missing.run(ask, "PoS number", [Question(
            "pattern", f"PoS number pattern of {entity_code}", default="CZ{yyyy}{mm}{seq:02d}",
            required=True, can_remember=True, note=PATTERN_HELP)])
        pattern = answers["pattern"]
        if "pattern" in remembered:
            entry["pos_number_pattern"] = pattern
            remember["entities"] = entities
    error = pattern_error(pattern)
    if error:
        raise TransferError(error)
    return _Sides(entity_code, entities, pattern, resolve_entity(settings, parties, entity_code),
                  resolve_counterparty(parties, target.get(C.COUNTERPARTY), settings), remember)


def _previews(sides: _Sides, selections: list[Selection], ask: Ask | None, settings: Settings,
              warnings: list[str]) -> list[dict]:
    """Outgoing lines as they will be issued; empty fields are asked for before anything is changed."""
    supplier, recipient = sides.supplier, sides.recipient
    previews = []
    for sel in selections:
        row = dict(sel.line)
        row.update({
            P.SUPPLIER: supplier.name or to_text(sides.entity_code),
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
    answers, remembered = missing.run(ask, "Missing information", questions)
    missing.apply_line_answers(previews, answers)
    first = previews[0]
    for column, key in ((P.SUPPLIER_ADDRESS, "address"), (P.CERTIFICATE, "certificate")):
        if column in remembered and first.get(column):
            sides.entry[key] = first.get(column)
            sides.remember["entities"] = sides.entities
    if P.RECIPIENT_ADDRESS in remembered and first.get(P.RECIPIENT):
        sides.remember["counterparty_info"] = missing.remember_party(
            settings, first.get(P.RECIPIENT), address=first.get(P.RECIPIENT_ADDRESS))
    if is_blank(first.get(P.CERTIFICATE)):
        warnings.append(f"No certificate number for {supplier.name or sides.entity_code}; "
                        "the PoS was issued without it.")
    if is_blank(first.get(P.RECIPIENT_ADDRESS)):
        warnings.append(f"No address for {first.get(P.RECIPIENT) or 'the recipient'}; the PoS was issued without it.")
    return previews


def _issue(db: Database, settings: Settings, sides: _Sides, source_tranche: dict, target: dict,
           target_tranche: dict | None, selections: list[Selection], previews: list[dict],
           issue_date: datetime, decide, warnings: list[str]) -> TransferResult:
    total = sum(s.hhv for s in selections)
    ci = register.weighted_ci((to_float(row.get(P.CI)), s.hhv) for row, s in zip(previews, selections))
    if ci is None:
        warnings.append("The selected lines have no CI; the tranche has no CI and no price.")
    if register.ci_out_of_range(target, ci):
        warnings.append(f"CI {ci} is outside the contract range "
                        f"{target.get(C.CI_MIN)} .. {target.get(C.CI_MAX)}.")
    month = register.tranche_month(source_tranche) or month_start(issue_date)

    # one outgoing PoS per incoming PoS (number + batch); numbers are taken before any data changes
    groups: dict[str, list[tuple[Selection, dict]]] = {}
    for sel, preview in zip(selections, previews):
        groups.setdefault(pos_key(sel.line), []).append((sel, preview))
    numbers: list[str] = []
    for _ in groups:
        numbers.append(next_pos_number(db, sides.pattern, issue_date, set(numbers)))

    first = previews[0]
    if target_tranche is not None:
        tranche, action = target_tranche, "extended"
        register.add_to_tranche(target, tranche, round(total, 3), ci, register.Pricing.from_settings(settings))
    else:
        tranche, action = register.insert_real_tranche(
            db, target, pricing=register.Pricing.from_settings(settings), month=month, volume=round(total, 3),
            ci=ci, delivery_date=issue_date,
            decide=decide, tolerance=register.Tolerance.from_settings(settings),
            entity_name=first.get(P.SUPPLIER) or None, counterparty_name=first.get(P.RECIPIENT) or None)
    register.link_tranches(source_tranche, tranche)

    coefficient_default = settings.default("hhv_lhv_coefficient")
    new_rows: list[dict] = []
    for number, group in zip(numbers, groups.values()):
        for line_no, (sel, preview) in enumerate(group, start=1):
            src = sel.line
            coefficient = to_float(src.get(P.COEFFICIENT)) or coefficient_default
            lhv = round(sel.hhv / coefficient, 3)
            row = dict(preview)
            row.update({
                P.NUMBER: number,
                P.BATCH: 1,                                  # outgoing PoS are sent one by one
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
    return TransferResult(numbers, tranche, action, new_rows, warnings, sides.remember)


def apply_remembered(settings: Settings, result: TransferResult) -> bool:
    """Store the answers marked "Remember" (after the transfer was saved). True when changed."""
    for key, value in result.remember.items():
        settings[key] = value
    return bool(result.remember)


# ------------------------------------------------------ tranche from PoS lines
@dataclass
class TrancheFromPos:
    contract: str
    month: datetime | None
    lines: list[dict]
    tranche: dict | None = None
    action: str = ""
    linked: list[str] = field(default_factory=list)     # tranches linked in Source / Destination
    unlinked: list[str] = field(default_factory=list)   # PoS lines of the other side without a tranche


def _line_month(line: dict) -> datetime | None:
    return month_start(line.get(P.DELIVERY_MONTH) or line.get(P.ISSUANCE))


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
        volumes = [(to_float(r.get(P.CI)), line_hhv(r, coefficient)) for r in group.lines]
        volume = round(sum(v for _, v in volumes), 3)
        ci = register.weighted_ci(volumes)
        issued = [r.get(P.ISSUANCE) for r in group.lines if r.get(P.ISSUANCE)]
        first = group.lines[0]
        supplier, recipient = to_text(first.get(P.SUPPLIER)), to_text(first.get(P.RECIPIENT))
        if register.direction(contract) == "out":
            entity_name, counterparty_name = supplier, recipient
        else:
            entity_name, counterparty_name = recipient, supplier
        tranche, action = register.insert_real_tranche(
            db, contract, pricing=register.Pricing.from_settings(settings), month=group.month, volume=volume, ci=ci,
            delivery_date=max(issued) if issued else None, decide=decide,
            tolerance=register.Tolerance.from_settings(settings),
            entity_name=entity_name, counterparty_name=counterparty_name)
        for line in group.lines:
            line[P.TRANCHE] = tranche.get(T.NUMBER)
        group.tranche, group.action = tranche, action
    # after all tranches exist (a selection can hold both sides): Source / Destination from the
    # Previous PoS / following lines of the certificates
    index = TransferIndex(db, coefficient)
    for group in groups:
        for line in group.lines:
            for other, is_source in [(s, True) for s in index.sources(line)] + \
                                    [(f, False) for f in index.followers(line)]:
                tranche = register.find_tranche(db, other.get(P.CONTRACT), other.get(P.TRANCHE))
                if tranche is None:
                    if line_ref(other) not in group.unlinked:
                        group.unlinked.append(line_ref(other))
                    continue
                if tranche is group.tranche:
                    continue
                if is_source:
                    register.link_tranches(tranche, group.tranche)
                else:
                    register.link_tranches(group.tranche, tranche)
                if register.tranche_ref(tranche) not in group.linked:
                    group.linked.append(register.tranche_ref(tranche))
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
    if pairs and all(sn is not None and sn > 0 for _, sn in pairs):
        return register.weighted_ci(pairs, None)
    return register.weighted_ci([(ci, 1.0) for ci, _ in pairs], None)


def tranche_ci(lines: list[dict], coefficient: float) -> float | None:
    """CI of a tranche: CI of each PoS (by Sn) weighted by the PoS volume in the tranche."""
    return register.weighted_ci([(pos_ci(group), sum(line_hhv(r, coefficient) for r in group))
                                 for group in by_pos(lines).values()])


def _reprice(db: Database, contract: dict | None, tranche: dict, coefficient: float,
             pricing: register.Pricing) -> list[dict]:
    """CI (from the remaining PoS lines), price and value of a tranche; returns the lines."""
    lines = register.pos_lines_of_tranche(db, tranche.get(T.CONTRACT), tranche.get(T.NUMBER))
    ci = tranche_ci(lines, coefficient)
    if ci is not None:
        tranche[T.CI] = ci
    price = register.unit_price(contract, tranche.get(T.CI), pricing) if contract else None
    if price is not None:
        tranche[T.UNIT_PRICE] = price
    register.update_tranche_value(tranche)
    return lines


def recalculate_tranche(db: Database, settings: Settings, tranche: dict) -> tuple[float | None, float]:
    """Quantity (HHV of its PoS lines), CI, price and value of a tranche after a PoS line was edited
    by hand. Linked tranches (Source / Destination) are not changed. Returns (old, new) quantity."""
    contract = register.find_contract(db, tranche.get(T.CONTRACT))
    coefficient = settings.default("hhv_lhv_coefficient")
    lines = register.pos_lines_of_tranche(db, tranche.get(T.CONTRACT), tranche.get(T.NUMBER))
    old = to_float(tranche.get(T.QUANTITY))
    tranche[T.QUANTITY] = round(sum(line_hhv(r, coefficient) for r in lines), 3)
    _reprice(db, contract, tranche, coefficient, register.Pricing.from_settings(settings))
    return old, tranche[T.QUANTITY]


def remove_from_tranche(db: Database, settings: Settings, tranche: dict, lines: list[dict]) -> RemoveResult:
    """Take PoS lines out of a tranche. A PoS is never split:

    Sales tranche: when all lines of a PoS are chosen (or the other lines already have zero
    quantity), the PoS is deleted as a whole. When only some lines of a multi-line PoS are chosen,
    these lines stay in the PoS with zero quantity (Sn, emissions and CI of the PoS do not change).
    Either way the incoming lines they came from get the volume back; Following PoS loses the
    number only when the PoS no longer exists, and Source/Destination links without remaining
    lines are removed.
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
    chosen_ids = {id(r) for r in chosen}
    chosen_numbers = {pos_key(c) for c in chosen}
    others = {k: [r for r in g if id(r) not in chosen_ids] for k, g in
              by_pos(register.pos_lines_of_tranche(db, tranche.get(T.CONTRACT), number)).items()
              if k in chosen_numbers}
    partial = {k for k, rest in others.items() if rest}
    index = TransferIndex(db, coefficient)
    gone_numbers: list[str] = []
    returned: list[str] = []
    zeroed = 0
    if outgoing:
        # lines left from an earlier removal have zero quantity: when only those would stay,
        # the PoS ends as a whole
        for group_key in list(partial):
            if all(line_hhv(r, coefficient) <= EPS for r in others[group_key]):
                partial.discard(group_key)
                chosen += others[group_key]
        delete = [r for r in chosen if pos_key(r) not in partial]
        for line in chosen:
            if pos_key(line) in partial:
                for column in QUANTITY_COLUMNS:
                    if column in line or column in db.pos.headers:
                        line[column] = 0
                zeroed += 1
        delete_ids = {id(r) for r in delete}
        db.pos.rows = [r for r in db.pos.rows if id(r) not in delete_ids]
        left = by_pos_number(db.pos.rows)
        for line in chosen:
            pos_number = to_text(line.get(P.NUMBER)) or ""
            exists = norm_key(pos_number) in left
            # sources still named by the lines left in the PoS (<PoS>#<line> or an older PoS number only)
            still = {id(s) for r in left.get(norm_key(pos_number), []) for s in index.sources(r)}
            for source in index.sources(line):
                if id(source) not in still:
                    source[P.FOLLOWING] = join_refs([x for x in split_refs(source.get(P.FOLLOWING))
                                                     if norm_key(x) != norm_key(pos_number)])
                src_tranche = register.find_tranche(db, source.get(P.CONTRACT), source.get(P.TRANCHE))
                if src_tranche is not None and register.tranche_ref(src_tranche) not in returned:
                    returned.append(register.tranche_ref(src_tranche))
            if not exists and pos_number not in gone_numbers:
                gone_numbers.append(pos_number)
        removed = len(delete)
    else:
        if partial:
            names = sorted({pos_label(r) for r in chosen if pos_key(r) in partial})
            raise TransferError("A PoS cannot be split. Select all lines of PoS " + ", ".join(names) + ".")
        moved = [line_ref(r) for r in chosen if index.transferred(r) > EPS]
        if moved:
            raise TransferError("These lines were already transferred and cannot leave the tranche: "
                                + ", ".join(moved))
        for line in chosen:
            line[P.TRANCHE] = None
        removed = len(chosen)

    tranche[T.QUANTITY] = round(max((to_float(tranche.get(T.QUANTITY)) or 0.0) - volume, 0.0), 3)
    remaining = _reprice(db, contract, tranche, coefficient, register.Pricing.from_settings(settings))
    if outgoing:
        # links to source tranches that no longer supply any line of this tranche
        still_sources = {norm_key(register.tranche_ref({T.CONTRACT: s.get(P.CONTRACT), T.NUMBER: s.get(P.TRANCHE)}))
                         for line in remaining for s in index.sources(line)}
        mine = register.tranche_ref(tranche)
        for ref in split_refs(tranche.get(T.SOURCE)):
            if norm_key(ref) in still_sources:
                continue
            register.remove_link(tranche, T.SOURCE, ref)
            src = register.find_tranche(db, *register.parse_tranche_ref(ref))
            if src is not None:
                register.remove_link(src, T.DESTINATION, mine)
    return RemoveResult(removed, round(volume, 3), gone_numbers, returned, not remaining, zeroed)


# ------------------------------------------------------- changing line quantities
@dataclass
class QuantityChange:
    line: dict
    hhv: float                        # new HHV of the line


def available_for(db: Database, settings: Settings, line: dict, index: TransferIndex | None = None) -> float:
    """How much the line of an issued PoS can grow: the free volume of its source line."""
    index = index or TransferIndex(db, settings.default("hhv_lhv_coefficient"))
    sources = index.sources(line)
    return index.remaining(sources[0]) if len(sources) == 1 else 0.0


def set_line_quantities(db: Database, settings: Settings, tranche: dict,
                        changes: list[QuantityChange]) -> RemoveResult:
    """Change HHV of lines of issued PoS in a sales tranche (return part of the volume to the
    source, or take more from it). Sn, emissions and CI stay. Lines set to 0 stay in the PoS;
    a PoS with no line with quantity left ends as a whole (remove_from_tranche).
    Everything is checked first: the net change per source line must fit its free volume."""
    contract = register.find_contract(db, tranche.get(T.CONTRACT))
    if register.direction(contract) != "out":
        raise TransferError("Quantities of incoming PoS lines cannot be changed here.")
    coefficient_default = settings.default("hhv_lhv_coefficient")
    key, number = norm_key(tranche.get(T.CONTRACT)), to_int(tranche.get(T.NUMBER))
    index = TransferIndex(db, coefficient_default)
    planned = []                                  # (line, old, new)
    per_source: dict[int, tuple[dict, float]] = {}
    for change in changes:
        line = change.line
        if norm_key(line.get(P.CONTRACT)) != key or to_int(line.get(P.TRANCHE)) != number:
            raise TransferError(f"{line_ref(line)} does not belong to this tranche.")
        old = line_hhv(line, coefficient_default)
        new = max(round(change.hhv, 3), 0.0)
        if abs(new - old) <= EPS:
            continue
        planned.append((line, old, new))
        sources = index.sources(line)
        if new > old and len(sources) != 1:
            raise TransferError(f"{line_ref(line)}: the source line is not known, the quantity cannot grow.")
        if sources:
            source, total = per_source.get(id(sources[0]), (sources[0], 0.0))
            per_source[id(sources[0])] = (source, total + new - old)
    for source, more in per_source.values():
        free = index.remaining(source)
        if more > free + ROUNDING:
            raise TransferError(f"{line_ref(source)}: {fmt_number(more)} MWh more requested, "
                                f"{fmt_number(free)} MWh free in the source line.")
    delta, returned = 0.0, []
    for line, old, new in planned:
        coefficient = to_float(line.get(P.COEFFICIENT)) or coefficient_default
        lhv = round(new / coefficient, 3)
        line[P.HHV], line[P.LHV], line[P.MJ] = new, lhv, round(lhv * 3600, 3)
        delta += new - old
        for source in index.sources(line):
            src = register.find_tranche(db, source.get(P.CONTRACT), source.get(P.TRANCHE))
            if src is not None and register.tranche_ref(src) not in returned:
                returned.append(register.tranche_ref(src))
    tranche[T.QUANTITY] = round(max((to_float(tranche.get(T.QUANTITY)) or 0.0) + delta, 0.0), 3)
    # a PoS whose lines are all zero now ends as a whole
    lines = register.pos_lines_of_tranche(db, tranche.get(T.CONTRACT), number)
    empty = [r for g in by_pos(lines).values()
             if all(line_hhv(r, coefficient_default) <= EPS for r in g) for r in g]
    gone = remove_from_tranche(db, settings, tranche, empty).pos_numbers if empty else []
    remaining = _reprice(db, contract, tranche, coefficient_default, register.Pricing.from_settings(settings))
    return RemoveResult(len(empty), round(-delta, 3), gone, returned, not remaining,
                        sum(1 for c in changes if c.hhv <= EPS))
