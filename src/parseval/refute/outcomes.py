"""`outcomes`: the queries' outcomes on a database (design/refute.md §1, §4) under
`generate`'s parameters (design/generate.md §1), the points of uninterpreted functions
read, and whether τ decides them; a database on which a query fails is no
counterexample. Outcomes and a system's rows compare by one rule (`compared`)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from parseval.generate.parameters import GIVEN, Given, Point, parameters
from parseval.ir.eval import FAILING, Database, Params, Row, Ties, tied_outcome
from parseval.ir.specs import Schema
from parseval.ir.terms import Term, ordered

# A query's result as results compare: the bag of its rows, or their list (§1).
Compared = Counter[Row] | tuple[Row, ...]


@dataclass(frozen=True, slots=True)
class Outcomes:
    """What each query observes on one database (`uexpr.md` §6), the points of
    uninterpreted functions the evaluator read, and whether τ decides an outcome
    (§1)."""

    left: Compared
    right: Compared
    points: tuple[Point, ...]
    tied: bool

    @property
    def differ(self) -> bool:
        """Whether the outcomes differ and neither query reads a failing partial
        operation: a difference within equivalence (§1)."""
        fails = any(name.startswith(FAILING) for name, _ in self.points)
        return self.left != self.right and not fails


def outcomes(
    q1: Term, q2: Term, database: Database, schema: Schema, given: Given = GIVEN
) -> Outcomes:
    """The outcomes of `q1` and `q2` on `database`, a database of `schema`, under what
    the caller `given` (its statement moment and oracle): lists when both are
    ordered, otherwise bags."""
    points: list[Point] = []
    found = parameters(schema, points, given)
    bags = as_bags(q1, q2)
    (left, l_ties), (right, r_ties) = (
        _observed(q, database, found, bags) for q in (q1, q2)
    )
    return Outcomes(
        left,
        right,
        tuple(dict.fromkeys(points)),
        _tied(l_ties, bags) or _tied(r_ties, bags),
    )


def as_bags(q1: Term, q2: Term) -> bool:
    """Whether the queries' results compare as bags: unless both are ordered (§1)."""
    return not (ordered(q1) and ordered(q2))


def compared(result: Mapping[Row, int] | Sequence[Row], bag: bool) -> Compared:
    """A query's result as results compare (§1): the bag of its rows where `bag`,
    else their list. The evaluator gives a bag by its multiplicities, a system its
    rows once per copy; `Counter` reads both."""
    return Counter(result) if bag else tuple(result)


def _observed(
    query: Term, database: Database, found: Params, bag: bool
) -> tuple[Compared, Ties]:
    result, ties = tied_outcome(query, database, found)
    return compared(result, bag), ties


def _tied(ties: Ties, bags: bool) -> bool:
    """Whether τ decides an outcome: the order of a list counts only when lists are
    compared."""
    return ties.cut or (ties.order and not bags)
