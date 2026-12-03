"""The public API (design/api.md): `disprove` gives each verdict on a pair made for it,
in each dialect, a shared `ORDER BY` and `LIMIT` stripped, and on a database system
where a connection is given; a `NEQ`'s proof holds the evaluator's outcomes on its
tables as rows, and `INSERT` statements that load into SQLite and separate the
queries there; `instantiate_db`'s databases meet the schema and load; and a schema
parseval cannot read, or a system rejects, raises."""

from __future__ import annotations

import sqlite3
from collections import Counter

import pytest

from parseval import (
    DDLError,
    ParsevalError,
    QueryError,
    SchemaError,
    UnsupportedError,
    UserFunction,
    disprove,
    instantiate_db,
)
from parseval.generate import parameters
from parseval.generate.instance.integrity import valid
from parseval.ir.eval import Database, evaluate
from parseval.ir.specs import Schema
from parseval.main import Tables
from parseval.sql import read_schema, translate

DDL = "CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)"
DIALECTS = ["sqlite", "postgres", "mysql"]
OLDER = "SELECT name FROM users WHERE age > 25"
YOUNGER = "SELECT name FROM users WHERE age >= 25"

PAIRS = [
    ("equivalent", OLDER, "SELECT name FROM users WHERE 25 < age", "UNKNOWN"),
    (
        "ordered and not",
        "SELECT id FROM users ORDER BY id",
        "SELECT id FROM users",
        "UNKNOWN",
    ),
    ("refuted", OLDER, YOUNGER, "NEQ"),
    # Rankings that differ are kept: the LIMIT tells the queries apart.
    (
        "rankings that differ",
        "SELECT id FROM users ORDER BY id LIMIT 1",
        "SELECT id FROM users ORDER BY id LIMIT 2",
        "NEQ",
    ),
    # A scalar subquery on a key has one row in every dialect.
    (
        "a lookup on a key",
        "SELECT u.name FROM users u JOIN users v ON u.age = v.age WHERE v.id = 3",
        "SELECT name FROM users WHERE age = (SELECT age FROM users WHERE id = 3)",
        "UNKNOWN",
    ),
    # The same ranking stripped: the queries are judged by the rows they rank.
    (
        "a shared ranking",
        "SELECT id FROM users ORDER BY id LIMIT 1",
        "SELECT id FROM users UNION ALL SELECT id FROM users ORDER BY id LIMIT 1",
        "NEQ",
    ),
    (
        "neither",
        "SELECT UPPER(name) FROM users",
        "SELECT LOWER(name) FROM users",
        "UNKNOWN",
    ),
    ("not translated", "SELECT RANDOM() FROM users", OLDER, "UNKNOWN"),
    ("unknown column", "SELECT nope FROM users", OLDER, "SYNTAX_ERROR"),
    ("two statements", f"{OLDER}; SELECT 1", OLDER, "SYNTAX_ERROR"),
    ("not parsed", "SELEC name FRM users", OLDER, "SYNTAX_ERROR"),
    (
        "not tokenized",
        "SELECT name FROM users WHERE name = 'it's'",
        OLDER,
        "SYNTAX_ERROR",
    ),
]


def _database(tables: Tables, schema: Schema) -> Database:
    """The evaluator's database of `tables`, named in `schema`'s order."""
    return {
        table.name: Counter(rows)
        for table, rows in zip(schema.tables, tables.values(), strict=True)
    }


# ---- disprove -------------------------------------------------------------------------


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    ("q1", "q2", "verdict"),
    [p[1:] for p in PAIRS],
    ids=[p[0] for p in PAIRS],
)
def test_disprove_gives_the_verdict_of_the_pair(
    q1: str, q2: str, verdict: str, dialect: str
) -> None:
    """A `NEQ` carries its counterexample; an `UNKNOWN` and a `SYNTAX_ERROR` say
    why in `error` (design/api.md §3)."""
    result = disprove(q1, q2, DDL, dialect)
    assert result.verdict == verdict, result.error
    assert (result.proof is not None) == (verdict == "NEQ")
    assert (result.error is not None) == (verdict in ("UNKNOWN", "SYNTAX_ERROR"))


