"""Sorts of the U-expression IR (design/uexpr.md §2)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True, repr=False)
class Sort:
    """Base class of all sorts."""


@dataclass(frozen=True, slots=True, repr=False)
class ScalarSort(Sort):
    """A SQL value sort. Every scalar value may be NULL."""


@dataclass(frozen=True, slots=True, repr=False)
class BoolSort(ScalarSort):
    def __repr__(self) -> str:
        return "Bool"


@dataclass(frozen=True, slots=True, repr=False)
class StringSort(ScalarSort):
    """Text of at most `length` characters (`VARCHAR(n)`, `CHAR(n)`); `None` is
    unbounded text."""

    length: int | None = None

    def __post_init__(self) -> None:
        n = self.length
        if n is not None and (not isinstance(n, int) or isinstance(n, bool) or n < 1):
            raise ValueError(f"String needs a positive length or None; got {n!r}")

    def __repr__(self) -> str:
        return "String" if self.length is None else f"String({self.length})"


@dataclass(frozen=True, slots=True, repr=False)
class NumericSort(ScalarSort):
    """A scalar sort supporting arithmetic."""


@dataclass(frozen=True, slots=True, repr=False)
class IntSort(NumericSort):
    """Unbounded integers."""

    def __repr__(self) -> str:
        return "Int"


@dataclass(frozen=True, slots=True, repr=False)
class DecimalSort(NumericSort):
    """Exact decimals `DECIMAL(precision, scale)`; both `None` is unconstrained NUMERIC."""

    precision: int | None = None
    scale: int | None = None

    def __post_init__(self) -> None:
        if self.precision is None and self.scale is None:
            return
        p, s = self.precision, self.scale
        if not (
            isinstance(p, int)
            and isinstance(s, int)
            and not isinstance(p, bool)
            and not isinstance(s, bool)
            and 1 <= p
            and 0 <= s <= p
        ):
            raise ValueError(
                f"Decimal needs 1 <= precision and 0 <= scale <= precision, "
                f"or both None; got ({p!r}, {s!r})"
            )

    def __repr__(self) -> str:
        if self.precision is None:
            return "Decimal"
        return f"Decimal({self.precision}, {self.scale})"


@dataclass(frozen=True, slots=True, repr=False)
class FloatSort(NumericSort):
    """IEEE-754 double. Approximate: field laws do not hold."""

    def __repr__(self) -> str:
        return "Float"


@dataclass(frozen=True, slots=True, repr=False)
class TemporalSort(ScalarSort):
    """Dates and times, at microsecond precision."""


@dataclass(frozen=True, slots=True, repr=False)
class DateSort(TemporalSort):
    def __repr__(self) -> str:
        return "Date"


@dataclass(frozen=True, slots=True, repr=False)
class TimeSort(TemporalSort):
    """Time of day."""

    def __repr__(self) -> str:
        return "Time"


@dataclass(frozen=True, slots=True, repr=False)
class TimestampSort(TemporalSort):
    """Wall-clock date and time, without a time zone."""

    def __repr__(self) -> str:
        return "Timestamp"


@dataclass(frozen=True, slots=True, repr=False)
class TimestampTZSort(TemporalSort):
    """An instant."""

    def __repr__(self) -> str:
        return "TimestampTZ"


@dataclass(frozen=True, slots=True, repr=False)
class USort(Sort):
    """Multiplicities: the natural numbers."""

    def __repr__(self) -> str:
        return "U"


@dataclass(frozen=True, slots=True, repr=False)
class TupleSort(Sort):
    """An ordered tuple of scalar sorts. Columns are positional."""

    columns: tuple[ScalarSort, ...]

    def __post_init__(self) -> None:
        if not self.columns:
            raise ValueError("TupleSort needs at least one column")
        for column in self.columns:
            if not isinstance(column, ScalarSort):
                raise TypeError(
                    f"TupleSort column must be a scalar sort, got {column!r}"
                )

    def __repr__(self) -> str:
        return f"Tuple({', '.join(map(repr, self.columns))})"


@dataclass(frozen=True, slots=True, repr=False)
class FnSort(Sort):
    """Sort of a `Lam`. A bag is `FnSort(T, U)`."""

    param: Sort
    result: Sort

    def __post_init__(self) -> None:
        if not is_value_sort(self.param):
            raise TypeError(
                f"FnSort parameter must be a scalar or tuple sort, got {self.param!r}"
            )
        if isinstance(self.result, FnSort):
            raise TypeError(
                f"FnSort result cannot be a function sort, got {self.result!r}"
            )

    def __repr__(self) -> str:
        return f"{self.param!r} -> {self.result!r}"


BOOL = BoolSort()
STRING = StringSort()
INT = IntSort()
DECIMAL = DecimalSort()
FLOAT = FloatSort()
DATE = DateSort()
TIME = TimeSort()
TIMESTAMP = TimestampSort()
TIMESTAMPTZ = TimestampTZSort()
U = USort()


def is_value_sort(sort: Sort) -> bool:
    """Scalar and tuple sorts: the sorts a variable can range over."""
    return isinstance(sort, (ScalarSort, TupleSort))


def same_family(left: Sort, right: Sort) -> bool:
    """Scalar sorts of the same family: equal, or decimals with any parameters, or
    strings of any length."""
    return isinstance(left, ScalarSort) and type(left) is type(right)


def join(left: Sort, right: Sort) -> Sort | None:
    """The sort of a value that is either `left` or `right`, e.g. the result of a
    `Case`: the sort itself if equal, unconstrained Decimal for decimals with
    different parameters, unbounded String for strings of different lengths, and
    None for different families."""
    if left == right:
        return left
    if isinstance(left, DecimalSort) and isinstance(right, DecimalSort):
        return DECIMAL
    if isinstance(left, StringSort) and isinstance(right, StringSort):
        return STRING
    return None


def comparable(left: Sort, right: Sort) -> bool:
    """Scalars of the same family, or tuples whose columns are pairwise comparable."""
    if isinstance(left, TupleSort) and isinstance(right, TupleSort):
        return len(left.columns) == len(right.columns) and all(
            same_family(a, b) for a, b in zip(left.columns, right.columns)
        )
    return same_family(left, right)


def arithmetic_result(operand: Sort) -> Sort:
    """Result sort of arithmetic on a numeric family: decimals become unconstrained."""
    return DECIMAL if isinstance(operand, DecimalSort) else operand
