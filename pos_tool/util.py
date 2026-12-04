"""Value conversion helpers shared by the store, domain logic and UI."""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta

EXCEL_EPOCH = datetime(1899, 12, 30)


def is_blank(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    return False


def to_float(value) -> float | None:
    if is_blank(value):
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(" ", "").replace(" ", "")
    # Accept both "1 234,5" and "1,234.5"
    if "," in text and "." in text:
        text = text.replace(",", "")
    else:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def to_int(value) -> int | None:
    number = to_float(value)
    if number is None:
        return None
    return int(round(number))


def to_text(value) -> str | None:
    if is_blank(value):
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    return str(value).strip()


_DATE_PATTERNS = (
    "%d.%m.%Y", "%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y", "%m/%Y", "%m.%Y", "%Y-%m",
)


def to_datetime(value) -> datetime | None:
    """Convert Excel serials, date/datetime objects and common text formats."""
    if is_blank(value):
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 0 < value < 2958466:
            return EXCEL_EPOCH + timedelta(days=float(value))
        return None
    text = str(value).strip()
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"(\d)\. ?(\d)", r"\1.\2", text)  # "1. 11. 2026" -> "1.11.2026"
    for pattern in _DATE_PATTERNS:
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None


def month_start(value) -> datetime | None:
    moment = to_datetime(value)
    if moment is None:
        return None
    return datetime(moment.year, moment.month, 1)


def add_months(moment: datetime, months: int) -> datetime:
    index = moment.year * 12 + (moment.month - 1) + months
    return datetime(index // 12, index % 12 + 1, 1)


def fmt_date(value) -> str:
    moment = to_datetime(value)
    return moment.strftime("%d.%m.%Y") if moment else ""


def fmt_month(value) -> str:
    moment = to_datetime(value)
    return moment.strftime("%m/%Y") if moment else ""


def fmt_number(value, decimals: int = 3) -> str:
    number = to_float(value)
    if number is None:
        return ""
    text = f"{number:,.{decimals}f}".replace(",", " ")
    return text


_SPACES = re.compile(r"\s+")
_KEYS: dict = {}


def norm_key(value) -> str:
    """Normalised comparison key for names, contract numbers etc. (cached: called per row often)."""
    try:
        return _KEYS[(type(value), value)]
    except (KeyError, TypeError):
        pass
    text = to_text(value) or ""
    key = _SPACES.sub(" ", text).strip().casefold()
    try:
        if len(_KEYS) > 200_000:
            _KEYS.clear()
        _KEYS[(type(value), value)] = key
    except TypeError:
        pass
    return key


def split_refs(value) -> list[str]:
    text = to_text(value) or ""
    return [part.strip() for part in text.split(";") if part.strip()]


def join_refs(parts) -> str | None:
    unique = []
    for part in parts:
        if part and part not in unique:
            unique.append(part)
    return ";".join(unique) if unique else None
