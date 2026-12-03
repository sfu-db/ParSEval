"""Three- and two-valued predicates (design/uexpr.md §4.3, §5.1, §5.5).

Suffix `3`: the result may be UNKNOWN. No suffix: the result is always TRUE or FALSE.
"""

from __future__ import annotations

from dataclasses import dataclass

from parseval.ir.sorts import BOOL, BoolSort, ScalarSort, comparable
from parseval.ir.terms.base import (
    SortError,
    Term,
    computed_sort,
    expect_bag,
    expect_nary,
    expect_sort,
)


def _expect_comparable(owner: Term, left: Term, right: Term) -> None:
    left_sort, right_sort = left.sort, right.sort
    if not comparable(left_sort, right_sort):
        raise SortError(
            f"{type(owner).__name__}: cannot compare {left_sort!r} with {right_sort!r}"
        )


@dataclass(frozen=True, slots=True, eq=False)
class Compare3(Term):
    """Abstract: SQL comparison. UNKNOWN if an operand is NULL; row-value rules on tuples."""

    left: Term
    right: Term

    def __post_init__(self) -> None:
        _expect_comparable(self, self.left, self.right)

    @computed_sort
    def sort(self) -> BoolSort:
        return BOOL


@dataclass(frozen=True, slots=True, eq=False)
class EQ3(Compare3):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class NEQ3(Compare3):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class LT3(Compare3):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class LTE3(Compare3):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class GT3(Compare3):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class GTE3(Compare3):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class Connector3(Term):
    """Abstract: n-ary Kleene connective over at least two Bool arguments."""

    args: tuple[Term, ...]

    def __post_init__(self) -> None:
        expect_nary(self, self.args, BOOL)

    @computed_sort
    def sort(self) -> BoolSort:
        return BOOL


@dataclass(frozen=True, slots=True, eq=False)
class And3(Connector3):
    """Kleene conjunction."""


@dataclass(frozen=True, slots=True, eq=False)
class Or3(Connector3):
    """Kleene disjunction."""


@dataclass(frozen=True, slots=True, eq=False)
class Not3(Term):
    """Kleene negation."""

    arg: Term

    def __post_init__(self) -> None:
        expect_sort(self, "arg", self.arg, BOOL)

    @computed_sort
    def sort(self) -> BoolSort:
        return BOOL


@dataclass(frozen=True, slots=True, eq=False)
class Predicate(Term):
    """Abstract: a Bool term that is never UNKNOWN, so `[Not3(p)] = UNot([p])`."""

    @computed_sort
    def sort(self) -> BoolSort:
        return BOOL


@dataclass(frozen=True, slots=True, eq=False)
class IsNull(Predicate):
    """`arg IS NULL`."""

    arg: Term

    def __post_init__(self) -> None:
        expect_sort(self, "arg", self.arg, ScalarSort)


@dataclass(frozen=True, slots=True, eq=False)
class NullSafeEQ(Predicate):
    """`left IS NOT DISTINCT FROM right`; componentwise on tuples. Used for identity."""

    left: Term
    right: Term

    def __post_init__(self) -> None:
        _expect_comparable(self, self.left, self.right)


@dataclass(frozen=True, slots=True, eq=False)
class Exists(Predicate):
    """TRUE iff some element has positive multiplicity in `bag`."""

    bag: Term

    def __post_init__(self) -> None:
        expect_bag(self, "bag", self.bag)
