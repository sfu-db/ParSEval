"""`cover`: how many of a query's branches a database covers, as it is
(design/coverage.md §2): each branch with its context as the run reads it (`contexts`),
printed as a probe in the database's dialect (`sql.printer`) and answered by its
system (`db_manager`). Above `generate`, which never reads a system
(design/generate.md §2); `main` re-exports `coverage`, its public part."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from parseval.db_manager import ExistingDatabase, Rejected
from parseval.generate.decisions.context import read_context
from parseval.generate.decisions.outcomes import Branch
from parseval.generate.decisions.walk import Decisions
from parseval.ir.facts import Facts
from parseval.ir.specs import Schema
from parseval.ir.terms import Term
from parseval.normalize.strategy import spnf
from parseval.sql import UserFunction, read_schema, translate
from parseval.sql.errors import Unprobed
from parseval.sql.printer import Probes

__all__ = ["BranchCoverage", "CoverageResult", "contexts", "coverage"]

# What a database does with a branch (design/coverage.md §2): its probe answers true or
# false; the printer has no SQL for it; the system rejects its probe.
Covering = Literal["covered", "not covered", "unprobed", "rejected"]


@dataclass(frozen=True, slots=True)
class BranchCoverage:
    """A branch of a query on a database (design/coverage.md §2): the kind of its
    decision, which outcome, what the database does with it, its probe, and the
    reason where it is unprobed or rejected."""

    decision: str
    outcome: str
    status: Covering
    probe: str | None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class CoverageResult:
    """How many of a query's branches a database covers (design/coverage.md §2): every
    branch, those covered, those with no probe, those whose probe the system
    rejects, and each branch."""

    branches: int
    covered: int
    unprobed: int
    rejected: int
    statuses: tuple[BranchCoverage, ...]


def coverage(
    sql: str,
    schema: str,
    dialect: str,
    connection: str,
    functions: Sequence[UserFunction] = (),
) -> CoverageResult:
    """How many branches of `sql` the database at `connection` covers, as it is: the
    DDL `schema` and `sql` read in `dialect`, each branch's context printed as a
    probe and answered by the system, on one connection, nothing loaded
    (design/coverage.md §2); `functions`, the caller's (design/api.md §6). A schema
    parseval cannot read raises `SchemaError`; a query that is no query
    `QueryError`, one parseval does not translate `UnsupportedError` (§2)."""
    read = read_schema(schema, dialect, functions)
    query = translate(sql, read)
    probes = Probes(read)
    statuses: list[BranchCoverage] = []
    with ExistingDatabase(connection) as system:
        for branch, context in contexts(query, read):
            decision, outcome = branch.decision.kind.value, branch.outcome.value
            try:
                probe = probes.probe(context)
            except Unprobed as unprobed:
                found = BranchCoverage(
                    decision, outcome, "unprobed", None, str(unprobed)
                )
                statuses.append(found)
                continue
            statuses.append(BranchCoverage(decision, outcome, *_answer(system, probe)))
    count = Counter(s.status for s in statuses)
    return CoverageResult(
        len(statuses),
        count["covered"],
        count["unprobed"],
        count["rejected"],
        tuple(statuses),
    )


def _answer(system: ExistingDatabase, probe: str) -> tuple[Covering, str, str | None]:
    """What `system` answers `probe`: covered where it is true, rejected with the
    system's error (design/coverage.md §4)."""
    try:
        (rows,) = system.run((probe,))
    except Rejected as rejected:
        return "rejected", probe, rejected.error
    ((answer,),) = rows
    if answer is None:
        # A probe is two-valued (design/coverage.md §3.2): NULL is a printer's error.
        raise ValueError(f"a probe answered NULL: {probe}")
    return ("covered" if answer else "not covered"), probe, None


def contexts(q: Term, schema: Schema) -> tuple[tuple[Branch, Term], ...]:
    """Every branch of the query `q` over `schema`, the productive one first, each with
    its context as the run reads it: the path and the outcome, without the
    definitions nothing else reads (`read_context`; design/coverage.md §3.1). A
    database covers a branch exactly where its context is `1` (design/generate.md
    §4.2)."""
    facts = Facts(schema)
    decisions = Decisions(spnf(q, facts), facts)
    productive = decisions.productive
    branches = [*([productive] if productive is not None else []), *decisions.branches]
    return tuple((b, read_context(decisions.target(b).condition)) for b in branches)
