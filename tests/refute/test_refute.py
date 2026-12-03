"""`refute` and `check` (design/refute.md §1–§5): a counterexample meets the schema
and makes the evaluator differ, its dump makes SQLite differ the same way, a
difference that reads an uninterpreted function is a candidate, one that needs a
failing operation is none, one no tie decides comes first, and an equivalent pair
is unrefuted."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterator

import pytest
from rst import RS_DDL, SCHEMA, R, query

from parseval.generate import Answer, Given, parameters
from parseval.generate.instance.integrity import valid
from parseval.ir.eval import Database, Value
from parseval.ir.sorts import INT
from parseval.ir.terms import Null, UninterpretedFunc
from parseval.refute import (
    Agrees,
    Counterexample,
    Fails,
    Separates,
    Unrefuted,
    refute,
)
from parseval.refute.outcomes import compared, outcomes
from parseval.refute.pipeline import _in_turn, difference
from parseval.refute.refutation import Rows
from parseval.solver import Z3Adapter
from parseval.sql import read_schema, translate
from parseval.sql.dump import dump

DIFFERENT = [
    ("SELECT a FROM r WHERE b > 1", "SELECT a FROM r WHERE b >= 1"),
    (
        "SELECT a FROM r WHERE b NOT IN (SELECT b FROM s)",
        "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    ),
    ("SELECT SUM(b) FROM r", "SELECT COALESCE(SUM(b), 0) FROM r"),
    ("SELECT b FROM s", "SELECT DISTINCT b FROM s"),
    (
        "SELECT a FROM r UNION ALL SELECT b FROM s",
        "SELECT a FROM r UNION SELECT b FROM s",
    ),
    # One branch of design/generate.md §3.3 and §3.4 each: a disjunct TRUE with the
    # others FALSE, a HAVING threshold, a row unmatched by a join, and more rows
    # than a LIMIT shows.
    ("SELECT c FROM r WHERE b = 1 OR c = 2", "SELECT c FROM r WHERE b = 1"),
    (
        "SELECT b FROM s GROUP BY b HAVING COUNT(*) > 2",
        "SELECT b FROM s GROUP BY b HAVING COUNT(*) > 3",
    ),
    (
        "SELECT r.a FROM r JOIN s ON r.b = s.b",
        "SELECT r.a FROM r LEFT JOIN s ON r.b = s.b",
    ),
    # On a NOT NULL key: the queries are PostgreSQL's, which orders NULLs last, and
    # SQLite, which checks the dump, orders them first.
    ("SELECT a FROM r ORDER BY a LIMIT 1", "SELECT a FROM r ORDER BY a LIMIT 2"),
    # The values an aggregate reads: a NULL, and two equal ones.
    ("SELECT COUNT(c) FROM s", "SELECT COUNT(*) FROM s"),
    ("SELECT COUNT(c) FROM s", "SELECT COUNT(DISTINCT c) FROM s"),
    # A condition in the SELECT list (`generate.md` §3.3): its boundary, its UNKNOWN.
    ("SELECT b > 5 FROM r", "SELECT b >= 5 FROM r"),
    ("SELECT c = 1 FROM s", "SELECT c IS NOT DISTINCT FROM 1 FROM s"),
    # An aggregate over a bag under a LIMIT, whose rows the machine concretizes.
    (
        "SELECT COUNT(t.b) FROM (SELECT b FROM s ORDER BY c LIMIT 2) t",
        "SELECT COUNT(t.b) FROM (SELECT b FROM s ORDER BY c LIMIT 3) t",
    ),
]

SAME = [
    ("SELECT a FROM r WHERE b > 1", "SELECT a FROM r WHERE 1 < b"),
    (
        "SELECT COUNT(*) FROM r WHERE b IN (SELECT b FROM s)",
        "SELECT COUNT(*) FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    ),
    # A WHERE on the padded side makes an outer join inner.
    (
        "SELECT COUNT(*) FROM r LEFT JOIN s ON r.b = s.b WHERE s.c = 1",
        "SELECT COUNT(*) FROM r JOIN s ON r.b = s.b WHERE s.c = 1",
    ),
]


def _refute(q1: str, q2: str):
    return refute(query(q1), query(q2), SCHEMA, Z3Adapter)


@pytest.mark.parametrize(("q1", "q2"), DIFFERENT)
def test_a_counterexample_meets_the_schema_and_makes_the_queries_differ(
    q1: str, q2: str
) -> None:
    found = _refute(q1, q2)
    assert isinstance(found, Counterexample)
    assert valid(found.database, SCHEMA, parameters(SCHEMA))
    seen = outcomes(query(q1), query(q2), found.database, SCHEMA)
    assert seen.differ and not seen.points


SQLITE = read_schema(RS_DDL, "sqlite")


@pytest.mark.parametrize(("q1", "q2"), DIFFERENT)
def test_the_dump_makes_sqlite_differ_the_same_way(q1: str, q2: str) -> None:
    """A counterexample over the schema read as SQLite, dumped in SQLite's dialect,
    gives SQLite the outcomes the evaluator gave (design/generate.md §9)."""
    found = refute(translate(q1, SQLITE), translate(q2, SQLITE), SQLITE, Z3Adapter)
    assert isinstance(found, Counterexample)
    connection = sqlite3.connect(":memory:")
    connection.executescript(RS_DDL)
    connection.executescript(dump(found.database, SQLITE))
    assert not found.outcomes.tied
    for q, seen in ((q1, found.outcomes.left), (q2, found.outcomes.right)):
        rows = connection.execute(q).fetchall()
        # An ordered query's outcome is its list of rows; any other's, its bag.
        assert (tuple(rows) if isinstance(seen, tuple) else Counter(rows)) == seen


def test_a_join_that_drops_one_column_of_a_key_is_refuted() -> None:
    """A row of `v` that matches a row of `u` on `x` and on no row on `y`: the
    unmatched branch of one atom of a two-column join (`generate.md` §3.4)."""
    q1 = "SELECT v.k FROM v JOIN u ON v.ux = u.x AND v.uy = u.y"
    q2 = "SELECT v.k FROM v JOIN u ON v.ux = u.x"
    found = _refute(q1, q2)
    assert isinstance(found, Counterexample)
    assert valid(found.database, SCHEMA, parameters(SCHEMA))
    assert outcomes(query(q1), query(q2), found.database, SCHEMA).differ


# The first row by b against the largest a of the rows with the least b: on two rows
# tied on b they differ as τ decides; on no rows, by the NULL of MAX.
FIRST, LARGEST = (
    "SELECT a FROM r ORDER BY b LIMIT 1",
    "SELECT MAX(a) FROM r WHERE b = (SELECT MIN(b) FROM r)",
)
TIED = {**{t.name: {} for t in SCHEMA.tables}, R: {(1, 0, 0): 1, (2, 0, 0): 1}}


def test_a_difference_only_a_tie_decides_is_marked() -> None:
    found = difference(query(FIRST), query(LARGEST), TIED, SCHEMA)
    assert isinstance(found, Counterexample) and found.outcomes.tied


@pytest.mark.parametrize(("q1", "q2"), SAME, ids=[p[1] for p in SAME])
def test_an_equivalent_pair_is_unrefuted(q1: str, q2: str) -> None:
    assert isinstance(_refute(q1, q2), Unrefuted)


def test_a_difference_that_reads_an_uninterpreted_function_is_unconfirmed() -> None:
    found = _refute(
        "SELECT a FROM r WHERE UPPER(CAST(b AS VARCHAR)) = 'A'", "SELECT a FROM r"
    )
    assert isinstance(found, Counterexample) and not found.confirmed
    assert {name for name, _ in found.outcomes.points} == {"UPPER"}


def test_a_difference_only_a_failing_operation_shows_is_no_counterexample() -> None:
    """`a / b` and `a / NULLIF(b, 0)` differ only where `b = 0`, where the first
    fails: outside equivalence (design/uexpr.md §5.4)."""
    found = _refute("SELECT a / b FROM r", "SELECT a / NULLIF(b, 0) FROM r")
    assert not isinstance(found, Counterexample)


def test_refute_tells_not_in_from_not_exists() -> None:
    """On a NULL `b`, `NOT IN` keeps no row and `NOT EXISTS` keeps it."""
    q1 = query("SELECT a FROM r WHERE b NOT IN (SELECT b FROM s)")
    q2 = query("SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.b = r.b)")
    assert isinstance(refute(q1, q2, SCHEMA, Z3Adapter), Counterexample)


def test_a_generation_whose_search_does_not_end_holds_no_other() -> None:
    """`refute` takes a step of each generation in turn, so a generation whose
    steps never give a database, a search that does not end, lets the other give
    every one of its own (refute.md §3, generate.md §5.4)."""
    database: Database = {R: {}}

    def searching() -> Iterator[Database | None]:
        while True:
            yield None

    def giving() -> Iterator[Database | None]:
        yield None
        yield database

    steps = _in_turn([searching(), giving()])
    assert next(steps) is database


# ---- a system judging the search ----


SAME_ROWS: tuple[Rows, Rows] = ([(1,)], [(1,)])
APART_ROWS: tuple[Rows, Rows] = ([(1,)], [(2,)])


def test_a_difference_the_system_does_not_separate_is_passed_over() -> None:
    """A system that separates the queries on no database but the third it is asked
    about: `refute` searches on, and gives that one with the system's rows
    (design/refute.md §3)."""
    q1, q2 = DIFFERENT[0]
    asked: list[Database] = []

    def system(database: Database) -> tuple[Rows, Rows] | Fails:
        asked.append(database)
        return APART_ROWS if len(asked) == 3 else SAME_ROWS

    found = refute(query(q1), query(q2), SCHEMA, Z3Adapter, system=system)
    assert isinstance(found, Counterexample)
    assert found.judgment == Separates(APART_ROWS)
    assert len(asked) == 3 and found.database == asked[-1]
    assert outcomes(query(q1), query(q2), found.database, SCHEMA).differ


@pytest.mark.parametrize(
    ("answer", "judgment"),
    [(SAME_ROWS, Agrees(SAME_ROWS)), (Fails("rejected"), Fails("rejected"))],
    ids=["agrees", "fails"],
)
def test_where_the_system_separates_no_difference_the_first_is_given(
    answer: tuple[Rows, Rows] | Fails, judgment: Agrees | Fails
) -> None:
    """A system that separates the queries on no database: when the generations
    end, the first difference passed over, with the system's judgment of it
    (design/refute.md §3)."""
    q1, q2 = DIFFERENT[0]
    asked: list[Database] = []

    def system(database: Database) -> tuple[Rows, Rows] | Fails:
        asked.append(database)
        return answer

    found = refute(query(q1), query(q2), SCHEMA, Z3Adapter, system=system)
    assert isinstance(found, Counterexample) and len(asked) > 1
    assert found.database == asked[0] and found.judgment == judgment


def test_a_system_s_rows_compare_as_outcomes_do() -> None:
    """As bags unless both queries are ordered; the evaluator's bag by its
    multiplicities and a system's rows once per copy compare alike (design/refute.md
    §2)."""
    assert compared([(1,), (2,)], bag=True) == compared([(2,), (1,)], bag=True)
    assert compared([(1,), (2,)], bag=False) != compared([(2,), (1,)], bag=False)
    assert compared([(1,)], bag=True) != compared([(1,), (1,)], bag=True)
    assert compared({(1,): 2}, bag=True) == compared([(1,), (1,)], bag=True)


# ---- an oracle for the functions no meaning states ----


def _sign(f: UninterpretedFunc, args: tuple[Value, ...]) -> Answer | None:
    """`SIGN`'s value, as a system would give it; no answer for any other function."""
    if f.name != "SIGN" or args[0] is None:
        return None
    (x,) = args
    return Answer(float((x > 0) - (x < 0)))


