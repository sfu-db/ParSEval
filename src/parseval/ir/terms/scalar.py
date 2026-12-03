"""Scalar value terms (design/uexpr.md §4.2, §5.6)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from fractions import Fraction
from types import MappingProxyType

from parseval.ir.sorts import (
    BOOL,
    INT,
    BoolSort,
    DateSort,
    DecimalSort,
    FloatSort,
    FnSort,
    IntSort,
    NumericSort,
    ScalarSort,
    Sort,
    StringSort,
    TimeSort,
    TimestampSort,
    TimestampTZSort,
    TupleSort,
    arithmetic_result,
    is_value_sort,
    join,
    same_family,
)
from parseval.ir.terms.base import (
    SortError,
    Term,
    computed_sort,
    expect_bag,
    expect_index,
    expect_nonempty,
    expect_sort,
    expect_tuple_bag,
)

ConstValue = bool | int | Fraction | float | str | date | time | datetime

_CONST_TYPES: dict[type[ScalarSort], type] = {
    BoolSort: bool,
    IntSort: int,
    DecimalSort: Fraction,
    FloatSort: float,
    StringSort: str,
    DateSort: date,
    TimeSort: time,
    TimestampSort: datetime,
    TimestampTZSort: datetime,
}


@dataclass(frozen=True, slots=True, eq=False)
class Const(Term):
    """A non-NULL literal; the value's Python type is fixed by the sort (design/uexpr.md §2)."""

    value: ConstValue
    sort: ScalarSort

    def __post_init__(self) -> None:
        expected = _CONST_TYPES.get(type(self.sort))
        if expected is None:
            raise SortError(f"Const: sort must be a scalar sort, got {self.sort!r}")
        if type(self.value) is not expected:
            raise TypeError(
                f"Const: a {self.sort!r} value must be {expected.__name__}, got {self.value!r}"
            )
        problem = value_problem(self.value, self.sort)
        if problem:
            raise ValueError(f"Const: {problem}, got {self.value!r}")


def value_problem(value: ConstValue, sort: ScalarSort) -> str | None:
    """Why `value` is no literal of `sort`, or None if it is one: its Python type,
    then the sort's limits."""
    expected = _CONST_TYPES.get(type(sort))
    if expected is None:
        raise SortError(f"not a scalar sort: {sort!r}")
    if type(value) is not expected:
        return f"a {sort!r} value must be {expected.__name__}"
    match sort:
        case DecimalSort(precision=int(p), scale=int(s)):
            assert isinstance(value, Fraction)
            scaled = value * 10**s
            if scaled.denominator != 1:
                return f"a {sort!r} value must have at most {s} decimal places"
            if abs(scaled.numerator) >= 10**p:
                return f"a {sort!r} value must have at most {p} digits"
        case StringSort(length=int(n)):
            assert isinstance(value, str)
            if len(value) > n:
                return f"a {sort!r} value must have at most {n} characters"
        case FloatSort():
            assert isinstance(value, float)
            if not math.isfinite(value):
                return "a Float value must be finite"
        case TimeSort() | TimestampSort():
            assert isinstance(value, time | datetime)
            if value.tzinfo is not None:
                return f"a {sort!r} value must be naive"
        case TimestampTZSort():
            assert isinstance(value, datetime)
            if value.tzinfo is not UTC:
                return "a TimestampTZ value must have tzinfo=timezone.utc"
    return None


@dataclass(frozen=True, slots=True, eq=False)
class Null(Term):
    """Typed NULL. `Null(BOOL)` is UNKNOWN."""

    sort: ScalarSort


@dataclass(frozen=True, slots=True, eq=False)
class Tuple(Term):
    """Row constructor."""

    items: tuple[Term, ...]

    def __post_init__(self) -> None:
        expect_nonempty(self, "items", self.items)
        for i, item in enumerate(self.items):
            expect_sort(self, f"items[{i}]", item, ScalarSort)

    @computed_sort
    def sort(self) -> TupleSort:
        columns: list[ScalarSort] = []
        for item in self.items:
            assert isinstance(item.sort, ScalarSort)
            columns.append(item.sort)
        return TupleSort(tuple(columns))


@dataclass(frozen=True, slots=True, eq=False)
class Attr(Term):
    """Positional column access `row.index`."""

    row: Term
    index: int

    def __post_init__(self) -> None:
        row_sort = expect_sort(self, "row", self.row, TupleSort)
        assert isinstance(row_sort, TupleSort)
        expect_index(self, "index", self.index, 0, len(row_sort.columns) - 1)

    @computed_sort
    def sort(self) -> ScalarSort:
        row_sort = self.row.sort
        assert isinstance(row_sort, TupleSort)
        return row_sort.columns[self.index]


