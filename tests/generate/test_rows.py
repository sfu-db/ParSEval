"""A target's rows (design/generate.md §6.3, §6.4): its context read into rows, a term
asked past a count read once and written as copies, the cells it equates one class
at the first value its tests pass, and the conditions those values miss solved. The
rows meet the schema and the run covers the target on them."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from rst import DDL, FACTS, SCHEMA, S, query

from parseval.generate import generate, parameters
from parseval.generate.coverage import covered
from parseval.generate.decisions.context import witness
from parseval.generate.decisions.outcomes import Branch, Outcome, Status
from parseval.generate.decisions.walk import Decisions
from parseval.generate.instance.integrity import valid
from parseval.generate.propose.rows import core_rows
from parseval.ir.eval import Database
from parseval.ir.facts import Facts
from parseval.normalize.strategy import spnf
from parseval.solver import Z3Adapter
from parseval.sql import read_schema, translate

PARAMS = parameters(SCHEMA)
EMPTY: Database = {t.name: {} for t in SCHEMA.tables}
R, T, W = ("public", "r"), ("public", "t"), ("public", "w")

SHAPES = {
    "join": "SELECT t.k, r.b FROM t JOIN r ON t.r_a = r.a WHERE t.v = 'ab' AND r.b > 3",
    "filter": "SELECT a FROM r WHERE b > 1",
    "having": "SELECT b, COUNT(*) FROM s GROUP BY b HAVING COUNT(*) > 2",
    "exists": "SELECT a FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    "scalar": "SELECT a FROM r WHERE b = (SELECT c FROM s WHERE s.b = 5)",
    "pair key": "SELECT v.k FROM v WHERE v.uy > 2",
}

SOLVED: dict[str, tuple[str, Callable[[Any], bool]]] = {
    "two cells ordered": (
        "SELECT a FROM r WHERE b > c AND b > 1",
        lambda r: r[1] > r[2],
    ),
    "arithmetic over cells": (
        "SELECT a FROM r WHERE b - c > 30",
        lambda r: r[1] - r[2] > 30,
    ),
}


def _decisions(sql: str) -> Decisions:
    return Decisions(spnf(query(sql), FACTS), FACTS)


def _productive(sql: str) -> tuple[Database, Branch]:
    """The query's productive database and its productive branch."""
    decisions = _decisions(sql)
    first = decisions.productive
    assert first is not None
    target = decisions.target(first)
    return core_rows(target, EMPTY, SCHEMA, PARAMS, Z3Adapter), first


def _covers(sql: str, branch: Branch, database: Database) -> bool:
    return branch in covered(_decisions(sql), database, PARAMS)


# ---- the productive database---------------------------------------------------


@pytest.mark.parametrize("sql", SHAPES.values(), ids=SHAPES.keys())
def test_the_productive_database_meets_the_schema_and_is_productive(sql: str) -> None:
    database, first = _productive(sql)
    assert valid(database, SCHEMA, PARAMS)
    assert _covers(sql, first, database)


def test_a_count_takes_the_reads_its_threshold_asks() -> None:
    """`HAVING COUNT(*) > 2` takes three rows of the group, the fewest that pass."""
    database, _ = _productive(SHAPES["having"])
    (rows,) = [r for name, r in database.items() if r]
    assert sum(rows.values()) >= 3


def test_an_unread_foreign_key_references_a_parent() -> None:
    """`w.r_a` is NOT NULL and read by no condition: it takes a key the chase gives
    a parent row of `r`."""
    database, _ = _productive("SELECT k FROM w")
    assert {row[1] for row in database[W]} <= {row[0] for row in database[R]}


def test_a_class_at_null_stays_null() -> None:
    """`b IS NULL` passes no constant and no fresh value: its class takes NULL, and
    the chase does not fill the cell again."""
    sql = "SELECT a FROM r WHERE b IS NULL"
    database, first = _productive(sql)
    assert all(row[1] is None for row in database[R])
    assert _covers(sql, first, database)


@pytest.mark.parametrize(("sql", "holds"), SOLVED.values(), ids=SOLVED.keys())
def test_a_condition_the_tests_cannot_meet_is_solved(
    sql: str, holds: Callable[[Any], bool]
) -> None:
    """A condition over two cells is no test: the solver gives the cells values that
    meet it, over no rows."""
    database, first = _productive(sql)
    assert valid(database, SCHEMA, PARAMS)
    assert database[R] and all(holds(row) for row in database[R])
    assert _covers(sql, first, database)


AGGREGATED = {
    "a sum over a group": "SELECT b FROM s GROUP BY b HAVING SUM(c) > 100",
    "a greatest and a least": "SELECT b FROM s GROUP BY b HAVING MAX(c) = 7 AND MIN(c) > 2",
    "a scalar sum": "SELECT a FROM r WHERE b > (SELECT SUM(c) FROM s)",
}


@pytest.mark.parametrize("sql", AGGREGATED.values(), ids=AGGREGATED.keys())
def test_a_condition_over_aggregates_is_met_over_the_rows_read(sql: str) -> None:
    """An aggregate is written over the elements of its bag's reads, so the solver
    gives the cells of those rows values that meet the condition (§6.3)."""
    database, first = _productive(sql)
    assert valid(database, SCHEMA, PARAMS)
    assert _covers(sql, first, database)


