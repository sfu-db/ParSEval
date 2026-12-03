"""`fresh`: the fresh values of a sort (design/generate.md §8.1): `1, 2, …`, `"a", "b", …`,
days or minutes from a fixed moment, each fitting the sort, and the one generator,
for every family, that gives the first of them no cell of the sort's family
holds."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Container, Iterable
from datetime import UTC, timedelta
from fractions import Fraction

from parseval.ir.eval import Database, Value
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
from parseval.ir.specs import Schema
from parseval.ir.terms.scalar import ConstValue
from parseval.ir.values import MOMENT, fitted


def least(sort: ScalarSort) -> ConstValue | None:
    """The first value of `sort`'s sequence; None when none fits the sort."""
    return _nth(sort, 0)


class FreshValues:
    """The fresh values of every sort family, given incrementally (§8.1): for each
    family the values it holds, made the first time the family is asked from the
    values `held` gives for it and added to as cells take values; and for each sort
    the position in its sequence before which every value is held. One run's
    mutable state."""

    def __init__(self, held: Callable[[ScalarSort], Iterable[Value]]) -> None:
        self._source = held
        self.families: dict[type[ScalarSort], set[Value]] = {}
        self._start: dict[ScalarSort, int] = {}

    def held(self, sort: ScalarSort) -> set[Value]:
        """The values `sort`'s family holds."""
        family = type(sort)
        found = self.families.get(family)
        if found is None:
            found = self.families[family] = set(self._source(sort))
        return found

    def hold(self, value: Value, sort: ScalarSort) -> None:
        """Hold `value` in `sort`'s family."""
        self.held(sort).add(value)

    def first(self, sort: ScalarSort, taken: Container[Value] = ()) -> ConstValue:
        """The first value of `sort`'s sequence that its family does not hold and is
        not in `taken`; the first of the sequence when the sort has no other."""
        held = self.held(sort)
        k = self._start.get(sort, 0)
        while (value := _nth(sort, k)) is not None and value in held:
            k += 1
        self._start[sort] = k
        for j in itertools.count(k):
            value = _nth(sort, j)
            if value is None:
                break
            if value not in held and value not in taken:
                return value
        first = least(sort)
        assert first is not None
        return first

    def take(self, sort: ScalarSort) -> ConstValue:
        """The first fresh value of `sort`, held from now on."""
        value = self.first(sort)
        self.hold(value, sort)
        return value


def held(database: Database, schema: Schema, sort: ScalarSort) -> set[Value]:
    """The values the cells of `database` hold in the columns of `sort`'s family: a
    fresh value differs from all of them, not only from its column's (§8.1)."""
    found: set[Value] = set()
    for table in schema.tables:
        at = [j for j, c in enumerate(table.columns) if type(c.sort) is type(sort)]
        if at:
            found.update(row[j] for row in database[table.name] for j in at)
    return found


def _nth(sort: ScalarSort, k: int) -> ConstValue | None:
    """The `k`-th value of a sort's sequence: `1, 2, …`, `"a", "b", …, "aa", …`, days
    or minutes from a fixed moment; None past the last value that fits the sort."""
    match sort:
        case BoolSort():
            return (False, True)[k] if k < 2 else None
        case IntSort():
            return k + 1
        case DecimalSort(precision=int(p), scale=int(s)) if p == s:
            return fitted(Fraction(k + 1, 10**s), sort)
        case DecimalSort():
            return fitted(Fraction(k + 1), sort)
        case FloatSort():
            return float(k + 1)
        case StringSort(length=n):
            text = _letters(k)
            return text if n is None or len(text) <= n else None
        case DateSort():
            return MOMENT.date() + timedelta(days=k)
        case TimeSort():
            return (MOMENT + timedelta(minutes=k)).time() if k < 24 * 60 else None
        case TimestampSort():
            return MOMENT + timedelta(days=k)
        case TimestampTZSort():
            return MOMENT.replace(tzinfo=UTC) + timedelta(days=k)
    raise TypeError(f"not a scalar sort: {sort!r}")


def _letters(k: int) -> str:
    """The `k`-th string of `a, b, …, z, aa, ab, …`."""
    text = ""
    k += 1
    while k:
        k, digit = divmod(k - 1, 26)
        text = chr(ord("a") + digit) + text
    return text