@dataclass(frozen=True, slots=True, eq=False)
class UninterpretedFunc(Term):
    """An operator the IR gives no meaning of its own: a deterministic function of
    its arguments, each a value or a bag (design/uexpr.md §5.9). `options` are the
    `(key, value)` settings that select which function it is, e.g.
    `("position", "LEADING")` for TRIM, or one `("order", "DESC NULLS FIRST")` per
    key of an ORDER BY inside an aggregate."""

    name: str
    args: tuple[Term, ...]
    sort: ScalarSort
    options: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        for i, arg in enumerate(self.args):
            if not is_value_sort(arg.sort):
                expect_bag(self, f"args[{i}]", arg)


@dataclass(frozen=True, slots=True, eq=False)
class Case(Term):
    """`CASE WHEN c1 THEN v1 ... ELSE default END`: the first branch whose condition is TRUE."""

    branches: tuple[tuple[Term, Term], ...]
    default: Term

    def __post_init__(self) -> None:
        expect_nonempty(self, "branches", self.branches)
        expect_sort(self, "default", self.default, ScalarSort)
        for i, (cond, value) in enumerate(self.branches):
            expect_sort(self, f"branches[{i}] condition", cond, BOOL)
            expect_sort(self, f"branches[{i}] value", value, ScalarSort)
        # Reading the sort joins the value sorts, once, and raises if they differ.
        _ = self.sort

    @computed_sort
    def sort(self) -> Sort:
        """The `join` of the sorts of the values, computed once."""
        result = self.default.sort
        for i, (_, value) in enumerate(self.branches):
            joined = join(result, value.sort)
            if joined is None:
                raise SortError(
                    f"Case: branches[{i}] value sort {value.sort!r} differs from {result!r}"
                )
            result = joined
        return result


@dataclass(frozen=True, slots=True, eq=False)
class Scalar(Term):
    """Scalar subquery over a bag of one-column tuples: NULL if empty, the value if
    one row, no defined value if more (a partial operation, design/uexpr.md §5.4)."""

    bag: Term

    def __post_init__(self) -> None:
        element = expect_tuple_bag(self, "bag", self.bag)
        if len(element.columns) != 1:
            raise SortError(f"Scalar: bag must have one column, got {element!r}")

    @computed_sort
    def sort(self) -> ScalarSort:
        bag_sort = self.bag.sort
        assert isinstance(bag_sort, FnSort) and isinstance(bag_sort.param, TupleSort)
        return bag_sort.param.columns[0]


@dataclass(frozen=True, slots=True, eq=False)
class FiniteMap:
    """A constant finite map: `entries`, a dictionary from keys to values never
    changed after it is built, and `default` at every other key (design/uexpr.md §4.2).
    A key is a value, or a tuple of values for a key of several columns. Two maps are
    one where their entries and defaults are, so a term over a map built again from
    the same rows is the same term."""

    entries: Mapping[object, object]
    default: object
    _hash: int = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # A copy no caller holds, read-only: the map is a value.
        object.__setattr__(self, "entries", MappingProxyType(dict(self.entries)))
        held = frozenset(self.entries.items())
        object.__setattr__(
            self, "_hash", hash((held, type(self.default), self.default))
        )

    def __hash__(self) -> int:
        return self._hash

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, FiniteMap)
            and self._hash == other._hash
            and type(self.default) is type(other.default)
            and self.default == other.default
            and self.entries == other.entries
        )


@dataclass(frozen=True, slots=True, eq=False)
class At(Term):
    """The value the constant finite map `map` holds at `key`, its default where it
    holds none (design/uexpr.md §4.2). `strict` says, for each column of `key` (one for
    a scalar key), whether keys meet there by `=`, so that a NULL meets none and the
    default is read, or by `≡`, so that NULL is a key."""

    map: FiniteMap
    key: Term
    strict: tuple[bool, ...]
    sort: ScalarSort

    def __post_init__(self) -> None:
        key = self.key.sort
        width = len(key.columns) if isinstance(key, TupleSort) else 1
        if not isinstance(key, ScalarSort | TupleSort) or len(self.strict) != width:
            raise SortError(
                f"At: key {key!r} must be a scalar or a row with one strictness "
                f"per column, got {self.strict!r}"
            )
        if not isinstance(self.sort, ScalarSort):
            raise SortError(f"At: sort must be a scalar sort, got {self.sort!r}")

    def held(self, key: object) -> object:
        """The map's value at the key value `key`."""
        parts = key if isinstance(self.key.sort, TupleSort) else (key,)
        assert isinstance(parts, tuple)
        if any(s and p is None for p, s in zip(parts, self.strict, strict=True)):
            return self.map.default
        return self.map.entries.get(key, self.map.default)