def test_a_groups_aggregate_reads_the_groups_own_rows() -> None:
    """A group's `SUM` reads a bag its own row is a member of: the read binds to that
    row instead of making another, so the sum is over the rows the database holds
    (§6.3)."""
    sql = "SELECT a, SUM(c) FROM r GROUP BY a HAVING SUM(c) > 10"
    database, first = _productive(sql)
    assert len(database[R]) == 1
    assert _covers(sql, first, database)


# ---- a branch's database --------------------------------------------------------


def test_a_duplicate_is_two_reads_sharing_what_the_query_reads() -> None:
    """The `duplicate` outcome of `DISTINCT b`, `‖B ∸ 1‖`, is two reads of `r`: the
    rows share `b`, which the output equates, and differ in their keys (§6.3)."""
    sql = "SELECT DISTINCT b FROM r"
    decisions = _decisions(sql)
    (duplicate,) = [b for b in decisions.branches if b.outcome is Outcome.DUPLICATE]
    target = decisions.target(duplicate)
    database = core_rows(target, EMPTY, SCHEMA, PARAMS, Z3Adapter)
    first, second = database[R]
    assert first[0] != second[0] and first[1] == second[1]
    assert _covers(sql, duplicate, database)


def test_a_target_on_a_reached_path_adds_only_its_slice() -> None:
    """On the productive database of a join, `t.v = 'ab'` FALSE is bound at the
    witness of its path: its slice is the `t` row alone, whose key is new, and the
    `r` row it joins is the witness's (§5.3, §6.1)."""
    sql = SHAPES["join"]
    decisions = _decisions(sql)
    productive, _ = _productive(sql)
    (false,) = [
        b
        for b in decisions.branches
        if b.outcome is Outcome.FALSE and "'ab'" in str(b.decision.site)
    ]
    path = decisions.path(false)
    assert path is not None
    at = witness(path, productive, PARAMS)
    assert at is not None
    target = decisions.bound(false, at)
    assert target is not None
    database = core_rows(target, productive, SCHEMA, PARAMS, Z3Adapter)
    assert len(database[T]) == len(productive[T]) + 1
    assert database[R] == productive[R]
    assert _covers(sql, false, database)


def test_a_path_has_no_witness_where_it_is_not_reached() -> None:
    decisions = _decisions(SHAPES["join"])
    path = next(p for b in decisions.branches if (p := decisions.path(b)) is not None)
    assert witness(path, EMPTY, PARAMS) is None


def test_a_closed_condition_over_a_bag_binds_nothing() -> None:
    """Under SQLite's division a zero divisor is an outcome, `SUM(c) = 0`, which reads
    no row variable but a bag: a read binding to the witness's rows cannot judge it
    without the database, so it binds nothing to them, and the productive branch is
    covered (§6.3)."""
    schema = read_schema(DDL, "sqlite")
    sql = "SELECT CAST(SUM(b) AS REAL) / SUM(c) FROM r"
    suite = generate(translate(sql, schema), schema, Z3Adapter)
    status = {b.outcome: s for b, s in suite.coverage}
    assert status[Outcome.PRODUCTIVE] is Status.COVERED


def test_a_count_over_a_tables_rows_binds_the_row_it_reads_first() -> None:
    """`COUNT(*)` of `s` asked to be one: the count's read binds its element, a row of
    `s`, to the row the reading holds, so the core makes one row, not two (§6.3)."""
    sql = "SELECT COUNT(*) FROM s"
    decisions = _decisions(sql)
    (one,) = [b for b in decisions.branches if b.outcome is Outcome.ONE]
    database = core_rows(decisions.target(one), EMPTY, SCHEMA, PARAMS, Z3Adapter)
    assert sum(database[S].values()) == 1
    assert _covers(sql, one, database)


def test_a_count_asked_to_be_zero_reads_no_row() -> None:
    """`(SELECT COUNT(*) FROM s) = 0` TRUE: the fewest reads of the count's bag is none,
    so the core makes no row of `s` (§6.3)."""
    sql = "SELECT a FROM r WHERE (SELECT COUNT(*) FROM s) = 0"
    decisions = _decisions(sql)
    (positive, *_) = [b for b in decisions.branches if b.outcome is Outcome.POSITIVE]
    database = core_rows(decisions.target(positive), EMPTY, SCHEMA, PARAMS, Z3Adapter)
    assert not database[S]
    assert _covers(sql, positive, database)


CHECKED = (
    "CREATE TABLE act (id INTEGER PRIMARY KEY, kind VARCHAR(10), "
    "CHECK (kind IN ('view', 'report', 'share')))"
)


def test_a_class_takes_the_csps_value_within_its_columns_check() -> None:
    """`kind LIKE '%rep%'` under `CHECK (kind IN (…))`: the class's value is the
    CSP's for the pattern and the CHECK, `'report'`; neither the pattern's text, which
    the CHECK forbids, nor its shortest match `'rep'` (design/generate.md §6.4)."""
    schema = read_schema(CHECKED, "sqlite")
    facts = Facts(schema)
    sql = "SELECT id FROM act WHERE kind LIKE '%rep%'"
    decisions = Decisions(spnf(translate(sql, schema), facts), facts)
    assert decisions.productive is not None
    target = decisions.target(decisions.productive)
    empty: Database = {t.name: {} for t in schema.tables}
    database = core_rows(target, empty, schema, parameters(schema), Z3Adapter)
    (table,) = schema.tables
    assert {row[1] for row in database[table.name]} == {"report"}
