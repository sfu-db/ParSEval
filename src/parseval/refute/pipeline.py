"""`pipeline`: whether two queries differ on a database of their suites
(design/refute.md §2–§5): both queries' generations taken in turn, their databases
compared as they are made, a difference confirmed by the evaluator and minimized,
and, where a system is given, judged by its rows."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace

from parseval.generate import GIVEN, Generation, Given, generation
from parseval.ir.eval import Database
from parseval.ir.specs import Schema
from parseval.ir.terms import Term
from parseval.refute.minimization import minimized
from parseval.refute.outcomes import as_bags, compared, outcomes
from parseval.refute.refutation import (
    Agrees,
    Counterexample,
    Fails,
    Judgment,
    Refutation,
    Separates,
    System,
    Unrefuted,
)
from parseval.solver import Solvers


def refute(
    q1: Term,
    q2: Term,
    schema: Schema,
    solvers: Solvers,
    given: Given = GIVEN,
    system: System | None = None,
) -> Refutation:
    """A database of `schema` on which `q1` and `q2` differ under what the caller
    `given`, or the coverage of the suites on which they do not (§2, §3, §4), each
    component solved by a solver of its own from `solvers` (`generate.md` §7.4): the
    empty database, then a database from `q1`'s generation and one from `q2`'s in
    turn, until both end. The first untied difference ends it; else the first tied
    one is reported. No tie decides an outcome on the empty database. Where
    `system` is given, it judges each difference instead (`_judged`)."""
    if system is not None:
        return _judged(q1, q2, schema, solvers, given, system)
    empty: Database = {t.name: {} for t in schema.tables}
    found = difference(q1, q2, empty, schema, given)
    if found is not None:
        return found
    generations = [generation(q, schema, solvers, given) for q in (q1, q2)]
    tied: Database | None = None
    for database in _in_turn(generations):
        seen = outcomes(q1, q2, database, schema, given)
        if not seen.differ:
            continue
        if not seen.tied:
            return _confirmed(q1, q2, database, schema, given)
        if tied is None:
            tied = database
    if tied is not None:
        return _confirmed(q1, q2, tied, schema, given)
    return Unrefuted(tuple(b for g in generations for b in g.suite().coverage))


def _judged(
    q1: Term,
    q2: Term,
    schema: Schema,
    solvers: Solvers,
    given: Given,
    system: System,
) -> Refutation:
    """The first difference the system separates the queries on, minimized where it
    separates them on the minimized database, else as found; a difference it does
    not separate is passed over and the search goes on. When the generations end,
    the first difference passed over, else the coverage (§3). Each counterexample
    carries the system's judgment of its database."""
    empty: Database = {t.name: {} for t in schema.tables}
    generations: list[Generation] = []

    def databases() -> Iterator[Database]:
        yield empty
        generations.extend(generation(q, schema, solvers, given) for q in (q1, q2))
        yield from _in_turn(generations)

    bags = as_bags(q1, q2)
    passed: Counterexample | None = None
    for database in databases():
        found = difference(q1, q2, database, schema, given)
        if found is None:
            continue
        judged = _judgment(system, found.database, bags)
        if isinstance(judged, Separates):
            return replace(found, judgment=judged)
        if found.database != database:
            whole = _judgment(system, database, bags)
            if isinstance(whole, Separates):
                seen = outcomes(q1, q2, database, schema, given)
                return Counterexample(database, seen, whole)
        if passed is None:
            passed = replace(found, judgment=judged)
    if passed is not None:
        return passed
    return Unrefuted(tuple(b for g in generations for b in g.suite().coverage))


def _judgment(system: System, database: Database, bags: bool) -> Judgment:
    """What `system` makes of the queries on `database`: their rows compared as the
    evaluator's outcomes are (§2), or its rejection."""
    match system(database):
        case Fails() as fails:
            return fails
        case (left, right):
            if compared(left, bags) != compared(right, bags):
                return Separates((left, right))
            return Agrees((left, right))


def _in_turn(generations: Sequence[Iterator[Database | None]]) -> Iterator[Database]:
    """A step of each generation in turn, until every one ends, and each database a
    step gives (§3, `generate.md` §5.4): no generation waits on another's search."""
    going = list(generations)
    while going:
        for g in list(going):
            try:
                step = next(g)
            except StopIteration:
                going.remove(g)
                continue
            if step is not None:
                yield step


def _confirmed(
    q1: Term, q2: Term, database: Database, schema: Schema, given: Given
) -> Counterexample:
    found = difference(q1, q2, database, schema, given)
    assert found is not None, "a difference seen on a database is one"
    return found


def difference(
    q1: Term, q2: Term, database: Database, schema: Schema, given: Given = GIVEN
) -> Counterexample | None:
    """The minimized difference on `database` under what the caller `given`, if the
    queries differ there and neither fails; kept reading no function point and
    untied when it was (§5)."""
    seen = outcomes(q1, q2, database, schema, given)
    if not seen.differ:
        return None
    confirmed, untied = not seen.points, not seen.tied

    def still_differs(trial: Database) -> bool:
        found = outcomes(q1, q2, trial, schema, given)
        return (
            found.differ
            and not (confirmed and found.points)
            and not (untied and found.tied)
        )

    small = minimized(database, schema, given, still_differs)
    return Counterexample(small, outcomes(q1, q2, small, schema, given))
