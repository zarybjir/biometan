"""Business rules around contracts and tranches."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from ..schema import BUY, NO, SELL, YES, C, P, T
from ..store import Database
from ..util import join_refs, norm_key, split_refs, to_float, to_int, to_text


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


def contract_direction(db: Database, number) -> str | None:
    return direction(find_contract(db, number))


def unit_price(contract: dict | None, ci) -> float | None:
    """Price_Base + (CI_Base - CI) * Price_Step; lower CI means a higher price."""
    if not contract:
        return None
    base = to_float(contract.get(C.PRICE_BASE))
    if base is None:
        return None
    ci_value = to_float(ci)
    ci_base = to_float(contract.get(C.CI_BASE))
    step = to_float(contract.get(C.PRICE_STEP)) or 0.0
    if ci_value is None or ci_base is None:
        return round(base, 2)
    return round(base + (ci_base - ci_value) * step, 2)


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


def link_tranches(source: dict, destination: dict) -> None:
    """Source tranche (purchase) -> destination tranche (sale) in the Source/Destination columns."""
    add_link(destination, T.SOURCE, tranche_ref(source))
    add_link(source, T.DESTINATION, tranche_ref(destination))


def linked_tranches(db: Database, row: dict, column: str) -> list[dict]:
    out = []
    for ref in split_refs(row.get(column)):
        contract, number = parse_tranche_ref(ref)
        found = find_tranche(db, contract, number)
        if found is not None:
            out.append(found)
    return out


def rename_contract_refs(db: Database, old, new) -> int:
    """Contract number changed: update Source/Destination references; returns changed cells."""
    old_key, changed = norm_key(old), 0
    for row in db.tranches.rows:
        for column in (T.SOURCE, T.DESTINATION):
            refs = split_refs(row.get(column))
            renamed = [f"{to_text(new)}#{n}" if norm_key(c) == old_key else r
                       for r, (c, n) in ((r, parse_tranche_ref(r)) for r in refs)]
            if renamed != refs:
                row[column] = join_refs(renamed)
                changed += 1
    return changed


def rename_tranche(db: Database, old_contract, old_number, new_contract, new_number) -> int:
    """A tranche got another contract or number: move its PoS lines and the Source/Destination
    references with it, so the link (contract + tranche number) is kept. Returns moved PoS lines."""
    old_c, old_n = norm_key(old_contract), to_int(old_number)
    if old_c == norm_key(new_contract) and old_n == to_int(new_number):
        return 0
    lines = pos_lines_of_tranche(db, old_contract, old_number)
    for line in lines:
        line[P.CONTRACT] = new_contract
        line[P.TRANCHE] = new_number
    new_ref = f"{to_text(new_contract)}#{to_int(new_number)}"
    for row in db.tranches.rows:
        for column in (T.SOURCE, T.DESTINATION):
            refs = split_refs(row.get(column))
            moved = [new_ref if (norm_key(c), n) == (old_c, old_n) else r
                     for r, (c, n) in ((r, parse_tranche_ref(r)) for r in refs)]
            if moved != refs:
                row[column] = join_refs(moved)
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
    from ..util import add_months, to_datetime
    start, end = to_datetime(contract.get(C.START)), to_datetime(contract.get(C.END))
    first = datetime(month.year, month.month, 1)
    after = add_months(first, 1)
    if start is not None and start >= after:
        return False
    if end is not None:
        # gas day: an end at 06:00 (or midnight) on the 1st belongs to the previous day
        from datetime import time, timedelta
        last_day = (end - timedelta(hours=6, seconds=1)).date() if end.time() <= time(6) else end.date()
        if end.time() == time(0) and end.day != 1:
            last_day = end.date()            # plain date: inclusive
        if last_day < first.date():
            return False
    return True


def position_text(contract: dict | None) -> str | None:
    side = direction(contract)
    return BUY if side == "in" else SELL if side == "out" else None


def add_to_tranche(contract: dict, tranche: dict, volume: float, ci: float | None) -> None:
    """Add volume to an existing tranche: CI volume-weighted, price from the contract."""
    old_qty = to_float(tranche.get(T.QUANTITY)) or 0.0
    old_ci = to_float(tranche.get(T.CI))
    new_qty = round(old_qty + (volume or 0.0), 3)
    if ci is None:
        new_ci = old_ci
    elif old_ci is None or old_qty <= 0:
        new_ci = ci
    else:
        new_ci = round((old_ci * old_qty + ci * volume) / new_qty, 2)
    tranche[T.QUANTITY] = new_qty
    tranche[T.CI] = new_ci
    price = unit_price(contract, new_ci)
    if price is not None:
        tranche[T.UNIT_PRICE] = price
    if not tranche.get(T.POSITION):
        tranche[T.POSITION] = position_text(contract)
    update_tranche_value(tranche)


def tranche_month(row: dict) -> datetime | None:
    month = row.get(T.DELIVERY_MONTH) or row.get(T.DELIVERY_DATE)
    return datetime(month.year, month.month, 1) if month else None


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
                  preliminary: bool, delivery_date=None, entity_name=None,
                  counterparty_name=None) -> dict:
    row = db.tranches.new_row()
    supplier, recipient = parties_of(contract, entity_name, counterparty_name)
    price = unit_price(contract, ci)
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
        T.VALUE: round(volume * price, 2) if volume is not None and price is not None else None,
        T.PRELIMINARY: YES if preliminary else NO,
        T.POSITION: position_text(contract),
    })
    return row


def save_preliminary_plan(db: Database, contract_number, plan: list[PlanRow]) -> list[dict]:
    """Replace all preliminary tranches of a contract by the given plan.

    Preliminary tranches are numbered after the last real tranche of the contract.
    """
    contract = find_contract(db, contract_number)
    if contract is None:
        raise ValueError(f"Contract {contract_number} not found.")
    key = norm_key(contract_number)
    db.tranches.rows = [r for r in db.tranches.rows
                        if not (norm_key(r.get(T.CONTRACT)) == key and is_preliminary(r))]
    real = [to_int(r.get(T.NUMBER)) or 0 for r in tranches_of(db, contract_number)]
    number = max(real, default=0)
    created = []
    for item in sorted(plan, key=lambda p: p.month):
        number += 1
        row = build_tranche(db, contract, number, month=item.month, volume=item.volume,
                            ci=item.ci, preliminary=True)
        db.tranches.rows.append(row)
        created.append(row)
    return created


# decide(preliminary_row, new_volume) -> True = replace the preliminary tranche,
# False = keep it and insert the real tranche before it
ReplaceDecision = Callable[[dict, float], bool]


def insert_real_tranche(db: Database, contract: dict, *, month, volume, ci, delivery_date=None,
                        decide: ReplaceDecision | None = None, tolerance: float = 0.001,
                        entity_name=None, counterparty_name=None,
                        extra: dict | None = None) -> tuple[dict, str]:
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
        same_volume = abs(planned - (volume or 0.0)) <= tolerance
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
                        preliminary=False, delivery_date=delivery_date,
                        entity_name=entity_name, counterparty_name=counterparty_name)
    if extra:
        row.update(extra)
    db.tranches.rows.append(row)
    return row, action


def update_tranche_value(row: dict) -> None:
    qty, price = to_float(row.get(T.QUANTITY)), to_float(row.get(T.UNIT_PRICE))
    row[T.VALUE] = round(qty * price, 2) if qty is not None and price is not None else None