@pytest.mark.parametrize(
    ("connection", "verdict"),
    [(None, "UNKNOWN"), ("sqlite://", "NEQ")],
    ids=["at 2000-01-01", "at SQLite's clock"],
)
def test_the_queries_are_compared_at_the_system_s_moment(
    connection: str | None, verdict: str
) -> None:
    """With a connection, `refute` evaluates at the system's moment: no row is before
    2010 there, while at 2000-01-01 every row is (design/api.md §3)."""
    result = disprove(
        "SELECT id FROM users WHERE DATE('now') < '2010-01-01'",
        "SELECT id FROM users",
        DDL,
        "sqlite",
        connection,
    )
    assert result.verdict == verdict, result.error


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_scalar_subquery_over_two_rows_is_its_first_only_in_sqlite(
    dialect: str,
) -> None:
    """Two users named `a`: the join counts both, the subquery SQLite's first; where
    a scalar subquery over two rows fails, the queries agree wherever it does not
    (design/dialects.md §2, design/uexpr.md §5.4)."""
    result = disprove(
        "SELECT COUNT(*) FROM users u JOIN users v ON u.age = v.id WHERE v.name = 'a'",
        "SELECT COUNT(*) FROM users WHERE age = (SELECT id FROM users WHERE name = 'a')",
        DDL,
        dialect,
    )
    agree = result.error == "no counterexample found"
    assert agree == (dialect != "sqlite"), result.error


def test_the_system_decides_a_counterexample_a_tie_decides() -> None:
    """With a connection, SQLite's first row of the subquery is SQLite's own: the join
    counts both users named `a`, so the system separates the queries whichever row
    it takes, and the counterexample is `NEQ` with the system's rows (design/api.md
    §3)."""
    result = disprove(
        "SELECT COUNT(*) FROM users u JOIN users v ON u.age = v.id WHERE v.name = 'a'",
        "SELECT COUNT(*) FROM users WHERE age = (SELECT id FROM users WHERE name = 'a')",
        DDL,
        "sqlite",
        "sqlite://",
    )
    assert result.verdict == "NEQ", result.error
    assert result.proof is not None and result.proof.results is not None
    first, second = result.proof.results
    assert first != second


def test_a_query_the_system_rejects_on_no_data_is_a_syntax_error() -> None:
    """SQLite has no `YEAR`: the system rejects the query on an empty database, a
    fault no data causes, where the evaluator reads `YEAR` as uninterpreted; the
    error is the system's (design/api.md §3)."""
    ddl = "CREATE TABLE users (id INT PRIMARY KEY, name TEXT, born DATE)"
    query = "SELECT YEAR(born) FROM users"
    result = disprove(query, "SELECT name FROM users", ddl, "sqlite", "sqlite://")
    assert result.verdict == "SYNTAX_ERROR", result.error
    assert "YEAR" in (result.error or "")


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_counterexample_s_results_are_the_queries_outcomes_on_its_tables(
    dialect: str,
) -> None:
    """The proof's rows are the evaluator's outcomes on its tables, a row once per
    copy (design/api.md §3)."""
    result = disprove(OLDER, YOUNGER, DDL, dialect)
    assert result.proof is not None and result.proof.results is not None
    schema = read_schema(DDL, dialect)
    database = _database(result.proof.tables, schema)
    for sql, rows in zip((OLDER, YOUNGER), result.proof.results, strict=True):
        outcome = evaluate(translate(sql, schema), database, parameters(schema))
        assert isinstance(outcome, dict)
        assert Counter(rows) == Counter(outcome)


def _sqlite(inserts: str, *queries: str) -> list[Counter[tuple[object, ...]]]:
    connection = sqlite3.connect(":memory:")
    connection.execute(DDL)
    connection.executescript(inserts.replace('"main".', ""))
    return [Counter(connection.execute(sql).fetchall()) for sql in queries]


def test_a_counterexample_names_its_tables_without_the_default_schema() -> None:
    result = disprove(OLDER, YOUNGER, DDL, "sqlite")
    assert result.proof is not None
    assert list(result.proof.tables) == ["users"]


def test_a_counterexample_s_inserts_separate_the_queries_in_sqlite() -> None:
    result = disprove(OLDER, YOUNGER, DDL, "sqlite")
    assert result.proof is not None
    first, second = _sqlite(result.proof.inserts, OLDER, YOUNGER)
    assert first != second


# ---- instantiate_db -------------------------------------------------------------------


def test_instantiate_db_gives_databases_that_meet_the_schema_and_load() -> None:
    """Its databases meet the schema, each `INSERT` script loads, and its coverage
    is text (design/api.md §4)."""
    result = instantiate_db(OLDER, DDL, "sqlite")
    schema = read_schema(DDL, "sqlite")
    assert len(result.inserts) == len(result.databases) > 1
    assert result.coverage
    for branch in result.coverage:
        assert all(
            isinstance(part, str) and part
            for part in (branch.decision, branch.outcome, branch.status)
        )
    for tables, inserts in zip(result.databases, result.inserts, strict=True):
        assert valid(_database(tables, schema), schema, parameters(schema))
        _sqlite(inserts, OLDER)


