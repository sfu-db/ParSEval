"""The values of the scalar sorts (design/uexpr.md §5.6): a text read as a value of a
sort, as its input function reads a literal or a cast from a string, a value fitted
to the limits of a sort, and the candidate values near a constant. The translator
and the evaluator share them, so a literal and a cast mean one thing; `generate`'s
values take their candidates from here (design/generate.md §7.3)."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from fractions import Fraction
from typing import TypeVar

from parseval.ir.sorts import (
    BoolSort,
    DateSort,
    DecimalSort,
    FloatSort,
    IntSort,
    ScalarSort,
    StringSort,
    TimeSort,
    TimestampSort,
    TimestampTZSort,
)
from parseval.ir.terms.base import Term
from parseval.ir.terms.scalar import Const, ConstValue, Null, value_problem

_INTEGER = re.compile(r"[+-]?\d+")
_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
# PostgreSQL's ISO year-month-day, whose month and day may have one digit.
_YMD = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?=$|[ T])")
_V = TypeVar("_V")
_TRUE = {"t", "true", "y", "yes", "on", "1"}
_FALSE = {"f", "false", "n", "no", "off", "0"}


def read(text: str, sort: ScalarSort) -> ConstValue | None:
    """The value `text` denotes in `sort`, fitted to it; None when `text` is no value
    of `sort`, or when its value depends on the session's time zone: a
    `TimestampTZ` written without an offset. A `Time` or a `Timestamp` written with
    an offset drops it, as PostgreSQL's input does."""
    stripped = text.strip()
    match sort:
        case StringSort():
            return fitted(text, sort)
        case BoolSort():
            lowered = stripped.lower()
            return True if lowered in _TRUE else False if lowered in _FALSE else None
        case IntSort():
            return int(stripped) if _INTEGER.fullmatch(stripped) else None
        case DecimalSort():
            if not _NUMBER.fullmatch(stripped):
                return None
            return fitted(Fraction(stripped), sort)
        case FloatSort():
            if not _NUMBER.fullmatch(stripped):
                return None
            return fitted(float(stripped), sort)
        case DateSort():
            return _iso(date.fromisoformat, _padded(stripped))
        case TimeSort():
            clock = _iso(time.fromisoformat, stripped)
            return None if clock is None else clock.replace(tzinfo=None)
        case TimestampSort():
            moment = _iso(datetime.fromisoformat, _padded(stripped))
            return None if moment is None else moment.replace(tzinfo=None)
        case TimestampTZSort():
            moment = _iso(datetime.fromisoformat, _padded(stripped))
            if moment is None or moment.tzinfo is None:
                return None
            return moment.astimezone(UTC)
    raise TypeError(f"not a scalar sort: {sort!r}")


def written(value: ConstValue) -> str | None:
    """The text of `value` that `read` reads back as it: a decimal by its digits, a
    date, time or moment by its ISO text, a moment's date and time apart by a space;
    None for a decimal whose expansion does not end, `1/3`."""
    match value:
        case bool():
            return "true" if value else "false"
        case Fraction():
            return _digits(value)
        case datetime():
            return value.isoformat(sep=" ")
        case date() | time():
            return value.isoformat()
    return str(value) if isinstance(value, int | str) else repr(value)


def _digits(value: Fraction) -> str | None:
    """`value`'s decimal digits, None when they do not end. They end when its
    denominator is `2^a·5^b`, with `max(a, b)` places."""
    rest, twos, fives = value.denominator, 0, 0
    while rest % 2 == 0:
        rest, twos = rest // 2, twos + 1
    while rest % 5 == 0:
        rest, fives = rest // 5, fives + 1
    if rest != 1:
        return None
    places = max(twos, fives)
    digits = f"{abs(value.numerator * 10**places // value.denominator):0{places + 1}d}"
    sign = "-" if value < 0 else ""
    if places == 0:
        return f"{sign}{digits}"
    return f"{sign}{digits[:-places]}.{digits[-places:]}"


def _padded(text: str) -> str:
    """`text` with the month and day of its leading year-month-day written with two
    digits, as the standard library's ISO readers require."""
    return _YMD.sub(lambda m: f"{m[1]}-{m[2]:0>2}-{m[3]:0>2}", text, count=1)


def _iso(parse: Callable[[str], _V], text: str) -> _V | None:
    """`text` read by the standard library's ISO reader `parse`, or None when it is
    not one: the reader's one signal for that is `ValueError`, and there is no check
    apart from reading."""
    try:
        return parse(text)
    except ValueError:
        return None


