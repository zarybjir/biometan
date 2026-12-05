"""Business rules around contracts and tranches."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Callable

from ..schema import BUY, NO, SELL, YES, C, P, T
from ..sheet import tranche_value
from ..store import Database
from ..util import (
    add_months, join_refs, month_start, norm_key, round_half_up, split_refs, to_datetime, to_float, to_int, to_text,
)


# ---------------------------------------------------------------- contracts
def find_contract(db: Database, number) -> dict | None:
    key = norm_key(number)
    for row in db.contracts.rows:
        if norm_key(row.get(C.NUMBER)) == key:
            return row
    return None


def direction(contract: dict | None) -> str | None:
    """'in' for purchase contracts, 'out' for sales contracts."""
    if not contract:
        return None
    position = norm_key(contract.get(C.POSITION))
    if position == norm_key(BUY):
        return "in"
    if position == norm_key(SELL):
        return "out"
    return None


@dataclass(frozen=True)
class Pricing:
    """Rounding of the price calculation (Settings > Prices)."""
    ci_decimals: int = 1            # weighted CI used for the price
    slider_decimals: int = 1        # slider = (CI_Base - CI) x Price_Step [EUR/MWh]
    price_decimals: int = 2         # unit price

    @classmethod
    def from_settings(cls, settings) -> "Pricing":
        cfg = settings.get("pricing") or {}
        return cls(*(int(cfg.get(key, default)) for key, default in
                     (("ci_decimals", 1), ("slider_decimals", 1), ("price_decimals", 2))))


def unit_price(contract: dict | None, ci, pricing: Pricing) -> float | None:
    """Price_Base + slider, slider = (CI_Base - CI) * Price_Step; lower CI means a higher price.
    CI, slider and price are rounded as set in ``pricing``."""
    if not contract:
        return None
    base = to_float(contract.get(C.PRICE_BASE))
    if base is None:
        return None
    ci_value = to_float(ci)
    ci_base = to_float(contract.get(C.CI_BASE))
    step = to_float(contract.get(C.PRICE_STEP)) or 0.0
    if ci_value is None or ci_base is None:
        return round_half_up(base, pricing.price_decimals)
    slider = round_half_up((ci_base - round_half_up(ci_value, pricing.ci_decimals)) * step, pricing.slider_decimals)
    return round_half_up(base + slider, pricing.price_decimals)


def weighted_ci(pairs, digits: int | None = 2) -> float | None:
    """Average of (CI, weight) pairs weighted by the weight; pairs without CI or weight are skipped."""
    known = [(ci, w) for ci, w in pairs if ci is not None and w]
    total = sum(w for _, w in known)
    if not known or not total:
        return None
    value = sum(ci * w for ci, w in known) / total
    return round_half_up(value, digits) if digits is not None else value


def ci_out_of_range(contract: dict | None, ci) -> bool:
    value = to_float(ci)
    if not contract or value is None:
        return False
    low, high = to_float(contract.get(C.CI_MIN)), to_float(contract.get(C.CI_MAX))
    return (low is not None and value < low) or (high is not None and value > high)


def parties_of(contract: dict, entity_name: str | None = None,
               counterparty_name: str | None = None) -> tuple[str | None, str | None]:
    """(supplier, recipient) of the deal from the contract position."""
    entity = entity_name or contract.get(C.ENTITY)
    counterparty = counterparty_name or contract.get(C.COUNTERPARTY)
    if direction(contract) == "out":
        return entity, counterparty
    return counterparty, entity


# ----------------------------------------------------------------- tranches
def is_preliminary(row: dict) -> bool:
    return norm_key(row.get(T.PRELIMINARY)) == YES


def tranches_of(db: Database, contract_number, preliminary: bool | None = None) -> list[dict]:
    key = norm_key(contract_number)
    rows = [r for r in db.tranches.rows if norm_key(r.get(T.CONTRACT)) == key]
    if preliminary is not None:
        rows = [r for r in rows if is_preliminary(r) == preliminary]
    return sorted(rows, key=lambda r: to_int(r.get(T.NUMBER)) or 0)


def find_tranche(db: Database, contract_number, number) -> dict | None:
    wanted = to_int(number)
    for row in tranches_of(db, contract_number):
        if to_int(row.get(T.NUMBER)) == wanted:
            return row
    return None


def tranche_ref(row: dict) -> str:
    """Reference of a tranche in Source / Destination: <contract>#<tranche number>."""
    return f"{to_text(row.get(T.CONTRACT)) or ''}#{to_int(row.get(T.NUMBER)) or ''}"


