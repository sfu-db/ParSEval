"""`scalar.fold`: an operator on constants replaced by its value, when the evaluator
computes it without reading a parameter (design/normalize.md §3.2): exactly on `Int`,
`Decimal` and temporal sorts, a `Float` operation as one IEEE operation. Reading τ,
`Now()`, ζ, an uninterpreted function, or a partial operation where it fails is
reading a parameter."""

from __future__ import annotations

from collections.abc import Iterator

from parseval.ir.eval import folded
from parseval.ir.facts import Facts
from parseval.ir.sorts import ScalarSort
from parseval.ir.structure import is_constant
from parseval.ir.terms import Term
from parseval.normalize.rule import Procedure
from parseval.normalize.rules.common import one


def _fold(term: Term, facts: Facts) -> Iterator[Term]:
    """An operator on constants → its value, where the evaluator computes it without
    reading a parameter (`eval.folded`; design/normalize.md §3.2)."""
    sort = term.sort
    if not isinstance(sort, ScalarSort) or is_constant(term) or not term.children:
        return
    if not all(is_constant(child) for child in term.children):
        return
    found = folded(term)
    if found is not None:
        yield from one(found, facts)


RULES = (Procedure("scalar.fold", _fold, None),)