def test_instantiate_db_runs_the_query_on_each_database_of_a_system() -> None:
    result = instantiate_db(OLDER, DDL, "sqlite", "sqlite://")
    assert result.results is not None
    assert len(result.results) == len(result.databases)
    assert any(isinstance(rows, list) and rows for rows in result.results)


def test_instantiate_db_gives_the_system_s_error_where_it_rejects_the_query() -> None:
    """SQLite has no `YEAR`: each database's result is its error (design/api.md §4)."""
    ddl = "CREATE TABLE users (id INT PRIMARY KEY, name TEXT, born DATE)"
    result = instantiate_db("SELECT YEAR(born) FROM users", ddl, "sqlite", "sqlite://")
    assert result.results is not None
    assert all(isinstance(error, str) and "YEAR" in error for error in result.results)


# ---- errors ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ddl",
    [
        "CREATE TABLE users (id INT, id TEXT)",
        "CREATE TABLE users (id INT PRIMARY KEY, a JSON)",
        "CREATE TABLE users (id INT",
        "CREATE TABLE users (id INT REFERENCES missing (id))",
    ],
    ids=["a column twice", "a type not read", "not parsed", "a missing table"],
)
def test_a_schema_parseval_cannot_read_raises_a_schema_error(ddl: str) -> None:
    """Both functions raise, and return no verdict (design/api.md §2)."""
    with pytest.raises(SchemaError):
        disprove(OLDER, YOUNGER, ddl, "postgres")
    with pytest.raises(SchemaError):
        instantiate_db(OLDER, ddl, "postgres")


def test_a_schema_the_system_rejects_raises_a_ddl_error() -> None:
    """parseval reads a CHECK on `YEAR`; SQLite has no `YEAR` (design/api.md §2)."""
    ddl = "CREATE TABLE users (id INT PRIMARY KEY, born DATE CHECK (YEAR(born) > 1900))"
    query = "SELECT id FROM users"
    with pytest.raises(DDLError):
        disprove(query, query, ddl, "sqlite", "sqlite://")
    with pytest.raises(DDLError):
        instantiate_db(query, ddl, "sqlite", "sqlite://")


@pytest.mark.parametrize(
    ("sql", "error"),
    [
        (f"{OLDER}; SELECT 1", QueryError),
        ("SELEC name FRM users", QueryError),
        ("SELECT nope FROM users", QueryError),
        ("SELECT name FROM nowhere", QueryError),
        ("SELECT RANDOM() FROM users", UnsupportedError),
    ],
    ids=["two statements", "not parsed", "unknown column", "unknown table", "random"],
)
def test_instantiate_db_raises_a_query_s_named_error(
    sql: str, error: type[ParsevalError]
) -> None:
    """A query that is no query, or that parseval does not translate, raises; a
    second statement is never dropped (design/api.md §2, §4)."""
    with pytest.raises(error):
        instantiate_db(sql, DDL, "sqlite")


def test_every_error_of_the_input_is_a_parseval_error() -> None:
    for error in (SchemaError, DDLError, QueryError, UnsupportedError):
        assert issubclass(error, ParsevalError)


# ---- functions ------------------------------------------------------------------------


def test_with_a_connection_the_system_gives_a_function_its_values() -> None:
    """SQLite's `UNICODE` is no function parseval states. At its default, 0, every
    row meets `UNICODE(name) = 0`, a difference that reads a default; with a
    connection the evaluator reads SQLite's values, under which no row does
    (design/api.md §6)."""
    q1 = "SELECT id FROM users WHERE UNICODE(name) = 0"
    q2 = "SELECT id FROM users WHERE 1 = 0"
    alone = disprove(q1, q2, DDL, "sqlite")
    assert alone.error == "the difference reads an uninterpreted function"
    judged = disprove(q1, q2, DDL, "sqlite", "sqlite://")
    assert judged.error == "no counterexample found"


def test_a_callers_function_gives_a_difference_its_meaning() -> None:
    """With the caller's `reverse`, a difference through it reads no default: `NEQ`
    without a connection (design/api.md §6)."""
    reverse = UserFunction("reverse", ("TEXT",), "TEXT", lambda s: s[::-1])
    q1, q2 = "SELECT reverse(name) || 'x' FROM users", "SELECT name FROM users"
    assert disprove(q1, q2, DDL, "sqlite").verdict == "UNKNOWN"
    assert disprove(q1, q2, DDL, "sqlite", functions=[reverse]).verdict == "NEQ"
