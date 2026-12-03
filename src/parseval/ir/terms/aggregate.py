"""Aggregates over a bag of values (design/uexpr.md §4.5, §5.2).

Each class has SQL's semantics: NULL elements are skipped; an empty (or all-NULL)
bag gives NULL, except `Count`, which gives 0.
"""

from __future__ import annotations

from dataclasses import dataclass

from parseval.ir.sorts import (
    DECIMAL,
    FLOAT,
    INT,
    FloatSort,
    FnSort,
    NumericSort,
    ScalarSort,
    Sort,
    arithmetic_result,
)
from parseval.ir.terms.base import SortError, Term, computed_sort, expect_bag


@dataclass(frozen=True, slots=True, eq=False)
class Aggregate(Term):
    """Abstract: an aggregate over `bag : FnSort(element, U)`. Its sort is
    `result_sort(element)`, a rule of the class (design/uexpr.md §4.5)."""

    bag: Term

    def __post_init__(self) -> None:
        expect_bag(self, "bag", self.bag)

    @property
    def element(self) -> Sort:
        sort = self.bag.sort
        assert isinstance(sort, FnSort)
        return sort.param

    @computed_sort
    def sort(self) -> Sort:
        return self.result_sort(self.element)

    @classmethod
    def result_sort(cls, element: Sort) -> Sort:
        raise NotImplementedError

    def _expect_element(self, expected: type[Sort]) -> None:
        if not isinstance(self.element, expected):
            raise SortError(
                f"{type(self).__name__}: elements must have sort {expected.__name__}, got {self.element!r}"
            )


@dataclass(frozen=True, slots=True, eq=False)
class Count(Aggregate):
    """Number of non-NULL elements. Over a bag of tuples this is `COUNT(*)`."""

    @classmethod
    def result_sort(cls, element: Sort) -> Sort:
        return INT


@dataclass(frozen=True, slots=True, eq=False)
class Sum(Aggregate):
    def __post_init__(self) -> None:
        Aggregate.__post_init__(self)
        self._expect_element(NumericSort)

    @classmethod
    def result_sort(cls, element: Sort) -> Sort:
        return arithmetic_result(element)


@dataclass(frozen=True, slots=True, eq=False)
class Avg(Aggregate):
    """Over Int or Decimal: unconstrained Decimal. Over Float: Float."""

    def __post_init__(self) -> None:
        Aggregate.__post_init__(self)
        self._expect_element(NumericSort)

    @classmethod
    def result_sort(cls, element: Sort) -> Sort:
        return FLOAT if isinstance(element, FloatSort) else DECIMAL


@dataclass(frozen=True, slots=True, eq=False)
class Min(Aggregate):
    def __post_init__(self) -> None:
        Aggregate.__post_init__(self)
        self._expect_element(ScalarSort)

    @classmethod
    def result_sort(cls, element: Sort) -> Sort:
        return element


@dataclass(frozen=True, slots=True, eq=False)
class Max(Aggregate):
    def __post_init__(self) -> None:
        Aggregate.__post_init__(self)
        self._expect_element(ScalarSort)

    @classmethod
    def result_sort(cls, element: Sort) -> Sort:
        return element
