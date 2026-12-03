"""`main`: the public API (design/api.md): `disprove` for two queries, `instantiate_db`
and `coverage` for one, each over SQL text, a schema's DDL and a dialect, as
ParSEval's are, with no time limits. `disprove` gives a verdict, an error and a
proof; `instantiate_db` a suite's databases, their `INSERT` statements and what
became of each branch; `coverage` how many of a query's branches a database covers.
Given a connection string, a database system (`db_manager`) judges the
counterexamples, runs the suite, and answers each branch's probe on a database as it
is. A fault in the input raises a `ParsevalError` (design/api.md §2)."""

from __future__ import annotations

from collections import Counter as Bag
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from fractions import Fraction
from typing import Literal

from sqlglot import exp

from parseval import refute
from parseval.cover import BranchCoverage, CoverageResult, coverage
from parseval.db_manager import DatabaseManager, DDLError, Fetched, Rejected
from parseval.generate import GIVEN, Answer, Given, Oracle, Suite, generate
from parseval.ir import values
from parseval.ir.eval import Database, Value
from parseval.ir.printer import pretty
from parseval.ir.sorts import ScalarSort
from parseval.ir.specs import ParsevalError, Schema, SchemaError
from parseval.ir.terms import Term, UninterpretedFunc, value_problem
from parseval.refute.outcomes import Compared
from parseval.solver import Z3Adapter
from parseval.sql import (
    QueryError,
    UnsupportedError,
    UserFunction,
    read_schema,
    translate,
    without_shared_ranking,
)
from parseval.sql.dump import dump
from parseval.sql.names import Namespace
from parseval.sql.printer import sql_literal

__all__ = [
    "BranchCoverage",
    "BranchStatus",
    "Counterexample",
    "CoverageResult",
    "DDLError",
    "GenerationResult",
    "ParsevalError",
    "QueryError",
    "RunResult",
    "SchemaError",
    "UnsupportedError",
    "UserFunction",
    "Verdict",
    "coverage",
    "disprove",
    "instantiate_db",
]

# What `disprove` concludes of two queries (design/api.md §3): a counterexample that
# shows them apart; none found, or not translated; not a query.
Verdict = Literal["NEQ", "UNKNOWN", "SYNTAX_ERROR"]
Row = tuple[object, ...]
Tables = dict[str, list[Row]]  # each table's rows by its name, a row once per copy


@dataclass(frozen=True, slots=True)
class Counterexample:
    """A database the queries differ on (design/api.md §3): its tables, each query's
    rows on it, None where the system rejects a query there, and its `INSERT`
    statements."""

    tables: Tables
    results: tuple[list[Row], list[Row]] | None
    inserts: str


@dataclass(frozen=True, slots=True)
class RunResult:
    """`disprove`'s verdict, why it is not `NEQ`, and the database that shows
    it where there is one (design/api.md §3)."""

    verdict: Verdict
    error: str | None = None
    proof: Counterexample | None = None


@dataclass(frozen=True, slots=True)
class BranchStatus:
    """A branch of a query, as text (design/api.md §4): the kind of its decision, which
    outcome, what became of it, and its context printed (design/generate.md §3)."""

    decision: str
    outcome: str
    status: str
    condition: str


@dataclass(frozen=True, slots=True)
class GenerationResult:
    """A query's suite (design/api.md §4, design/generate.md §5): its databases, the empty
    one first, each one's `INSERT` statements, what became of each branch, and with a
    connection the query's rows on each database, or the system's error there."""

    databases: tuple[Tables, ...]
    inserts: tuple[str, ...]
    coverage: tuple[BranchStatus, ...]
    results: tuple[list[Row] | str, ...] | None = None


# ---- disprove -------------------------------------------------------------------------


def disprove(
    q1: str,
    q2: str,
    schema: str,
    dialect: str,
    connection: str | None = None,
    functions: Sequence[UserFunction] = (),
) -> RunResult:
    """The verdict on `q1` and `q2` over databases of the DDL `schema`, all read in
    `dialect`, a final `ORDER BY` and `LIMIT` both share stripped, by `refute`; with
    a `connection`, the URL of a
    database system, one connection to it for the pair, the statement moment its
    clock gives, and a counterexample judged by the queries' rows there (design/api.md
    §3); `functions`, the caller's, given their meanings (§6). A schema parseval
    cannot read raises `SchemaError`, one the system rejects `DDLError` (§2)."""
    read = read_schema(schema, dialect, functions)
    try:
        compared = without_shared_ranking(q1, q2, dialect)
    except QueryError as error:
        return RunResult("SYNTAX_ERROR", error=str(error))
    if connection is None:
        return _judged(compared, read, None)
    with DatabaseManager(connection, schema, read) as manager:
        return _judged(compared, read, manager)


