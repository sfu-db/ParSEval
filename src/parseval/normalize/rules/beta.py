"""`beta`: applying a `Lam`, reading a column of a row constructor, comparing row
constructors column by column, and a row as the tuple of its columns
(design/normalize.md §3.2; design/laws.md B7)."""

from __future__ import annotations

from collections.abc import Iterator

from parseval.ir.binding import instantiate
from parseval.ir.facts import Facts
from parseval.ir.sorts import TupleSort
from parseval.ir.structure import nary
from parseval.ir.terms import (
    EQ3,
    And3,
    App,
    Attr,
    Lam,
    NullSafeEQ,
    Term,
    Tuple,
)
from parseval.normalize.rule import Procedure
from parseval.normalize.rules.common import one


def _app(term: Term, facts: Facts) -> Iterator[Term]:
    """`App(Lam(b), a)` → `b[a]` (design/normalize.md §3.2)."""
    if isinstance(term, App) and isinstance(term.fn, Lam):
        yield from one(instantiate(term.fn, term.arg), facts)


def _attr(term: Term, facts: Facts) -> Iterator[Term]:
    """`Attr(Tuple(items), i)` → `items[i]` (design/normalize.md §3.2)."""
    if isinstance(term, Attr) and isinstance(term.row, Tuple):
        yield from one(term.row.items[term.index], facts)


def _rows(term: Term, facts: Facts) -> Iterator[Term]:
    """`(a₁, …) ≡ (b₁, …)` → `a₁ ≡ b₁ ∧ …`, and the same for `=`: row values compare
    column by column (design/uexpr.md §4.3)."""
    if isinstance(term, (NullSafeEQ, EQ3)):
        left, right = term.left, term.right
        if isinstance(left, Tuple) and isinstance(right, Tuple):
            parts = [type(term)(a, b) for a, b in zip(left.items, right.items)]
            yield from one(nary(And3, parts), facts)


def _eta(term: Term, facts: Facts) -> Iterator[Term]:
    """`(x.0, …, x.n-1)` → `x` for a row `x` of `n` columns: a row is the tuple of
    its columns (design/laws.md B7)."""
    match term:
        case Tuple(items=(Attr(row=row), *_)) if _columns(row, term.items):
            yield from one(row, facts)


def _columns(row: Term, items: tuple[Term, ...]) -> bool:
    """Whether `items` are the columns of `row`, all of them and in order."""
    sort = row.sort
    return (
        isinstance(sort, TupleSort)
        and len(sort.columns) == len(items)
        and all(
            isinstance(item, Attr) and item.row is row and item.index == i
            for i, item in enumerate(items)
        )
    )


RULES = (
    Procedure("beta.app", _app, (App,)),
    Procedure("beta.attr", _attr, (Attr,)),
    Procedure("beta.rows", _rows, (NullSafeEQ, EQ3)),
    Procedure("beta.eta", _eta, (Tuple,)),
)
