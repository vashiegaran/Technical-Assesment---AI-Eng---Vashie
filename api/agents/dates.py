from calendar import monthrange
from datetime import date
import re


_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_iso_prefix(text: str | None) -> date | None:
    if not isinstance(text, str):
        return None
    prefix = text[:10]
    if not _ISO_DATE.fullmatch(prefix):
        return None
    try:
        return date.fromisoformat(prefix)
    except ValueError:
        return None


def partial_range(value: str | None) -> tuple[date, date] | None:
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"\d{4}", value):
        year = int(value)
        if not 1 <= year <= 9999:
            return None
        return date(year, 1, 1), date(year, 12, 31)
    if re.fullmatch(r"\d{4}-\d{2}", value):
        year, month = map(int, value.split("-"))
        try:
            return date(year, month, 1), date(year, month, monthrange(year, month)[1])
        except ValueError:
            return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            day = date.fromisoformat(value)
            return day, day
        except ValueError:
            return None
    return None


def overlaps(
    rng: tuple[date, date] | None,
    date_from: date | None,
    date_to: date | None,
) -> bool:
    if rng is None:
        return False
    start, end = rng
    return (date_to is None or start <= date_to) and (date_from is None or end >= date_from)


def _subtract_years(value: date, years: int) -> date:
    year = value.year - years
    if year < 1:
        raise ValueError("Date range is outside the supported calendar.")
    day = min(value.day, monthrange(year, value.month)[1])
    return date(year, value.month, day)


def _subtract_months(value: date, months: int) -> date:
    month_index = value.year * 12 + value.month - 1 - months
    year, month_zero = divmod(month_index, 12)
    if year < 1:
        raise ValueError("Date range is outside the supported calendar.")
    month = month_zero + 1
    day = min(value.day, monthrange(year, month)[1])
    return date(year, month, day)


def resolve_time_range(
    expression: str | None,
    today: date,
) -> tuple[date | None, date | None, str | None]:
    if not expression:
        return None, None, None

    text = expression.strip().casefold()
    year_match = re.search(r"\bbetween\s+(\d{4})\s+and\s+(\d{4})\b|\bfrom\s+(\d{4})\s+to\s+(\d{4})\b|\b(\d{4})-(\d{4})\b", text)
    if year_match:
        groups = year_match.groups()
        years = next((groups[index:index + 2] for index in (0, 2, 4) if groups[index]), None)
        assert years is not None
        first, last = map(int, years)
        try:
            start = date(first, 1, 1)
            end = min(date(last, 12, 31), today)
        except ValueError:
            return None, None, _no_filter(expression)
        return _validated_range(start, end, expression)

    match = re.search(r"\b(?:since|after)\s+(\d{4})\b", text)
    if match:
        try:
            start = date(int(match.group(1)), 1, 1)
        except ValueError:
            return None, None, _no_filter(expression)
        return _validated_range(start, today, expression)

    match = re.search(r"\b(?:in|during)\s+(\d{4})\b|\b(\d{4})\b", text)
    if match:
        year = int(next(group for group in match.groups() if group))
        try:
            start = date(year, 1, 1)
            end = min(date(year, 12, 31), today)
        except ValueError:
            return None, None, _no_filter(expression)
        return _validated_range(start, end, expression)

    match = re.search(r"\b(?:past|last|over the last)\s+(\d+)\s+years?\b", text)
    if match:
        try:
            start = _subtract_years(today, int(match.group(1)))
        except (ValueError, OverflowError):
            return None, None, _no_filter(expression)
        return start, today, None

    match = re.search(r"\b(?:past|last)\s+(\d+)\s+months?\b", text)
    if match:
        try:
            start = _subtract_months(today, int(match.group(1)))
        except (ValueError, OverflowError):
            return None, None, _no_filter(expression)
        return start, today, None

    if re.search(r"\blast year\b", text):
        year = today.year - 1
        if year < 1:
            return None, None, _no_filter(expression)
        return date(year, 1, 1), date(year, 12, 31), None

    if re.search(r"\bthis year\b", text):
        return date(today.year, 1, 1), today, None

    return None, None, _no_filter(expression)


def _validated_range(start: date, end: date, expression: str) -> tuple[date | None, date | None, str | None]:
    if start > end:
        return None, None, _no_filter(expression)
    return start, end, None


def _no_filter(expression: str) -> str:
    return f"No date filter applied for '{expression}'."


def years_between(date_from: date | None, date_to: date | None) -> list[int]:
    if date_from is None or date_to is None or date_from > date_to:
        return []
    return list(range(date_from.year, date_to.year + 1))