def literal(value: ConstValue | None, sort: ScalarSort) -> Term:
    """The literal `value` of `sort`: `Null` for None, else a `Const`, which raises
    when `value` is no value of `sort` (`value_problem`)."""
    return Null(sort) if value is None else Const(value, sort)


def exact_literal(value: ConstValue | None, sort: ScalarSort) -> Term | None:
    """The literal of `value` of `sort`: `Null` for None; None when no literal of
    `sort` holds the value, an infinite float or a decimal past its precision."""
    if value is None:
        return Null(sort)
    return Const(value, sort) if value_problem(value, sort) is None else None


def fitted(value: ConstValue, sort: ScalarSort) -> ConstValue | None:
    """`value` within the limits of `sort`: a decimal rounded half away from zero to
    its scale, a string cut to its length; None when it exceeds the precision of a
    decimal or is not a finite float. Raises `TypeError` when `value` is not of
    `sort`'s Python type."""
    match sort, value:
        case DecimalSort(precision=int(p), scale=int(s)), Fraction():
            scaled = half_away(value * 10**s)
            return None if abs(scaled) >= 10**p else Fraction(scaled, 10**s)
        case StringSort(length=int(n)), str():
            return value[:n]
        case FloatSort(), float():
            return value if math.isfinite(value) else None
        case (
            (DecimalSort(), Fraction())
            | (StringSort(), str())
            | (BoolSort(), bool())
            | (IntSort(), int())
            | (DateSort(), date())
            | (TimeSort(), time())
            | (TimestampSort() | TimestampTZSort(), datetime())
        ):
            return value  # no limits: an unbounded sort, or one without any
    raise TypeError(f"fitted: {value!r} is not a value of {sort!r}")


def half_away(value: Fraction) -> int:
    """`value` rounded to an integer, halves away from zero."""
    rounded = math.floor(abs(value) + Fraction(1, 2))
    return rounded if value >= 0 else -rounded


# ---- candidates --------------------------------------------------------------------

# The one moment the candidates use: the default of the temporal sorts.
MOMENT = datetime(2000, 1, 1)


def default(sort: ScalarSort) -> ConstValue:
    """A fixed value of `sort`: zero, the empty string, FALSE, or 2000-01-01 at
    midnight (UTC for an instant)."""
    match sort:
        case BoolSort():
            return False
        case IntSort():
            return 0
        case DecimalSort():
            return Fraction(0)
        case FloatSort():
            return 0.0
        case StringSort():
            return ""
        case DateSort():
            return MOMENT.date()
        case TimeSort():
            return time(0, 0)
        case TimestampSort():
            return MOMENT
        case TimestampTZSort():
            return MOMENT.replace(tzinfo=UTC)
    raise TypeError(f"not a scalar sort: {sort!r}")


def step(value: ConstValue, up: bool) -> ConstValue | None:
    """The value one step above (`up`) or below `value` in its sort's order: by 1 for
    a number, a day for a date, a second for a time or a moment; for text, `'a'`
    appended or the last character dropped; the other truth value. None past the
    first or last value of its sort."""
    match value:
        case bool():
            return (True if not value else None) if up else (False if value else None)
        case int() | Fraction() | float():
            return value + 1 if up else value - 1
        case str():
            return value + "a" if up else (value[:-1] if value else None)
        case datetime():
            return _moved(value, timedelta(seconds=1 if up else -1))
        case date():
            return _moved(value, timedelta(days=1 if up else -1))
        case time():
            day = MOMENT.date()
            moment = datetime.combine(day, value) + timedelta(seconds=1 if up else -1)
            return moment.time() if moment.date() == day else None
    raise TypeError(f"not a constant value: {value!r}")


def _moved(value: date, by: timedelta) -> date | None:
    """`value` moved `by`, None past the calendar."""
    naive: date = value
    first: date = date.min
    last: date = date.max
    if isinstance(value, datetime):
        naive, first, last = value.replace(tzinfo=None), datetime.min, datetime.max
    zero = timedelta(0)
    if not first - min(by, zero) <= naive <= last - max(by, zero):
        return None
    return value + by


def neighbours(value: ConstValue) -> tuple[ConstValue, ...]:
    """The values one step either side of a constant, for numbers and dates: the
    candidates near a constant that the thresholds of `generate` take
    (design/generate.md §3.3)."""
    match value:
        case bool() | str() | time() | datetime():
            return ()
    return tuple(v for v in (step(value, False), step(value, True)) if v is not None)
