"""Pattern parameters and helpers shared by the rules (design/normalize.md §2,
§2.1)."""

from __future__ import annotations

from collections.abc import Iterator

from parseval.ir.facts import Condition, Facts
from parseval.ir.sorts import BOOL, FnSort, U
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    NEQ3,
    Compare3,
    FVar,
    NullSafeEQ,
    Term,
)
from parseval.normalize.pattern import SortParam
from parseval.normalize.rule import holds

T = SortParam("T")
T2 = SortParam("T2")

A = FVar("a", T)
B = FVar("b", T2)
P = FVar("p", BOOL)
REST_BOOL = FVar("rest", BOOL)
E = FVar("e", U)
F = FVar("f", U)
REST = FVar("rest", U)
Q = FVar("q", FnSort(T, U))

# The converse of each comparison: `a θ b` is `b θ' a`.
CONVERSE: dict[type[Term], type[Compare3 | NullSafeEQ]] = {
    LT3: GT3,
    LTE3: GTE3,
    GT3: LT3,
    GTE3: LTE3,
    EQ3: EQ3,
    NEQ3: NEQ3,
    NullSafeEQ: NullSafeEQ,
}


def one(after: Term, facts: Facts, *conditions: Condition) -> Iterator[Term]:
    """The single result of a procedure, where its conditions hold."""
    if holds(conditions, facts):
        yield after