def parse_tranche_ref(ref: str) -> tuple[str, int | None]:
    contract, _, number = (ref or "").rpartition("#")
    return contract.strip(), to_int(number)


def add_link(row: dict, column: str, ref: str) -> None:
    row[column] = join_refs(split_refs(row.get(column)) + [ref])


def remove_link(row: dict, column: str, ref: str) -> None:
    row[column] = join_refs([r for r in split_refs(row.get(column)) if norm_key(r) != norm_key(ref)])


def unlink_tranche(db: Database, tranche: dict) -> None:
    """A tranche is deleted: references to it in Source/Destination of other tranches go too."""
    ref = norm_key(tranche_ref(tranche))
    for row in db.tranches.rows:
        for column in (T.SOURCE, T.DESTINATION):
            if any(norm_key(r) == ref for r in split_refs(row.get(column))):
                remove_link(row, column, tranche_ref(tranche))


def sync_links(db: Database, ref: str, column: str, old, new) -> None:
    """Source or Destination of tranche ``ref`` changed by hand: the tranches added get the reverse
    link (Destination resp. Source), the tranches taken out lose it."""
    reverse = T.DESTINATION if column == T.SOURCE else T.SOURCE
    old_refs, new_refs = split_refs(old), split_refs(new)
    old_keys, new_keys = {norm_key(r) for r in old_refs}, {norm_key(r) for r in new_refs}
    for other in new_refs:
        if norm_key(other) not in old_keys and (tranche := find_tranche(db, *parse_tranche_ref(other))):
            add_link(tranche, reverse, ref)
    for other in old_refs:
        if norm_key(other) not in new_keys and (tranche := find_tranche(db, *parse_tranche_ref(other))):
            remove_link(tranche, reverse, ref)


def link_tranches(source: dict, destination: dict) -> None:
    """Source tranche (purchase) -> destination tranche (sale) in the Source/Destination columns."""
    add_link(destination, T.SOURCE, tranche_ref(source))
    add_link(source, T.DESTINATION, tranche_ref(destination))


def _rewrite_refs(db: Database, new_ref: Callable[[str, int | None], str | None]) -> int:
    """Rewrite Source/Destination references: new_ref(contract key, number) -> new reference or None
    (keep). Returns changed cells."""
    changed = 0
    for row in db.tranches.rows:
        for column in (T.SOURCE, T.DESTINATION):
            refs = split_refs(row.get(column))
            moved = []
            for ref in refs:
                contract, number = parse_tranche_ref(ref)
                moved.append(new_ref(norm_key(contract), number) or ref)
            if moved != refs:
                row[column] = join_refs(moved)
                changed += 1
    return changed


def rename_contract_refs(db: Database, old, new) -> int:
    """Contract number changed: update Source/Destination references; returns changed cells."""
    old_key = norm_key(old)
    return _rewrite_refs(db, lambda c, n: tranche_ref({T.CONTRACT: new, T.NUMBER: n}) if c == old_key else None)


def rename_tranche_refs(db: Database, old_contract, old_number, new_contract, new_number) -> int:
    """A tranche got another contract or number: Source/Destination references to it follow."""
    old = (norm_key(old_contract), to_int(old_number))
    if old == (norm_key(new_contract), to_int(new_number)):
        return 0
    ref = tranche_ref({T.CONTRACT: new_contract, T.NUMBER: new_number})
    return _rewrite_refs(db, lambda c, n: ref if (c, n) == old else None)


def rename_tranche(db: Database, old_contract, old_number, new_contract, new_number) -> int:
    """A tranche got another contract or number: move its PoS lines and the Source/Destination
    references with it, so the link (contract + tranche number) is kept. Returns moved PoS lines."""
    old = (norm_key(old_contract), to_int(old_number))
    if old == (norm_key(new_contract), to_int(new_number)):
        return 0
    lines = pos_lines_of_tranche(db, old_contract, old_number)
    for line in lines:
        line[P.CONTRACT] = new_contract
        line[P.TRANCHE] = new_number
    rename_tranche_refs(db, old_contract, old_number, new_contract, new_number)
    return len(lines)


