"""The temporal terms (design/uexpr.md §4.7): the units and parts each sort
allows, and the sorts of their operands."""

from datetime import UTC, date, datetime, time

import pytest

from parseval.ir.sorts import DATE, INT, TIME, TIMESTAMP, TIMESTAMPTZ
from parseval.ir.terms import (
    Cast,
    Const,
    DateAdd,
    DateDiff,
    DatePart,
    DateTrunc,
    Extract,
    SortError,
    Term,
    TimeUnit,
)

one = Const(1, INT)
d = Const(date(2024, 1, 31), DATE)
t = Const(time(12, 30), TIME)
ts = Const(datetime(2024, 1, 31, 12, 30), TIMESTAMP)
tz = Const(datetime(2024, 1, 31, 12, 30, tzinfo=UTC), TIMESTAMPTZ)

# One unit or part each sort allows and one it rejects (design/uexpr.md §4.7).
ADD_UNITS = [
    (d, TimeUnit.DAY, TimeUnit.WEEK),
    (t, TimeUnit.MICROSECOND, TimeUnit.SECOND),
    (ts, TimeUnit.MONTH, TimeUnit.YEAR),
    (tz, TimeUnit.MICROSECOND, TimeUnit.HOUR),
]
TRUNC_UNITS = [
    (d, TimeUnit.WEEK, TimeUnit.HOUR),
    (t, TimeUnit.HOUR, TimeUnit.DAY),
]
EXTRACT_PARTS = [
    (d, DatePart.DOY, DatePart.HOUR),
    (t, DatePart.SECOND, DatePart.DOW),
]


@pytest.mark.parametrize(("value", "allowed", "rejected"), ADD_UNITS, ids=repr)
def test_date_add_and_diff_take_the_canonical_units(
    value: Term, allowed: TimeUnit, rejected: TimeUnit
) -> None:
    assert DateAdd(value, one, allowed).sort == value.sort
    assert DateDiff(value, value, allowed).sort == INT
    with pytest.raises(SortError):
        DateAdd(value, one, rejected)
    with pytest.raises(SortError):
        DateDiff(value, value, rejected)


@pytest.mark.parametrize(("value", "allowed", "rejected"), TRUNC_UNITS, ids=repr)
def test_date_trunc_takes_the_units_of_its_sort(
    value: Term, allowed: TimeUnit, rejected: TimeUnit
) -> None:
    assert DateTrunc(value, allowed).sort == value.sort
    assert DateTrunc(ts, rejected).sort == TIMESTAMP
    with pytest.raises(SortError):
        DateTrunc(value, rejected)


@pytest.mark.parametrize(("value", "allowed", "rejected"), EXTRACT_PARTS, ids=repr)
def test_extract_takes_the_parts_of_its_sort(
    value: Term, allowed: DatePart, rejected: DatePart
) -> None:
    assert Extract(value, allowed).sort == INT
    assert Extract(tz, rejected).sort == INT
    with pytest.raises(SortError):
        Extract(value, rejected)


def test_date_diff_needs_equal_sorts() -> None:
    with pytest.raises(SortError):
        DateDiff(ts, tz, TimeUnit.DAY)
    assert DateDiff(Cast(d, TIMESTAMP), ts, TimeUnit.DAY).sort == INT


def test_date_add_needs_a_temporal_value_and_an_integer() -> None:
    with pytest.raises(SortError):
        DateAdd(one, one, TimeUnit.DAY)
    with pytest.raises(SortError):
        DateAdd(d, d, TimeUnit.DAY)