def test_an_oracles_answer_is_read_in_place_of_the_default() -> None:
    """An answered point reads no default and is not recorded; a failing partial
    operation is never asked, so its point still marks the failure (design/generate.md
    §1)."""
    points: list[tuple[str, tuple[Value, ...]]] = []
    found = parameters(SCHEMA, points, Given(oracle=_sign)).functions
    assert found(UninterpretedFunc("SIGN", (Null(INT),), INT), (-7,)) == -1
    assert found(UninterpretedFunc("undefined:Div", (Null(INT),), INT), (1,)) == 0
    assert points == [("undefined:Div", (1,))]


@pytest.mark.parametrize(
    ("given", "confirmed"),
    [(Given(), False), (Given(oracle=_sign), True)],
    ids=["no oracle", "an oracle"],
)
def test_an_oracle_confirms_a_difference_through_its_function(
    given: Given, confirmed: bool
) -> None:
    """`SIGN(a) + 2` against `a` differs wherever `a` is not 3: unconfirmed at the
    default, confirmed where the oracle gives `SIGN` its values (design/refute.md §1)."""
    found = refute(
        query("SELECT SIGN(a) + 2 FROM r"),
        query("SELECT a FROM r"),
        SCHEMA,
        Z3Adapter,
        given,
    )
    assert isinstance(found, Counterexample) and found.confirmed is confirmed