def rename_contract_pos(db: Database, old, new) -> int:
    """Contract number changed: Contract_Number of its PoS lines. Returns changed lines."""
    old_key, changed = norm_key(old), 0
    for line in db.pos.rows:
        if norm_key(line.get(P.CONTRACT)) == old_key:
            line[P.CONTRACT] = new
            changed += 1
    return changed


def contract_valid(contract: dict, month: datetime) -> bool:
    """Is the contract valid in the delivery month (Start_Date .. End_Date overlaps the month)?
    A missing date does not limit the validity."""
    start, end = to_datetime(contract.get(C.START)), to_datetime(contract.get(C.END))
    first = month_start(month)
    after = add_months(first, 1)
    if start is not None and start >= after:
        return False
    if end is not None:
        # gas day: an end at 06:00 (or midnight) on the 1st belongs to the previous day
        last_day = (end - timedelta(hours=6, seconds=1)).date() if end.time() <= time(6) else end.date()
        if end.time() == time(0) and end.day != 1:
            last_day = end.date()            # plain date: inclusive
        if last_day < first.date():
            return False
    return True


def position_text(contract: dict | None) -> str | None:
    side = direction(contract)
    return BUY if side == "in" else SELL if side == "out" else None


def add_to_tranche(contract: dict, tranche: dict, volume: float, ci: float | None, pricing: Pricing) -> None:
    """Add volume to an existing tranche: CI volume-weighted, price from the contract."""
    old_qty = to_float(tranche.get(T.QUANTITY)) or 0.0
    old_ci = to_float(tranche.get(T.CI))
    new_qty = round(old_qty + (volume or 0.0), 3)
    new_ci = old_ci if ci is None else weighted_ci([(old_ci, max(old_qty, 0.0)), (ci, volume)])
    tranche[T.QUANTITY] = new_qty
    tranche[T.CI] = new_ci
    price = unit_price(contract, new_ci, pricing)
    if price is not None:
        tranche[T.UNIT_PRICE] = price
    if not tranche.get(T.POSITION):
        tranche[T.POSITION] = position_text(contract)
    update_tranche_value(tranche)


def tranche_month(row: dict) -> datetime | None:
    return month_start(row.get(T.DELIVERY_MONTH) or row.get(T.DELIVERY_DATE))


def pos_lines_of_tranche(db: Database, contract_number, number) -> list[dict]:
    key, wanted = norm_key(contract_number), to_int(number)
    return [r for r in db.pos.rows
            if norm_key(r.get(P.CONTRACT)) == key and to_int(r.get(P.TRANCHE)) == wanted]


@dataclass
class PlanRow:
    month: datetime
    volume: float
    ci: float | None


def build_tranche(db: Database, contract: dict, number: int, *, month, volume, ci,
                  preliminary: bool, pricing: Pricing, delivery_date=None, entity_name=None,
                  counterparty_name=None) -> dict:
    row = db.tranches.new_row()
    supplier, recipient = parties_of(contract, entity_name, counterparty_name)
    price = unit_price(contract, ci, pricing)
    row.update({
        T.ID: db.tranches.next_id(),
        T.CONTRACT: contract.get(C.NUMBER),
        T.NUMBER: number,
        T.DELIVERY_DATE: delivery_date,
        T.DELIVERY_MONTH: month,
        T.SUPPLIER: supplier,
        T.RECIPIENT: recipient,
        T.QUANTITY: volume,
        T.CI: ci,
        T.UNIT_PRICE: price,
        T.PRELIMINARY: YES if preliminary else NO,
        T.POSITION: position_text(contract),
    })
    update_tranche_value(row)
    return row


