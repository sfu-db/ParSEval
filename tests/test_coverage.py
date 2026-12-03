"""`coverage` (design/coverage.md §2): on a database as it is, each branch's probe answers
as the run does (§4), here on a SQLite file; a branch with no probe is counted
unprobed; and the database is read, never written."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import pytest

from parseval import coverage
from parseval.cover import contexts
from parseval.db_manager import ExistingDatabase, Rejected
from parseval.generate import parameters
from parseval.generate.coverage import covered
from parseval.generate.decisions.walk import Decisions
from parseval.ir.eval import Database
from parseval.ir.facts import Facts
from parseval.normalize.strategy import spnf
from parseval.sql import read_schema, translate
from parseval.sql.dump import dump

DDL = "CREATE TABLE r (a INT PRIMARY KEY, b INT, c INT); CREATE TABLE s (b INT, c INT);"
SCHEMA = read_schema(DDL, "sqlite")
R, S = ("main", "r"), ("main", "s")
ROWS: Database = {
    R: {(1, 1, 0): 1, (2, 5, None): 1, (3, 7, 7): 1},
    S: {(1, 0): 1, (7, 2): 2, (None, 1): 1},
}
QUERIES = [
    "SELECT r.a FROM r JOIN s ON r.b = s.b WHERE r.c > 5",
    "SELECT b, COUNT(*) FROM s GROUP BY b HAVING COUNT(*) > 1",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    "SELECT r.a, SUM(s.c) FROM r LEFT JOIN s ON r.b = s.b GROUP BY r.a",
    "SELECT DISTINCT c FROM s WHERE b IS NULL OR c > 1",
]


def _file(directory: str, database: Database) -> str:
    """A SQLite file of the schema holding `database`, and its URL."""
    path = Path(directory) / "db.sqlite"
    with sqlite3.connect(path) as connection:
        connection.executescript(DDL + "\n" + dump(database, SCHEMA))
    return f"sqlite:///{path}"


@pytest.mark.parametrize("sql", QUERIES, ids=QUERIES)
def test_each_probe_answers_as_the_run_covers_the_branch(sql: str) -> None:
    """Each branch is covered on the file exactly where one run of the query on the
    same rows takes it (design/generate.md §4.2)."""
    query = translate(sql, SCHEMA)
    facts = Facts(SCHEMA)
    taken = covered(Decisions(spnf(query, facts), facts), ROWS, parameters(SCHEMA))
    with tempfile.TemporaryDirectory() as directory:
        found = coverage(sql, DDL, "sqlite", _file(directory, ROWS))
    expected = [b in taken for b, _ in contexts(query, SCHEMA)]
    assert [s.status == "covered" for s in found.statuses] == expected
    assert found.covered == sum(expected)
    assert found.unprobed == found.rejected == 0


def test_a_branch_with_no_sql_is_counted_unprobed() -> None:
    """`ROW_NUMBER` numbers rows by copy ranges no SQL binds (design/coverage.md §3.4)."""
    sql = "SELECT a FROM (SELECT a, ROW_NUMBER() OVER (ORDER BY b) AS n FROM r) q"
    with tempfile.TemporaryDirectory() as directory:
        found = coverage(sql + " WHERE n <= 2", DDL, "sqlite", _file(directory, ROWS))
    assert found.unprobed > 0
    assert all(s.probe is None for s in found.statuses if s.status == "unprobed")
    statuses = {s.status for s in found.statuses}
    assert statuses <= {"covered", "not covered", "unprobed"}
    assert found.branches == len(found.statuses)


def test_a_database_as_it_is_is_read_not_written() -> None:
    with tempfile.TemporaryDirectory() as directory:
        url = _file(directory, ROWS)
        with ExistingDatabase(url) as system:
            with pytest.raises(Rejected):
                system.run(("INSERT INTO r VALUES (9, 9, 9)",))
            assert system.run(("SELECT COUNT(*) FROM r",)) == ([(3,)],)
