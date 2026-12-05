"""Value conversion helpers shared by the store, domain logic and UI."""
from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal
import re
from datetime import date, datetime, timedelta

EXCEL_EPOCH = datetime(1899, 12, 30)


def clean_path(path) -> str:
    """Strip whitespace and quotes (Windows 'Copy as path' adds them)."""
    return str(path).strip().strip('"').strip("'").strip()


def yes_no(value) -> bool | None:
    """yes/no, true/false, ano/ne, 1/0 -> True/False; anything else None."""
    key = (to_text(value) or "").casefold()
    if key in ("yes", "y", "true", "ano", "1"):
        return True
    if key in ("no", "n", "false", "ne", "0"):
        return False
    return None


def is_blank(value) -> bool:
    return (value is None or (isinstance(value, float) and math.isnan(value))
            or (isinstance(value, str) and not value.strip()))


_DOT_THOUSANDS = re.compile(r"^[+-]?\d{1,3}(\.\d{3}){2,}$")


def to_float(value) -> float | None:
    """Number from a cell or text ("1 234,5", "1,234.5", "1.234,5"); None for text, NaN, infinity."""
    if is_blank(value):
        return None
    if isinstance(value, (bool, int)):
        return float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    text = str(value).strip().replace(" ", "").replace("\u00a0", "").replace("\u202f", "")
    if "," in text and "." in text:          # the last one is the decimal separator
        thousands = "," if text.rfind(".") > text.rfind(",") else "."
        text = text.replace(thousands, "").replace(",", ".")
    elif _DOT_THOUSANDS.match(text):         # 1.234.567
        text = text.replace(".", "")
    else:
        text = text.replace(",", ".")
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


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
    if isinstance(value, date):              # datetime too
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


def round_half_up(value: float, digits: int) -> float:
    """Round like Excel ROUND: halves away from zero (-88.25 -> -88.3), decided on the decimal text
    of the number, not on its binary value."""
    return float(Decimal(repr(float(value))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def fmt_number(value, decimals: int = 3, trim: bool = False) -> str:
    """Number as shown everywhere in the app: space between thousands, decimal comma
    (1 234,567). ``trim`` drops trailing zeros of the decimals."""
    number = to_float(value)
    if number is None:
        return ""
    text = f"{number:,.{decimals}f}"
    if trim and "." in text:
        text = text.rstrip("0").rstrip(".")
    if text.startswith("-") and not text.strip("-0.,"):
        text = text[1:]                      # no "-0,00"
    return text.replace(",", " ").replace(".", ",")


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