def save_preliminary_plan(db: Database, contract_number, plan: list[PlanRow], pricing: Pricing) -> list[dict]:
    """Make the preliminary tranches of a contract match the plan (sorted by month, numbered after
    the last real tranche). Existing preliminary tranches are updated in place (same month first),
    so their Id and other columns stay; only the surplus is added or removed. Returns the rows."""
    contract = find_contract(db, contract_number)
    if contract is None:
        raise ValueError(f"Contract {contract_number} not found.")
    existing = tranches_of(db, contract_number, preliminary=True)
    real = [to_int(r.get(T.NUMBER)) or 0 for r in tranches_of(db, contract_number) if not is_preliminary(r)]
    items = sorted(plan, key=lambda p: p.month)
    rows: list[dict | None] = [None] * len(items)
    free = list(existing)
    for i, item in enumerate(items):                  # same month first
        match = next((r for r in free if tranche_month(r) == month_start(item.month)), None)
        if match is not None:
            rows[i] = match
            free.remove(match)
    for i in range(len(items)):                       # then the rest in order
        if rows[i] is None and free:
            rows[i] = free.pop(0)
    removed = {id(r) for r in free}
    db.tranches.rows = [r for r in db.tranches.rows if id(r) not in removed]
    for i, row in enumerate(rows):                    # temporary numbers: no collisions while renumbering
        if row is not None:
            rename_tranche(db, contract_number, row.get(T.NUMBER), contract_number, -1 - i)
            row[T.NUMBER] = -1 - i
    number = max(real, default=0)
    out = []
    for i, (item, row) in enumerate(zip(items, rows)):
        number += 1
        if row is None:
            row = build_tranche(db, contract, number, month=item.month, volume=item.volume,
                                ci=item.ci, preliminary=True, pricing=pricing)
            db.tranches.rows.append(row)
        else:
            rename_tranche(db, contract_number, -1 - i, contract_number, number)
            row.update({T.NUMBER: number, T.DELIVERY_MONTH: item.month, T.QUANTITY: item.volume,
                        T.CI: item.ci, T.UNIT_PRICE: unit_price(contract, item.ci, pricing)})
            update_tranche_value(row)
        out.append(row)
    return out


@dataclass
class Tolerance:
    """Volume difference accepted between a preliminary and a real tranche without asking:
    up to ``mwh`` MWh or up to ``percent`` % of the planned volume (whichever is larger; 0 = not used)."""
    mwh: float = 0.001
    percent: float = 0.0

    @classmethod
    def from_settings(cls, settings) -> "Tolerance":
        return cls(float(settings.get("volume_tolerance", 0.001) or 0.0),
                   float(settings.get("volume_tolerance_pct", 0.0) or 0.0))

    def matches(self, planned: float, volume: float) -> bool:
        return abs(planned - volume) <= max(self.mwh, abs(planned) * self.percent / 100) + 1e-9


# decide(preliminary_row, new_volume) -> True = replace the preliminary tranche,
# False = keep it and insert the real tranche before it
ReplaceDecision = Callable[[dict, float], bool]


def insert_real_tranche(db: Database, contract: dict, *, month, volume, ci, pricing: Pricing, delivery_date=None,
                        decide: ReplaceDecision | None = None, tolerance: Tolerance | None = None,
                        entity_name=None, counterparty_name=None) -> tuple[dict, str]:
    """Add a real tranche under a contract, consuming preliminary tranches in order.

    Returns (tranche row, action) where action is 'replaced', 'inserted' or 'appended'.
    """
    number_key = contract.get(C.NUMBER)
    preliminary = tranches_of(db, number_key, preliminary=True)
    if not preliminary:
        number = max((to_int(r.get(T.NUMBER)) or 0 for r in tranches_of(db, number_key)), default=0) + 1
        action = "appended"
    else:
        first = preliminary[0]
        number = to_int(first.get(T.NUMBER))
        planned = to_float(first.get(T.QUANTITY)) or 0.0
        same_volume = (tolerance or Tolerance()).matches(planned, volume or 0.0)
        replace = True if same_volume or decide is None else bool(decide(first, volume))
        if replace:
            db.tranches.rows.remove(first)
            action = "replaced"
        else:
            for row in reversed(preliminary):        # from the end: numbers do not collide
                old = to_int(row.get(T.NUMBER)) or 0
                rename_tranche(db, number_key, old, number_key, old + 1)
                row[T.NUMBER] = old + 1
            action = "inserted"
    row = build_tranche(db, contract, number, month=month, volume=volume, ci=ci,
                        preliminary=False, pricing=pricing, delivery_date=delivery_date,
                        entity_name=entity_name, counterparty_name=counterparty_name)
    db.tranches.rows.append(row)
    return row, action


def update_tranche_value(row: dict) -> None:
    row[T.VALUE] = tranche_value(row)

