"""The database system (design/api.md §5): a run in SQLite, and in PostgreSQL and MySQL
where a server is named (`PARSEVAL_POSTGRES`, `PARSEVAL_MYSQL`), gives the rows the
evaluator gives on the database it loads, raises `Rejected` for a statement the
system rejects and nothing else, and leaves nothing behind for the next run."""

from __future__ import annotations

import os
from collections import Counter

import pytest

from parseval.db_manager import DatabaseManager, DDLError, Rejected
from parseval.generate import parameters
from parseval.ir.eval import Database, evaluate
from parseval.sql import read_schema, translate

DDL = "CREATE TABLE users (id INT PRIMARY KEY, name VARCHAR(20), age INT)"
SYSTEMS = [
    pytest.param("sqlite", "sqlite://", id="sqlite"),
    pytest.param(
        "postgres",
        os.environ.get("PARSEVAL_POSTGRES", ""),
        id="postgres",
        marks=pytest.mark.skipif(
            "PARSEVAL_POSTGRES" not in os.environ, reason="PARSEVAL_POSTGRES is not set"
        ),
    ),
    pytest.param(
        "mysql",
        os.environ.get("PARSEVAL_MYSQL", ""),
        id="mysql",
        marks=pytest.mark.skipif(
            "PARSEVAL_MYSQL" not in os.environ, reason="PARSEVAL_MYSQL is not set"
        ),
    ),
]
QUERY = "SELECT name, age FROM users WHERE age > 20"


def _database(dialect: str) -> Database:
    table = read_schema(DDL, dialect).tables[0].name
    return {table: {(1, "ann", 30): 1, (2, "bob", 10): 1, (3, "cy", 40): 1}}


@pytest.mark.parametrize(("dialect", "url"), SYSTEMS)
def test_a_run_gives_the_evaluators_rows_and_leaves_nothing_behind(
    dialect: str, url: str
) -> None:
    schema = read_schema(DDL, dialect)
    database = _database(dialect)
    expected = evaluate(translate(QUERY, schema), database, parameters(schema))
    with DatabaseManager(url, DDL, read_schema(DDL, dialect)) as system:
        (rows,) = system.run(database, (QUERY,))
        assert Counter(rows) == expected
        empty = {name: {} for name in database}
        assert system.run(empty, (QUERY,)) == ([],)


@pytest.mark.parametrize(("dialect", "url"), SYSTEMS)
def test_a_statement_the_system_rejects_raises_rejected(dialect: str, url: str) -> None:
    with (
        DatabaseManager(url, DDL, read_schema(DDL, dialect)) as system,
        pytest.raises(Rejected),
    ):
        system.run(_database(dialect), ("SELECT nope FROM users",))


@pytest.mark.parametrize(("dialect", "url"), SYSTEMS[1:])
def test_a_lost_connection_is_no_rejection(dialect: str, url: str) -> None:
    """A driver's failure is no answer about the queries: it propagates, as no
    `Rejected` (design/api.md §5)."""
    with DatabaseManager(url, DDL, read_schema(DDL, dialect)) as system:
        pass
    with pytest.raises(Exception) as raised:
        system.run(_database(dialect), (QUERY,))
    assert not isinstance(raised.value, Rejected | DDLError)


def test_an_unknown_scheme_names_no_system() -> None:
    with pytest.raises(ValueError, match="no database system"):
        DatabaseManager("oracle://host/db", DDL, read_schema(DDL, "sqlite"))
