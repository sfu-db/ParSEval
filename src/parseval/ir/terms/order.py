"""Ordering and LIMIT (design/uexpr.md §4.6, §5.3), and which queries are ordered and the
bag an ordered one observes (§6)."""

from __future__ import annotations

from dataclasses import dataclass

from parseval.ir.sorts import INT, FnSort, ScalarSort, TupleSort, U
from parseval.ir.terms.base import (
    SortError,
    Term,
    computed_sort,
    expect_index,
    expect_nonempty,
    expect_sort,
    expect_tuple_bag,
)
from parseval.ir.terms.binder import App, BVar, Lam
from parseval.ir.terms.logic import NullSafeEQ, Predicate
from parseval.ir.terms.scalar import Attr, Tuple
from parseval.ir.terms.semiring import Indicator, Sigma, UMul


@dataclass(frozen=True, slots=True, eq=False)
class SortKey(Term):
    """Abstract: a sort key `key : FnSort(W, scalar)` over wide rows. Its sort is the key's sort."""

    key: Term
    nulls_first: bool

    def __post_init__(self) -> None:
        key_sort = expect_sort(self, "key", self.key, FnSort)
        assert isinstance(key_sort, FnSort)
        if not isinstance(key_sort.param, TupleSort) or not isinstance(
            key_sort.result, ScalarSort
        ):
            raise SortError(
                f"{type(self).__name__}: key must map a tuple to a scalar, got {key_sort!r}"
            )

    @computed_sort
    def sort(self) -> FnSort:
        sort = self.key.sort
        assert isinstance(sort, FnSort)
        return sort


@dataclass(frozen=True, slots=True, eq=False)
class Asc(SortKey):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class Desc(SortKey):
    pass


@dataclass(frozen=True, slots=True, eq=False)
class OrderBy(Term):
    """Orders the wide rows of `bag : FnSort(W, U)` by `keys` and exposes the first
    `visible` columns. As a bag: `OrderBy(B, keys, visible)(t) = Σ_w B(w)·[w[:visible] ≡ t]`."""

    bag: Term
    keys: tuple[SortKey, ...]
    visible: int

    def __post_init__(self) -> None:
        wide = expect_tuple_bag(self, "bag", self.bag)
        expect_nonempty(self, "keys", self.keys)
        for i, key in enumerate(self.keys):
            if key.sort.param != wide:
                raise SortError(
                    f"OrderBy: keys[{i}] ranges over {key.sort.param!r}, but rows are {wide!r}"
                )
        expect_index(self, "visible", self.visible, 1, len(wide.columns))

    @computed_sort
    def sort(self) -> FnSort:
        bag_sort = self.bag.sort
        assert isinstance(bag_sort, FnSort) and isinstance(bag_sort.param, TupleSort)
        return FnSort(TupleSort(bag_sort.param.columns[: self.visible]), U)


@dataclass(frozen=True, slots=True, eq=False)
class Limit(Term):
    """The window `[offset, offset + count)` of the ordered rows of `bag`. Over a plain
    bag, every row ties (design/uexpr.md §5.3)."""

    bag: Term
    count: Term
    offset: Term

    def __post_init__(self) -> None:
        expect_tuple_bag(self, "bag", self.bag)
        expect_sort(self, "count", self.count, INT)
        expect_sort(self, "offset", self.offset, INT)

    @computed_sort
    def sort(self) -> FnSort:
        sort = self.bag.sort
        assert isinstance(sort, FnSort)
        return sort


@dataclass(frozen=True, slots=True, eq=False)
class TieBreak(Predicate):
    """TRUE iff `left` comes before `right` under the tie-breaker τ, a strict total
    order on the rows of each tuple sort, universally quantified (design/uexpr.md §5.3).
    Identical rows are never before each other."""

    left: Term
    right: Term

    def __post_init__(self) -> None:
        if (
            not isinstance(self.left.sort, TupleSort)
            or self.left.sort != self.right.sort
        ):
            raise SortError(
                f"TieBreak: needs two rows of one tuple sort, got {self.left.sort!r} and {self.right.sort!r}"
            )


# ---- ordered queries ------------------------------------------------------------------


def ordered(query: Term) -> bool:
    """Whether the query observes a list: its top is an `OrderBy`, or a `Limit` directly
    over one (design/uexpr.md §6)."""
    return isinstance(query, OrderBy) or (
        isinstance(query, Limit) and isinstance(query.bag, OrderBy)
    )


def unordered(query: Term) -> Term:
    """The closed query `query` as the bag it observes (design/uexpr.md §4.6, §6): an
    `OrderBy(B, keys, visible)` is `λt. Σ_w B(w)·[w[:visible] ≡ t]`, or `B` when it
    hides no column; any other query is its own bag."""
    if not isinstance(query, OrderBy):
        return query
    wide = query.bag.sort
    shown = query.sort.param
    assert isinstance(wide, FnSort) and isinstance(wide.param, TupleSort)
    if query.visible == len(wide.param.columns):
        return query.bag
    w, t = BVar(0, wide.param), BVar(1, shown)
    columns = Tuple(tuple(Attr(w, i) for i in range(query.visible)))
    body = UMul((App(query.bag, w), Indicator(NullSafeEQ(columns, t))))
    return Lam(shown, Sigma(Lam(wide.param, body)))
