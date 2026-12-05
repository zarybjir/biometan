"""Overview metrics and prediction tables."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import pandas as pd

from ..schema import C, P, T
from ..store import Database
from ..util import month_start, norm_key, to_float
from . import register, transfer


def _contracts(db: Database) -> dict:
    return {norm_key(r.get(C.NUMBER)): r for r in db.contracts.rows}


def _tranche_frame(db: Database, contracts: dict) -> pd.DataFrame:
    records = []
    for row in db.tranches.rows:
        contract = contracts.get(norm_key(row.get(T.CONTRACT)))
        month = register.tranche_month(row)
        records.append({
            "month": pd.Timestamp(month) if month else pd.NaT,
            "contract": row.get(T.CONTRACT),
            "counterparty": contract.get(C.COUNTERPARTY) if contract else None,
            "entity": contract.get(C.ENTITY) if contract else None,
            "direction": register.direction(contract) or "unknown",
            "volume": to_float(row.get(T.QUANTITY)) or 0.0,
            "value": to_float(row.get(T.VALUE)) or 0.0,
            "preliminary": register.is_preliminary(row),
        })
    columns = ["month", "contract", "counterparty", "entity", "direction", "volume", "value", "preliminary"]
    frame = pd.DataFrame.from_records(records, columns=columns)
    # typed also when empty: frame[~frame["preliminary"]] must select rows
    return frame.astype({"preliminary": bool, "volume": float, "value": float})


def _in_range(frame: pd.DataFrame, start: datetime, end: datetime) -> pd.DataFrame:
    start_m = pd.Timestamp(start.year, start.month, 1)
    end_m = pd.Timestamp(end.year, end.month, 1)
    return frame[(frame["month"] >= start_m) & (frame["month"] <= end_m)]


def _months(start: datetime, end: datetime) -> pd.DatetimeIndex:
    return pd.date_range(pd.Timestamp(start.year, start.month, 1),
                         pd.Timestamp(end.year, end.month, 1), freq="MS")


@dataclass
class Overview:
    metrics: dict[str, float]
    monthly: pd.DataFrame


def overview(db: Database, start: datetime, end: datetime, include_preliminary: bool = False) -> Overview:
    contracts = _contracts(db)
    frame = _in_range(_tranche_frame(db, contracts), start, end)
    if not include_preliminary:
        frame = frame[~frame["preliminary"]]
    incoming, outgoing = frame[frame["direction"] == "in"], frame[frame["direction"] == "out"]

    pos_records = []
    for row in db.pos.rows:
        month = month_start(row.get(P.DELIVERY_MONTH))
        pos_records.append({
            "month": pd.Timestamp(month) if month else pd.NaT,
            "number": transfer.pos_key(row),
            "direction": register.direction(contracts.get(norm_key(row.get(P.CONTRACT)))) or "unknown",
        })
    pos = _in_range(pd.DataFrame.from_records(pos_records, columns=["month", "number", "direction"]), start, end)

    metrics = {
        "Incoming volume [MWh]": incoming["volume"].sum(),
        "Outgoing volume [MWh]": outgoing["volume"].sum(),
        "Incoming invoicing [EUR]": incoming["value"].sum(),
        "Outgoing invoicing [EUR]": outgoing["value"].sum(),
        "Margin [EUR]": outgoing["value"].sum() - incoming["value"].sum(),
        "PoS received": pos[pos["direction"] == "in"]["number"].nunique(),
        "PoS issued": pos[pos["direction"] == "out"]["number"].nunique(),
        "Tranches in": len(incoming),
        "Tranches out": len(outgoing),
        "Contracts with deliveries": frame["contract"].map(norm_key).nunique(),
        "Contracts total": len(contracts),
    }

    months = _months(start, end)
    monthly = pd.DataFrame(index=months)
    monthly["In [MWh]"] = incoming.groupby("month")["volume"].sum()
    monthly["Out [MWh]"] = outgoing.groupby("month")["volume"].sum()
    monthly["In [EUR]"] = incoming.groupby("month")["value"].sum()
    monthly["Out [EUR]"] = outgoing.groupby("month")["value"].sum()
    monthly["PoS in"] = pos[pos["direction"] == "in"].groupby("month")["number"].nunique()
    monthly["PoS out"] = pos[pos["direction"] == "out"].groupby("month")["number"].nunique()
    monthly = monthly.fillna(0)
    monthly.index.name = "Month"
    return Overview(metrics, monthly.reset_index())


DIRECTION_LABELS = {"in": "In", "out": "Out", "unknown": "?"}


def deliveries_by_contract(db: Database, start: datetime, end: datetime, direction: str = "all",
                           include_preliminary: bool = False, measure: str = "volume") -> pd.DataFrame:
    """Contracts in rows, months (by delivery month of the tranches) in columns, ``measure`` = "volume"
    [MWh] or "value" [EUR]. ``direction``: "in", "out" or "all". Last column Total; total rows at the
    end (Total, or Total in / Total out for all directions)."""
    frame = _in_range(_tranche_frame(db, _contracts(db)), start, end)
    if not include_preliminary:
        frame = frame[~frame["preliminary"]]
    if direction in ("in", "out"):
        frame = frame[frame["direction"] == direction]
    months = _months(start, end)
    labels = [m.strftime("%m/%Y") for m in months]
    keys = ["Contract", "Counterparty", "Direction"]
    frame = frame.assign(Contract=frame["contract"].map(lambda v: "" if v is None else str(v)),
                         Counterparty=frame["counterparty"].map(lambda v: "" if v is None else str(v)),
                         Direction=frame["direction"].map(lambda v: DIRECTION_LABELS.get(v, v)),
                         Month=frame["month"].map(lambda m: m.strftime("%m/%Y")))
    table = frame.pivot_table(index=keys, columns="Month", values=measure, aggfunc="sum", fill_value=0.0)
    table = table.reindex(columns=labels, fill_value=0.0).astype(float)
    table["Total"] = table.sum(axis=1)
    table = table.reset_index()
    order = {"In": 0, "Out": 1}
    table = table.sort_values(["Direction", "Contract"], key=lambda s: s.map(lambda v: order.get(v, 2))
                              if s.name == "Direction" else s.str.casefold()).reset_index(drop=True)
    numbers = labels + ["Total"]
    totals = []
    groups = [("In", "Total in"), ("Out", "Total out")] if direction == "all" else [(None, "Total")]
    for value, label in groups:
        part = table if value is None else table[table["Direction"] == value]
        totals.append({"Contract": label, "Counterparty": "", "Direction": "",
                       **{c: float(part[c].sum()) for c in numbers}})
    table = pd.concat([table, pd.DataFrame(totals, columns=keys + numbers)], ignore_index=True)
    if direction != "all":
        table = table.drop(columns="Direction")
    return table


def prediction(db: Database, start: datetime, end: datetime, per_contract: bool = False,
               include_real: bool = True) -> pd.DataFrame:
    """Planned deliveries per month (preliminary and optionally real tranches)."""
    frame = _in_range(_tranche_frame(db, _contracts(db)), start, end)
    if not include_real:
        frame = frame[frame["preliminary"]]
    frame = frame.assign(
        in_volume=frame["volume"].where(frame["direction"] == "in", 0.0),
        out_volume=frame["volume"].where(frame["direction"] == "out", 0.0),
        in_value=frame["value"].where(frame["direction"] == "in", 0.0),
        out_value=frame["value"].where(frame["direction"] == "out", 0.0),
    )
    keys = ["month", "contract", "counterparty", "direction"] if per_contract else ["month"]
    grouped = frame.groupby(keys, dropna=False)[["in_volume", "out_volume", "in_value", "out_value"]].sum()
    grouped = grouped.reset_index()
    if not per_contract:
        grouped = pd.DataFrame({"month": _months(start, end)}).merge(grouped, on="month", how="left").fillna(0)
    grouped["net_value"] = grouped["out_value"] - grouped["in_value"]
    grouped = grouped.rename(columns={
        "month": "Month", "contract": "Contract", "counterparty": "Counterparty", "direction": "Direction",
        "in_volume": "In [MWh]", "out_volume": "Out [MWh]", "in_value": "In [EUR]",
        "out_value": "Out [EUR]", "net_value": "Net [EUR]",
    })
    return grouped.sort_values(["Month"] + (["Contract"] if per_contract else [])).reset_index(drop=True)
