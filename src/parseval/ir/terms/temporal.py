"""Temporal operations (design/uexpr.md §4.7, §5.7)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from parseval.ir.sorts import (
    INT,
    TIMESTAMPTZ,
    DateSort,
    IntSort,
    Sort,
    TemporalSort,
    TimeSort,
    TimestampSort,
    TimestampTZSort,
)
from parseval.ir.terms.base import SortError, Term, computed_sort, expect_sort


class TimeUnit(Enum):
    YEAR = "year"
    QUARTER = "quarter"
    MONTH = "month"
    WEEK = "week"
    DAY = "day"
    HOUR = "hour"
    MINUTE = "minute"
    SECOND = "second"
    MILLISECOND = "millisecond"
    MICROSECOND = "microsecond"


# The microseconds of each unit of fixed length.
MICROSECONDS: dict[TimeUnit, int] = {
    TimeUnit.WEEK: 604_800_000_000,
    TimeUnit.DAY: 86_400_000_000,
    TimeUnit.HOUR: 3_600_000_000,
    TimeUnit.MINUTE: 60_000_000,
    TimeUnit.SECOND: 1_000_000,
    TimeUnit.MILLISECOND: 1_000,
    TimeUnit.MICROSECOND: 1,
}


class DatePart(Enum):
    YEAR = "year"
    QUARTER = "quarter"
    MONTH = "month"
    DAY = "day"
    DOW = "dow"
    DOY = "doy"
    HOUR = "hour"
    MINUTE = "minute"
    SECOND = "second"
    MICROSECOND = "microsecond"


_DATE_UNITS = frozenset(
    {TimeUnit.YEAR, TimeUnit.QUARTER, TimeUnit.MONTH, TimeUnit.WEEK, TimeUnit.DAY}
)
_ALL_UNITS = frozenset(TimeUnit)
_DATE_PARTS = frozenset(
    {
        DatePart.YEAR,
        DatePart.QUARTER,
        DatePart.MONTH,
        DatePart.DAY,
        DatePart.DOW,
        DatePart.DOY,
    }
)
_ALL_PARTS = frozenset(DatePart)

_CANONICAL: dict[type[TemporalSort], frozenset[TimeUnit]] = {
    DateSort: frozenset({TimeUnit.MONTH, TimeUnit.DAY}),
    TimeSort: frozenset({TimeUnit.MICROSECOND}),
    TimestampSort: frozenset({TimeUnit.MONTH, TimeUnit.DAY, TimeUnit.MICROSECOND}),
    TimestampTZSort: frozenset({TimeUnit.MONTH, TimeUnit.DAY, TimeUnit.MICROSECOND}),
}
_TRUNC_UNITS: dict[type[TemporalSort], frozenset[TimeUnit]] = {
    DateSort: _DATE_UNITS,
    TimeSort: _ALL_UNITS - _DATE_UNITS,
    TimestampSort: _ALL_UNITS,
    TimestampTZSort: _ALL_UNITS,
}
_EXTRACT_PARTS: dict[type[TemporalSort], frozenset[DatePart]] = {
    DateSort: _DATE_PARTS,
    TimeSort: _ALL_PARTS - _DATE_PARTS,
    TimestampSort: _ALL_PARTS,
    TimestampTZSort: _ALL_PARTS,
}


def _expect_allowed(
    owner: Term,
    role: str,
    value: TimeUnit | DatePart,
    sort: Sort,
    allowed: Mapping[type[TemporalSort], frozenset[Enum]],
) -> None:
    if isinstance(sort, TemporalSort) and value in allowed[type(sort)]:
        return
    raise SortError(
        f"{type(owner).__name__}: {role} {value.name} is not allowed on {sort!r}"
    )


@dataclass(frozen=True, slots=True, eq=False)
class DateAdd(Term):
    """Shift `arg` by `amount : Int` units; `unit` is MONTH, DAY or MICROSECOND."""

    arg: Term
    amount: Term
    unit: TimeUnit

    def __post_init__(self) -> None:
        sort = expect_sort(self, "arg", self.arg, TemporalSort)
        expect_sort(self, "amount", self.amount, INT)
        _expect_allowed(self, "unit", self.unit, sort, _CANONICAL)

    @computed_sort
    def sort(self) -> Sort:
        return self.arg.sort


@dataclass(frozen=True, slots=True, eq=False)
class DateDiff(Term):
    """Whole units from `right` to `left`, truncated toward zero; `unit` is MONTH, DAY
    or MICROSECOND."""

    left: Term
    right: Term
    unit: TimeUnit

    def __post_init__(self) -> None:
        left = expect_sort(self, "left", self.left, TemporalSort)
        right = expect_sort(self, "right", self.right, TemporalSort)
        if left != right:
            raise SortError(
                f"DateDiff: operands {left!r} and {right!r} differ; cast explicitly"
            )
        _expect_allowed(self, "unit", self.unit, left, _CANONICAL)

    @computed_sort
    def sort(self) -> IntSort:
        return INT


@dataclass(frozen=True, slots=True, eq=False)
class DateTrunc(Term):
    """Truncate `arg` to the start of its `unit`."""

    arg: Term
    unit: TimeUnit

    def __post_init__(self) -> None:
        sort = expect_sort(self, "arg", self.arg, TemporalSort)
        _expect_allowed(self, "unit", self.unit, sort, _TRUNC_UNITS)

    @computed_sort
    def sort(self) -> Sort:
        return self.arg.sort


@dataclass(frozen=True, slots=True, eq=False)
class Extract(Term):
    """A field of `arg`. SECOND is the integer second; MICROSECOND is the fractional
    part of the second; DOW counts from 0 = Sunday."""

    arg: Term
    part: DatePart

    def __post_init__(self) -> None:
        sort = expect_sort(self, "arg", self.arg, TemporalSort)
        _expect_allowed(self, "part", self.part, sort, _EXTRACT_PARTS)

    @computed_sort
    def sort(self) -> IntSort:
        return INT


@dataclass(frozen=True, slots=True, eq=False)
class Now(Term):
    """The statement timestamp: universally quantified, shared by both queries."""

    @computed_sort
    def sort(self) -> TimestampTZSort:
        return TIMESTAMPTZ