def _judged(
    compared: tuple[str, str],
    schema: Schema,
    manager: DatabaseManager | None,
) -> RunResult:
    """The verdict on the queries `compared`, in `manager`'s system where there is
    one: the queries it rejects on an empty database, read first, and its moment and
    values of functions (`given_by`)."""
    given = GIVEN
    if manager is not None:
        rejected = _run(manager, _empty(schema), compared)
        if isinstance(rejected, str):
            return RunResult("SYNTAX_ERROR", error=rejected)
        given = given_by(manager, schema)
    terms: list[Term] = []
    for sql in compared:
        try:
            terms.append(translate(sql, schema))
        except QueryError as error:
            return RunResult("SYNTAX_ERROR", error=str(error))
        except UnsupportedError as error:
            return RunResult("UNKNOWN", error=f"not translated: {error}")
    left, right = terms
    system = None if manager is None else _system(manager, compared)
    match refute.refute(left, right, schema, Z3Adapter, given, system):
        case refute.Unrefuted():
            return RunResult("UNKNOWN", error="no counterexample found")
        case refute.Counterexample() as found:
            return _counterexample(found, schema)


def _system(manager: DatabaseManager, queries: tuple[str, str]) -> refute.System:
    """Both `queries`' rows on a database in `manager`'s system, or `Fails` where it
    rejects one: the system `refute` judges its differences in (design/refute.md §2)."""

    def run(database: Database) -> tuple[Fetched, Fetched] | refute.Fails:
        found = _run(manager, database, queries)
        if isinstance(found, str):
            return refute.Fails(found)
        first, second = found
        return first, second

    return run


def _counterexample(found: refute.Counterexample, schema: Schema) -> RunResult:
    """The verdict a counterexample shows, with it (design/api.md §3, design/refute.md §1,
    §3): judged by a system, `NEQ` where it separates the queries, else `UNKNOWN` with
    its rows or its error; without one, `NEQ` where it holds as it is, else
    `UNKNOWN`."""
    verdict: Verdict
    error: str | None
    results: tuple[list[Row], list[Row]] | None
    match found.judgment:
        case refute.Separates(rows=(first, second)):
            verdict, error, results = "NEQ", None, (list(first), list(second))
        case refute.Agrees(rows=(first, second)):
            verdict, results = "UNKNOWN", (list(first), list(second))
            error = "the system gives both queries the same rows on every difference"
        case refute.Fails(error=rejected):
            verdict, results = "UNKNOWN", None
            error = f"a query fails on the counterexample: {rejected}"
        case None:
            outcomes = found.outcomes
            results = (_rows(outcomes.left), _rows(outcomes.right))
            if not found.confirmed:
                verdict = "UNKNOWN"
                error = "the difference reads an uninterpreted function"
            elif outcomes.tied:
                verdict = "UNKNOWN"
                error = (
                    "the difference depends on how the system breaks ties of an order"
                )
            else:
                verdict, error = "NEQ", None
    database = found.database
    proof = Counterexample(_tables(database, schema), results, dump(database, schema))
    return RunResult(verdict, error=error, proof=proof)


# ---- instantiate_db -------------------------------------------------------------------


def instantiate_db(
    sql: str,
    schema: str,
    dialect: str,
    connection: str | None = None,
    functions: Sequence[UserFunction] = (),
) -> GenerationResult:
    """The suite of databases of the DDL `schema` generated for `sql`, all read in
    `dialect`, with each database's `INSERT` statements and what became of each
    branch; with a `connection`, the URL of a database system, the suite grown at
    the moment its clock gives, and the query's rows on each database there, or the
    system's error (design/api.md §4); `functions`, the caller's, given their meanings
    (§6). A schema parseval cannot read raises
    `SchemaError`, one the system rejects `DDLError`; a query that is no query
    `QueryError`, one parseval does not translate `UnsupportedError` (§2)."""
    read = read_schema(schema, dialect, functions)
    query = translate(sql, read)
    if connection is None:
        return _generated(generate(query, read, Z3Adapter), read, None)
    with DatabaseManager(connection, schema, read) as manager:
        suite = generate(query, read, Z3Adapter, given_by(manager, read))
        runs = [_run(manager, database, (sql,)) for database in suite.databases]
    results = tuple(run if isinstance(run, str) else run[0] for run in runs)
    return _generated(suite, read, results)


