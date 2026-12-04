"""Business rules around contracts and tranches."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from ..schema import BUY, NO, SELL, YES, C, P, T
from ..store import Database
from ..util import norm_key, to_float, to_int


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
            for row in preliminary:
                row[T.NUMBER] = (to_int(row.get(T.NUMBER)) or 0) + 1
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

