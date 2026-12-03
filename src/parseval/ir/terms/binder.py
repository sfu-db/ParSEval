"""Variables and the single binder `Lam` (design/uexpr.md §3, §4.1)."""

from __future__ import annotations

from dataclasses import dataclass

from parseval.ir.sorts import FnSort, Sort
from parseval.ir.terms.base import (
    SortError,
    Term,
    computed_sort,
    expect_sort,
    expect_value_sort,
)


@dataclass(frozen=True, slots=True, eq=False)
class BVar(Term):
    """Bound variable: de Bruijn index, 0 = nearest enclosing `Lam`."""

    index: int
    sort: Sort

    def __post_init__(self) -> None:
        if self.index < 0:
            raise ValueError(f"BVar: index must be non-negative, got {self.index}")
        expect_value_sort(self, "sort", self.sort)


@dataclass(frozen=True, slots=True, eq=False)
class FVar(Term):
    """Free variable, identified by name. Of a value sort it stands for a value; of
    any sort, `U` or a bag included, it is a parameter of a rewrite rule
    (design/normalize.md §2.1)."""

    name: str
    sort: Sort


@dataclass(frozen=True, slots=True, eq=False)
class Lam(Term):
    """The only binder: `λ(x : param). body`, with `x` referenced as `BVar(0)` in `body`."""

    param: Sort
    body: Term

    def __post_init__(self) -> None:
        expect_value_sort(self, "param", self.param)
        if isinstance(self.body.sort, FnSort):
            raise SortError(
                f"Lam: body cannot be a function, got sort {self.body.sort!r}"
            )

    @computed_sort
    def sort(self) -> FnSort:
        return FnSort(self.param, self.body.sort)


@dataclass(frozen=True, slots=True, eq=False)
class App(Term):
    """Application `fn(arg)`."""

    fn: Term
    arg: Term

    def __post_init__(self) -> None:
        fn_sort = expect_sort(self, "fn", self.fn, FnSort)
        assert isinstance(fn_sort, FnSort)
        expect_sort(self, "arg", self.arg, fn_sort.param)

    @computed_sort
    def sort(self) -> Sort:
        fn_sort = self.fn.sort
        assert isinstance(fn_sort, FnSort)
        return fn_sort.result
