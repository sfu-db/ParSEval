"""String functions with meanings (design/uexpr.md §4.2, §5.10): `LIKE`, `SUBSTR`, the
formatting of a date or moment, and the reading of text as a number or a moment, and
their values, which the evaluator and `generate`'s CSP share."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from parseval.ir.sorts import (
    BOOL,
    INT,
    STRING,
    TIMESTAMP,
    DateSort,
    FloatSort,
    IntSort,
    Sort,
    StringSort,
    TimestampSort,
    TimestampTZSort,
)
from parseval.ir.terms.base import SortError, Term, computed_sort, expect_sort

# The fields `Format` reads, each with the width it is padded to.
FIELDS: dict[str, int] = {"Y": 4, "m": 2, "d": 2, "H": 2, "M": 2, "S": 2, "j": 3}
_DIRECTIVE = re.compile(r"%(.)")


@dataclass(frozen=True, slots=True, eq=False)
class Like(Term):
    """`arg LIKE pattern`: `%` matches any run of characters, `_` one, any other
    character itself; with `fold`, an ASCII letter matches either case."""

    arg: Term
    pattern: Term
    fold: bool

    def __post_init__(self) -> None:
        expect_sort(self, "arg", self.arg, StringSort)
        expect_sort(self, "pattern", self.pattern, StringSort)

    @computed_sort
    def sort(self) -> Sort:
        return BOOL


@dataclass(frozen=True, slots=True, eq=False)
class Substr(Term):
    """The characters of `arg` from position `start` (from `1`), `length` of them, or
    the rest without a `length` (design/uexpr.md §5.10)."""

    arg: Term
    start: Term
    length: Term | None

    def __post_init__(self) -> None:
        expect_sort(self, "arg", self.arg, StringSort)
        expect_sort(self, "start", self.start, INT)
        if self.length is not None:
            expect_sort(self, "length", self.length, INT)

    @computed_sort
    def sort(self) -> Sort:
        return STRING


@dataclass(frozen=True, slots=True, eq=False)
class Format(Term):
    """`arg`, a date or a moment, written by `format`, a constant of the fields of
    `FIELDS` and literal characters."""

    arg: Term
    format: str

    def __post_init__(self) -> None:
        if not isinstance(self.arg.sort, DateSort | TimestampSort | TimestampTZSort):
            raise SortError(
                f"Format: arg must be a date or a moment, got {self.arg.sort!r}"
            )
        problem = format_problem(self.format)
        if problem is not None:
            raise SortError(f"Format: {problem}")

    @computed_sort
    def sort(self) -> Sort:
        return STRING


@dataclass(frozen=True, slots=True, eq=False)
class NumericPrefix(Term):
    """The number the longest prefix of the string `arg` that is a numeral of `sort`,
    `Int` or `Float`, spells; `0` when none is (design/uexpr.md §5.10)."""

    arg: Term
    sort: IntSort | FloatSort

    def __post_init__(self) -> None:
        expect_sort(self, "arg", self.arg, StringSort)
        if not isinstance(self.sort, IntSort | FloatSort):
            raise SortError(
                f"NumericPrefix: sort must be Int or Float, got {self.sort!r}"
            )


@dataclass(frozen=True, slots=True, eq=False)
class ReadMoment(Term):
    """The moment the string `arg` denotes as SQLite reads a time value, NULL when it
    denotes none (design/uexpr.md §5.10)."""

    arg: Term

    def __post_init__(self) -> None:
        expect_sort(self, "arg", self.arg, StringSort)

    @computed_sort
    def sort(self) -> Sort:
        return TIMESTAMP


def format_problem(text: str) -> str | None:
    """Why `text` is not a format `Format` reads; None when it is one."""
    for directive in _DIRECTIVE.findall(text):
        if directive not in FIELDS and directive != "%":
            return f"directive %{directive} in {text!r}"
    if text.replace("%%", "").count("%") != len(
        [d for d in _DIRECTIVE.findall(text) if d != "%"]
    ):
        return f"a lone % in {text!r}"
    return None


# ---- values -----------------------------------------------------------------------


def like(text: str, pattern: str, fold: bool) -> bool:
    """Whether `text` matches `pattern` (design/uexpr.md §5.10)."""
    return _compiled(pattern, fold).fullmatch(text) is not None


def _compiled(pattern: str, fold: bool) -> re.Pattern[str]:
    parts = [".*" if c == "%" else "." if c == "_" else re.escape(c) for c in pattern]
    flags = re.DOTALL | (re.IGNORECASE | re.ASCII if fold else 0)
    return re.compile("".join(parts), flags)


def substr(text: str, start: int, length: int | None) -> str:
    """SQLite's `substr`, step by step as its `substrFunc` (design/uexpr.md §5.10):
    positions from `1`; a start of `0` spends one character of the length; a
    negative start counts from the end; a negative length takes the characters
    before `start`; no `length` takes the rest."""
    size = len(text)
    first = start
    # No length is SQLite's length limit: enough for any start to reach the end.
    count = size + abs(start) + 1 if length is None else abs(length)
    if first < 0:
        first += size
        if first < 0:
            count = max(count + first, 0)
            first = 0
    elif first > 0:
        first -= 1
    elif count > 0:
        count -= 1
    if length is not None and length < 0:
        first -= count
        if first < 0:
            count += first
            first = 0
    count = min(count, max(size - first, 0))
    return text[first : first + count]


def formatted(value: date | datetime, text: str) -> str:
    """`value` written by the format `text`, each field zero-padded to its width."""

    def field(match: re.Match[str]) -> str:
        directive = match.group(1)
        if directive == "%":
            return "%"
        return str(field_of(value, directive)).zfill(FIELDS[directive])

    return _DIRECTIVE.sub(field, text)


def field_of(value: date | datetime, directive: str) -> int:
    """The number the directive `directive` of `FIELDS` writes for `value`."""
    match directive:
        case "Y":
            return value.year
        case "m":
            return value.month
        case "d":
            return value.day
        case "j":
            return value.timetuple().tm_yday
        case "H":
            return value.hour if isinstance(value, datetime) else 0
        case "M":
            return value.minute if isinstance(value, datetime) else 0
        case "S":
            return value.second if isinstance(value, datetime) else 0
    raise ValueError(f"not a directive: %{directive}")


def directives(text: str) -> list[str]:
    """The field directives of the format `text`, in order."""
    return [d for d in _DIRECTIVE.findall(text) if d != "%"]


# ---- text read as a number (design/uexpr.md §5.10) ----------------------------------

# SQLite's spaces (`sqlite3Isspace`) and digits, not Unicode's.
_SPACE = r"[ \t\n\v\f\r]*"
_NUMERAL = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_REAL = re.compile(f"{_SPACE}({_NUMERAL})")
_INTEGER = re.compile(f"{_SPACE}([+-]?[0-9]+)")
_WHOLE = re.compile(f"{_SPACE}({_NUMERAL}){_SPACE}")


def prefix_numeral(text: str, integer: bool) -> str | None:
    """The longest prefix of `text` past its leading spaces that is a numeral, an
    integer one when `integer`; None when none is."""
    found = (_INTEGER if integer else _REAL).match(text)
    return None if found is None else found.group(1)


def whole_numeral(text: str) -> str | None:
    """The numeral `text` is throughout, but for spaces around it; None when it is
    none."""
    found = _WHOLE.fullmatch(text)
    return None if found is None else found.group(1)


def numeric_prefix(text: str, integer: bool) -> int | float:
    """The number the longest numeral prefix of `text` spells, an `int` when
    `integer`, else a `float`; `0` when there is none."""
    found = prefix_numeral(text, integer)
    if integer:
        return 0 if found is None else int(found)
    return 0.0 if found is None else float(found)


# ---- text read as a moment (design/uexpr.md §5.10) ----------------------------------

_DATE = re.compile(r"(-?)([0-9]{4})-([0-9]{2})-([0-9]{2})")
_CLOCK = re.compile(r"([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]+))?)?")
_ZONE = re.compile(f"{_SPACE}(?:([+-])([0-9]{{2}}):([0-9]{{2}})|[Zz])?{_SPACE}")
# The texts SQLite reads as the current moment, in any case (`parseDateOrTime`).
CURRENT = frozenset({"now", "subsec", "subsecond"})
_DAY_MS = 86_400_000
# The last Julian millisecond SQLite reads, 9999-12-31 23:59:59.999 (`validJulianDay`).
_SQLITE_LAST_MS = 464_269_060_799_999
# The Julian milliseconds of the first and the last millisecond `datetime` holds,
# 0001-01-01 00:00 and 9999-12-31 23:59:59.999.
_FIRST_MS = 1_721_425 * _DAY_MS + _DAY_MS // 2
_LAST_MS = _FIRST_MS + (
    datetime(9999, 12, 31, 23, 59, 59, 999_000) - datetime(1, 1, 1)
) // timedelta(milliseconds=1)
# SQLite's range of Julian day numbers read as moments (`setRawDateNumber`).
_JULIAN_END = 5_373_484.5


@dataclass(frozen=True, slots=True)
class _TimeValue:
    """A time value SQLite read from text: its Julian milliseconds, and whether the
    fields SQLite writes for it, the ones it read, are not the moment's: an hour of 24,
    or seconds that round up to the next, without a zone's offset (`computeJD`
    recomputes the fields only for a nonzero offset)."""

    ms: int
    raw: bool


def read_moment(text: str) -> datetime | None:
    """The moment `text` denotes as SQLite reads a time value (design/uexpr.md §5.10);
    None when it denotes none. Defined where `moment_problem` finds no problem; the
    texts of `CURRENT` are the caller's, the statement's moment."""
    found = _time_value(text)
    return None if found is None else moment_of(found.ms)


def moment_problem(text: str) -> str | None:
    """Why the moment `text` denotes has no defined value: SQLite writes fields for it
    that no moment has, or it is before the year 1, which `datetime` does not hold;
    None when it has one or denotes none."""
    found = _time_value(text)
    if found is None:
        return None
    if found.raw:
        return f"SQLite writes fields of {text!r} that no moment has"
    if moment_of(found.ms) is None:
        return f"{text!r} is before the year 1"
    return None


def _time_value(text: str) -> _TimeValue | None:
    """`text` read as SQLite's `parseDateOrTime` reads it, but the current moment;
    None when it is no time value or one past SQLite's range."""
    found = _parsed(text)
    if found is None or not 0 <= found.ms <= _SQLITE_LAST_MS:
        return None
    return found


