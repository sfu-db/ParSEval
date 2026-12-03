"""Implicit promotion and casts, PostgreSQL's where a dialect does not read them
otherwise (design/uexpr.md §5.6, §9; design/dialects.md §2)."""

from __future__ import annotations

import functools
from collections.abc import Sequence

from parseval.ir.eval import folded
from parseval.ir.sorts import (
    DECIMAL,
    DateSort,
    DecimalSort,
    FloatSort,
    IntSort,
    NumericSort,
    ScalarSort,
    Sort,
    TemporalSort,
    TimestampSort,
    TimestampTZSort,
    join,
    same_family,
)
from parseval.ir.terms import Cast, Const, Null, SortError, Term, TryCast, Tuple
from parseval.ir.terms.scalar import castable
from parseval.sql.errors import Feature, QueryError, UnsupportedError

_RANK: dict[type[Sort], int] = {
    IntSort: 0,
    DecimalSort: 1,
    FloatSort: 2,
    DateSort: 0,
    TimestampSort: 1,
    TimestampTZSort: 2,
}


def promote(left: ScalarSort, right: ScalarSort) -> ScalarSort:
    """The sort both operands are implicitly cast to: the same family as is (decimals
    of different parameters give unconstrained Decimal), else Int → Decimal →
    Float and Date → Timestamp → TimestampTZ."""
    if same_family(left, right):
        joined = join(left, right)
        assert isinstance(joined, ScalarSort)
        return joined
    for group in (NumericSort, TemporalSort):
        if (
            isinstance(left, group)
            and isinstance(right, group)
            and type(left) in _RANK
            and type(right) in _RANK
        ):
            wider = left if _RANK[type(left)] > _RANK[type(right)] else right
            return DECIMAL if isinstance(wider, DecimalSort) else wider
    # SQLite and MySQL convert between any two families, by rules the IR's sorts do
    # not state; PostgreSQL rejects the query (design/uexpr.md §9).
    raise UnsupportedError(
        Feature.COERCION, f"no implicit conversion between {left!r} and {right!r}"
    )


def scalar(term: Term) -> ScalarSort:
    """The sort of `term`, which must be a scalar."""
    if not isinstance(term.sort, ScalarSort):
        raise SortError(f"expected a scalar, got {term.sort!r}")
    return term.sort


def unify(left: Term, right: Term) -> tuple[Term, Term]:
    """Cast the operands of a comparison or arithmetic to a common family."""
    if isinstance(left, Tuple) and isinstance(right, Tuple):
        if len(left.items) != len(right.items):
            raise QueryError(
                f"cannot compare rows of {len(left.items)} and {len(right.items)} columns"
            )
        pairs = [unify(a, b) for a, b in zip(left.items, right.items)]
        return Tuple(tuple(a for a, _ in pairs)), Tuple(tuple(b for _, b in pairs))
    if not isinstance(left.sort, ScalarSort) or not isinstance(right.sort, ScalarSort):
        if left.sort != right.sort:
            raise QueryError(f"cannot compare {left.sort!r} with {right.sort!r}")
        return left, right
    if same_family(left.sort, right.sort):
        return left, right
    target = promote(left.sort, right.sort)
    return to_family(left, target), to_family(right, target)


def common_sort(sorts: Sequence[ScalarSort]) -> ScalarSort:
    """The sort that alternatives of `sorts` (CASE branches, COALESCE arguments,
    set-operation branches) take: `promote` over all of them."""
    return functools.reduce(promote, sorts)


def common(terms: Sequence[Term]) -> list[Term]:
    """Cast alternatives (CASE branches, COALESCE arguments) to a common family."""
    target = common_sort([scalar(term) for term in terms])
    return [to_family(term, target) for term in terms]


def to_family(term: Term, target: ScalarSort) -> Term:
    """`term` as it is if it is in the family of `target`, else cast to `target`: an
    implicit cast changes the family only (design/uexpr.md §9)."""
    return term if same_family(term.sort, target) else cast(term, target)


def cast(term: Term, target: ScalarSort, kind: type[Cast | TryCast] = Cast) -> Term:
    """`CAST(term AS target)`, or `TRY_CAST` for `kind` `TryCast`, folded for a NULL
    and for a constant (`fold`): the casts of `eval.py` are the only ones, and any
    other is unsupported (design/uexpr.md §5.6, §9)."""
    if term.sort == target:
        return term
    if isinstance(term, Null):
        return Null(target)
    if not castable(term.sort, target):
        raise UnsupportedError(Feature.CAST, f"{term.sort!r} to {target!r}")
    return fold(kind(term, target))


def fold(term: Term) -> Term:
    """`term`, or the constant it evaluates to when its operands are constants and the
    evaluator computes it without a parameter (`folded`): the translator folds the
    casts and negations of literals (design/uexpr.md §9)."""
    if not all(isinstance(child, Const) for child in term.children):
        return term
    found = folded(term)
    return term if found is None else found
