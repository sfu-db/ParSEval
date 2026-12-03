"""`agg.empty`, `exists.empty`: an aggregate and an EXISTS of the empty bag are their
values there (design/normalize.md §3.2; design/laws.md B5)."""

from __future__ import annotations

from collections.abc import Iterator

from parseval.ir.facts import Facts
from parseval.ir.sorts import INT, ScalarSort
from parseval.ir.structure import FALSE
from parseval.ir.terms import (
    Avg,
    Const,
    Count,
    Exists,
    Lam,
    Max,
    Min,
    Nat,
    Null,
    Sum,
    Term,
)
from parseval.normalize.rule import Procedure
from parseval.normalize.rules.common import one


def _aggregate(term: Term, facts: Facts) -> Iterator[Term]:
    """`Count(λx. 0)` → 0; `Sum`, `Avg`, `Min` and `Max` of `λx. 0` → NULL
    (design/normalize.md §3.2)."""
    match term:
        case Count(bag=Lam(body=Nat(value=0))):
            yield from one(Const(0, INT), facts)
        case (
            Sum(bag=Lam(body=Nat(value=0)))
            | Avg(bag=Lam(body=Nat(value=0)))
            | Min(bag=Lam(body=Nat(value=0)))
            | Max(bag=Lam(body=Nat(value=0)))
        ):
            sort = term.sort
            assert isinstance(sort, ScalarSort)
            yield from one(Null(sort), facts)


def _exists(term: Term, facts: Facts) -> Iterator[Term]:
    """`Exists(λx. 0)` → FALSE (design/normalize.md §3.2)."""
    match term:
        case Exists(bag=Lam(body=Nat(value=0))):
            yield from one(FALSE, facts)


RULES = (
    Procedure("agg.empty", _aggregate, (Count, Sum, Avg, Min, Max)),
    Procedure("exists.empty", _exists, (Exists,)),
)