def _generated(
    suite: Suite,
    schema: Schema,
    results: tuple[list[Row] | str, ...] | None,
) -> GenerationResult:
    return GenerationResult(
        tuple(_tables(d, schema) for d in suite.databases),
        tuple(dump(d, schema) for d in suite.databases),
        tuple(
            BranchStatus(
                branch.decision.kind.value,
                branch.outcome.value,
                status.value,
                pretty(suite.decisions.target(branch).condition),
            )
            for branch, status in suite.coverage
        ),
        results,
    )


# ---- the system -----------------------------------------------------------------------


def _run(
    manager: DatabaseManager, database: Database, queries: tuple[str, ...]
) -> tuple[Fetched, ...] | str:
    """Each of `queries`' rows on `database` in `manager`'s system, or the system's
    error where it rejects one (design/api.md §5)."""
    try:
        return manager.run(database, queries)
    except Rejected as error:
        return str(error)


def given_by(manager: DatabaseManager, schema: Schema) -> Given:
    """What `manager`'s system gives the evaluation: its statement moment, and its
    values of the functions no meaning states (design/api.md §3, §6)."""
    return Given(_moment(manager, schema), _oracle(manager, schema))


def _oracle(manager: DatabaseManager, schema: Schema) -> Oracle:
    """The system's value of a function at a point, `SELECT f(v₁, …)` on its empty
    database, asked once per point (design/api.md §6). A call with settings, or of a
    bag, has no such call; one the system rejects, or whose value is not of the
    call's sort, answers nothing."""
    answers: dict[tuple[UninterpretedFunc, tuple[Value, ...]], Answer | None] = {}

    def ask(f: UninterpretedFunc, args: tuple[Value, ...]) -> Answer | None:
        if f.options or not all(isinstance(a.sort, ScalarSort) for a in f.args):
            return None
        if (f, args) not in answers:
            answers[f, args] = _asked(manager, schema, f, args)
        return answers[f, args]

    return ask


def _asked(
    manager: DatabaseManager,
    schema: Schema,
    f: UninterpretedFunc,
    args: tuple[Value, ...],
) -> Answer | None:
    dialect = schema.dialect or None
    call = exp.func(f.name, *(sql_literal(a) for a in args), dialect=dialect)
    found = _run(manager, _empty(schema), (exp.select(call).sql(dialect),))
    if isinstance(found, str):
        return None
    ((value,),) = found[0]
    return _held(value, f.sort)


def _held(value: object, sort: ScalarSort) -> Answer | None:
    """A system's value as the evaluator holds it at `sort` (design/api.md §6): NULL;
    text read in the sort, as SQLite gives a date; a value of the sort as it is; any
    other, no answer."""
    match value:
        case None:
            return Answer(None)
        case str():
            found = values.read(value, sort)
        case bool() | int() | float() | Fraction() | date() | time():
            found = value if value_problem(value, sort) is None else None
        case _:
            return None
    return None if found is None else Answer(found)


# The statement moment, as every system reads it.
_MOMENT = "SELECT CURRENT_TIMESTAMP"


def _moment(manager: DatabaseManager, schema: Schema) -> datetime:
    """The system's statement moment, in UTC (design/api.md §3)."""
    (rows,) = manager.run(_empty(schema), (_MOMENT,))
    return _utc(rows[0][0])


def _utc(value: object) -> datetime:
    """A system's moment in UTC: SQLite's text, PostgreSQL's moment with its zone,
    MySQL's without one, taken as UTC."""
    match value:
        case datetime() if value.tzinfo is not None:
            return value.astimezone(UTC)
        case datetime():
            return value.replace(tzinfo=UTC)
        case str():
            return datetime.fromisoformat(value).replace(tzinfo=UTC)
    raise TypeError(f"not a moment: {value!r}")


# ---- values out -----------------------------------------------------------------------


def _tables(database: Database, schema: Schema) -> Tables:
    """`database`'s rows by table, a row once per copy, each table named as the
    schema names it without the dialect's default schema (design/api.md §3)."""
    default = Namespace.of(schema.dialect or None).db
    found: Tables = {}
    for table in schema.tables:
        path = table.name[1:] if table.name[0] == default else table.name
        bag = database[table.name]
        found[".".join(path)] = [row for row, n in bag.items() for _ in range(n)]
    return found


def _rows(outcome: Compared) -> list[Row]:
    """An evaluator's outcome as rows: a bag's rows once per copy, a list's in its
    order (design/uexpr.md §6)."""
    match outcome:
        case Bag():
            return list(outcome.elements())
        case tuple():
            return list(outcome)


def _empty(schema: Schema) -> Database:
    return {table.name: {} for table in schema.tables}