def _parsed(text: str) -> _TimeValue | None:
    """`text` read by SQLite's formats of a time value, before its range."""
    date_match = _DATE.match(text)
    if date_match is not None:
        sign, y, m, d = date_match.groups()
        year, month, day = (-1 if sign else 1) * int(y), int(m), int(d)
        if not (1 <= month <= 12 and 1 <= day <= 31):
            return None
        midnight = _midnight(year, month, day)
        rest = text[date_match.end() :].lstrip(" \t\n\v\fT\r")
        clock = _TimeValue(0, False) if not rest else _clock(rest)
        if midnight is None or clock is None:
            return None
        return _TimeValue(midnight + clock.ms, clock.raw)
    clock = _clock(text)
    if clock is not None:
        midnight = _midnight(2000, 1, 1)
        assert midnight is not None
        return _TimeValue(midnight + clock.ms, clock.raw)
    number = whole_numeral(text)
    if number is None:
        return None
    days = float(number)
    if not 0.0 <= days < _JULIAN_END:
        return None
    return _TimeValue(int(days * _DAY_MS + 0.5), False)


def _clock(text: str) -> _TimeValue | None:
    """`HH:MM[:SS[.fraction]]` and a zone, as SQLite's `parseHhMmSs` reads them: the
    milliseconds from midnight, less the zone's offset; None when `text` is not so
    written."""
    clock = _CLOCK.match(text)
    if clock is None:
        return None
    zone = _ZONE.fullmatch(text, clock.end())
    if zone is None:
        return None
    h, m, s, fraction = clock.groups()
    hour, minute, second = int(h), int(m), int(s or 0)
    if hour > 24 or minute > 59 or second > 59:
        return None
    ms, scale = 0.0, 1.0
    for digit in fraction or "":
        ms, scale = ms * 10.0 + int(digit), scale * 10.0
    millis = int((second + ms / scale) * 1000 + 0.5)
    found = hour * 3_600_000 + minute * 60_000 + millis
    sign, zone_h, zone_m = zone.groups()
    offset = 0
    if sign is not None:
        if int(zone_h) > 14 or int(zone_m) > 59:
            return None
        offset = (int(zone_h) * 60 + int(zone_m)) * 60_000 * (1 if sign == "+" else -1)
    # SQLite recomputes the fields from the moment only for a nonzero offset.
    raw = offset == 0 and (hour == 24 or millis >= (second + 1) * 1000)
    return _TimeValue(found - offset, raw)


def _midnight(year: int, month: int, day: int) -> int | None:
    """The Julian milliseconds of midnight of `day` of `month` of `year`, by SQLite's
    `computeJD`, a day past the month's end carried into the next; None for a year
    it does not read."""
    if not -4713 <= year <= 9999:
        return None
    if month <= 2:
        year, month = year - 1, month + 12
    a = _quotient(year, 100)
    b = 2 - a + _quotient(a, 4)
    x1 = _quotient(36525 * (year + 4716), 100)
    x2 = _quotient(306001 * (month + 1), 10000)
    return int((x1 + x2 + day + b - 1524.5) * _DAY_MS)


def _quotient(a: int, b: int) -> int:
    """`a / b` truncated toward zero, as C divides integers."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def moment_of(ms: int) -> datetime | None:
    """The moment of the Julian milliseconds `ms`; None outside the years 1 to 9999,
    which `datetime` holds."""
    if not _FIRST_MS <= ms <= _LAST_MS:
        return None
    return datetime(1, 1, 1) + timedelta(milliseconds=ms - _FIRST_MS)