_LOCAL_TIME = (TimestampSort, TimestampTZSort)
_CASTS: frozenset[tuple[type[ScalarSort], type[ScalarSort]]] = frozenset(
    {
        (a, b)
        for a in (IntSort, DecimalSort, FloatSort)
        for b in (IntSort, DecimalSort, FloatSort)
    }
    | {
        (a, StringSort)
        for a in (IntSort, DecimalSort, FloatSort, DateSort, TimeSort, *_LOCAL_TIME)
    }
    | {
        (StringSort, b)
        for b in (IntSort, DecimalSort, FloatSort, DateSort, TimeSort, *_LOCAL_TIME)
    }
    | {(DateSort, TimestampSort), (TimestampSort, DateSort), (TimestampSort, TimeSort)}
    | {(TimestampSort, TimestampTZSort), (TimestampTZSort, TimestampSort)}
    | {(TimestampTZSort, DateSort), (TimestampTZSort, TimeSort)}
    | {(BoolSort, IntSort), (IntSort, BoolSort)}
)


def castable(source: Sort, target: ScalarSort) -> bool:
    """Whether the IR states a cast from `source` to `target` (design/uexpr.md §5.6)."""
    return same_family(source, target) or (type(source), type(target)) in _CASTS


def _expect_castable(owner: Term, arg: Term, target: ScalarSort) -> None:
    source = expect_sort(owner, "arg", arg, ScalarSort)
    if not castable(source, target):
        raise SortError(f"{type(owner).__name__}: cannot cast {source!r} to {target!r}")


@dataclass(frozen=True, slots=True, eq=False)
class Cast(Term):
    """Conversion to `sort` (design/uexpr.md §5.6); an invalid input has no defined value
    (a partial operation, design/uexpr.md §5.4)."""

    arg: Term
    sort: ScalarSort

    def __post_init__(self) -> None:
        _expect_castable(self, self.arg, self.sort)


@dataclass(frozen=True, slots=True, eq=False)
class TryCast(Term):
    """Conversion to `sort`; an invalid input gives NULL."""

    arg: Term
    sort: ScalarSort

    def __post_init__(self) -> None:
        _expect_castable(self, self.arg, self.sort)


@dataclass(frozen=True, slots=True, eq=False)
class Arithmetic(Term):
    """Abstract: binary arithmetic on one numeric family. NULL if any operand is NULL."""

    left: Term
    right: Term

    def __post_init__(self) -> None:
        left = expect_sort(self, "left", self.left, NumericSort)
        right = expect_sort(self, "right", self.right, NumericSort)
        if not same_family(left, right):
            raise SortError(
                f"{type(self).__name__}: operands {left!r} and {right!r} differ; cast explicitly"
            )

    @computed_sort
    def sort(self) -> Sort:
        return arithmetic_result(self.left.sort)


@dataclass(frozen=True, slots=True, eq=False)
class Add(Arithmetic):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class Sub(Arithmetic):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class Mul(Arithmetic):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class Div(Arithmetic):
    """On Int, truncates toward zero. Division by zero has no defined value (a partial
    operation, design/uexpr.md §5.4)."""


@dataclass(frozen=True, slots=True, eq=False)
class Mod(Arithmetic):
    """On Int, the result takes the dividend's sign."""


@dataclass(frozen=True, slots=True, eq=False)
class Neg(Term):
    """Unary minus."""

    arg: Term

    def __post_init__(self) -> None:
        expect_sort(self, "arg", self.arg, NumericSort)

    @computed_sort
    def sort(self) -> Sort:
        return self.arg.sort


@dataclass(frozen=True, slots=True, eq=False)
class Rounding(Term):
    """Abstract: rounds `arg` to `digits : Int` decimal places."""

    arg: Term
    digits: Term

    def __post_init__(self) -> None:
        expect_sort(self, "arg", self.arg, NumericSort)
        expect_sort(self, "digits", self.digits, INT)

    @computed_sort
    def sort(self) -> Sort:
        return arithmetic_result(self.arg.sort)


@dataclass(frozen=True, slots=True, eq=False)
class Round(Rounding):
    """Round half away from zero."""


@dataclass(frozen=True, slots=True, eq=False)
class Trunc(Rounding):
    """Truncate toward zero."""
