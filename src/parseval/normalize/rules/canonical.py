"""The canonical order of commutative arguments (design/normalize.md §3.1): sorting is a
permutative rule, applied only when the result is smaller in the term order."""

from __future__ import annotations

from collections.abc import Iterator

from parseval.ir.facts import Facts
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    NEQ3,
    And3,
    NullSafeEQ,
    Or3,
    Term,
    UAdd,
    UMul,
)
from parseval.normalize.order import smaller, term_key
from parseval.normalize.rule import Procedure
from parseval.normalize.rules.common import CONVERSE, one


def _sort(term: Term, facts: Facts) -> Iterator[Term]:
    """Commutative arguments in the term order: the arguments of `+`, `·`, AND and
    OR sorted, the sides of `=`, `<>` and `≡` with the smaller first, and `>`, `≥`
    written as `<`, `≤` (design/normalize.md §3.1)."""
    match term:
        case UAdd(args=args) | UMul(args=args) | And3(args=args) | Or3(args=args):
            ordered = tuple(sorted(args, key=term_key))
            if ordered != args:
                yield from one(term.rebuild(ordered), facts)
        case GT3(left=left, right=right) | GTE3(left=left, right=right):
            yield from one(CONVERSE[type(term)](right, left), facts)
        case (
            EQ3(left=left, right=right)
            | NEQ3(left=left, right=right)
            | NullSafeEQ(left=left, right=right)
        ) if smaller(right, left):
            yield from one(term.rebuild((right, left)), facts)


RULES = (
    Procedure(
        "canonical.sort",
        _sort,
        (UAdd, UMul, And3, Or3, GT3, GTE3, EQ3, NEQ3, NullSafeEQ),
    ),
)
