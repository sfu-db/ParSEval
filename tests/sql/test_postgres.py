"""PostgreSQL's meanings (design/dialects.md §5, §7): each query evaluated by the
reference evaluator, the built-ins by their meanings (`refute`'s parameters), gives
the value PostgreSQL documents for it, and, where a server
is reachable (`PARSEVAL_POSTGRES`, a connection string), the rows PostgreSQL itself
returns on the same seeded databases. `SUBSTRING` counts positions as the SQL standard
does: a start below `1` is a position before the first character, whose characters
count against the length."""

from __future__ import annotations

import os
from collections import Counter
from fractions import Fraction

import pytest
from seeded import random_database

from parseval.db_manager import DatabaseManager
from parseval.generate import parameters
from parseval.ir.eval import Database, Value, evaluate
from parseval.ir.terms import Case, Substr, Term
from parseval.sql import UnsupportedError, read_schema, translate
from parseval.sql.errors import Feature

DSN = os.environ.get("PARSEVAL_POSTGRES")
DDL = "CREATE TABLE t (id INT PRIMARY KEY, s TEXT, n INT, x NUMERIC(6, 2))"
SCHEMA = read_schema(DDL, "postgres")
T = SCHEMA.tables[0].name
ROW: Database = {T: {(1, "abcdef", -1, Fraction(3, 2)): 1}}

on_postgres = pytest.mark.skipif(DSN is None, reason="PARSEVAL_POSTGRES is not set")

# PostgreSQL 14 documents, and returns, these (`SELECT substring('abcdef' …)`).
SUBSTRINGS = [
    ("SUBSTRING(s, 2, 3)", "bcd"),
    ("SUBSTRING(s, 0, 3)", "ab"),
    ("SUBSTRING(s, -1, 3)", "a"),
    ("SUBSTRING(s, -5, 3)", ""),
    ("SUBSTRING(s, 2)", "bcdef"),
    ("SUBSTRING(s, -5)", "abcdef"),
    ("SUBSTR(s, 5, 10)", "ef"),
    ("SUBSTRING(s FROM 0 FOR 2)", "a"),
    ("SUBSTRING(s, n, 3)", "a"),  # a start that is no constant: n = -1
    ("SUBSTRING(s, n)", "abcdef"),
    ("SUBSTRING(s, n + 3, 2)", "bc"),
]

# Queries over seeded databases, each run by the evaluator and by PostgreSQL.
QUERIES = [
    "SELECT id, SUBSTRING(s, n, 2), SUBSTRING(s, n), SUBSTRING(s FROM 0 FOR 2) FROM t",
    "SELECT id FROM t WHERE s LIKE 'a%'",
    "SELECT id, s || 'x', LENGTH(s), STRPOS(s, 'a') FROM t",
    "SELECT id, ABS(n), ABS(x), COALESCE(n, 0) + 1 FROM t",
    "SELECT id FROM t WHERE x > 1.5 OR n IS NULL",
    "SELECT n, COUNT(*) FROM t GROUP BY n",
    "SELECT id, CASE WHEN n > 0 THEN s ELSE 'none' END FROM t",
]


def _ours(sql: str, database: Database) -> Counter[tuple[Value, ...]]:
    term = translate(sql, SCHEMA)
    found = evaluate(term, database, parameters(SCHEMA))
    assert not isinstance(found, tuple)
    return Counter(found)


def _postgres(sql: str, database: Database) -> Counter[tuple[object, ...]]:
    """`sql`'s rows in PostgreSQL on `database`, the server keeping nothing
    (design/api.md §5)."""
    assert DSN is not None
    with DatabaseManager(DSN, DDL, read_schema(DDL, "postgres")) as system:
        (rows,) = system.run(database, (sql,))
    return Counter(rows)


@pytest.mark.parametrize(
    ("sql", "expected"), SUBSTRINGS, ids=[s for s, _ in SUBSTRINGS]
)
def test_substring_gives_postgresqls_documented_value(sql: str, expected: str) -> None:
    query = f"SELECT {sql} FROM t"
    assert _ours(query, ROW) == Counter({(expected,): 1})


@on_postgres
@pytest.mark.parametrize(
    ("sql", "expected"), SUBSTRINGS, ids=[s for s, _ in SUBSTRINGS]
)
def test_postgresql_returns_the_documented_value(sql: str, expected: str) -> None:
    assert _postgres(f"SELECT {sql} FROM t", ROW) == Counter({(expected,): 1})


@on_postgres
@pytest.mark.parametrize("sql", QUERIES)
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_a_query_evaluates_as_postgresql_runs_it(sql: str, seed: int) -> None:
    database = random_database(SCHEMA, seed, 4)
    assert _ours(sql, database) == _postgres(sql, database)


def _terms(term: Term) -> set[type]:
    return {type(term)} | {t for c in term.children for t in _terms(c)}


def test_a_substring_from_a_positive_constant_is_substr() -> None:
    """From a constant start of `1` or more the standard's positions are `Substr`'s,
    so the term is `Substr` alone."""
    term = translate("SELECT SUBSTRING(s, 2, 3) FROM t", SCHEMA)
    assert Substr in _terms(term) and Case not in _terms(term)


def test_rounds_digits_other_than_an_integer_are_unsupported() -> None:
    """PostgreSQL's `round` takes integer digits only, so `round(x, 2.0)` reads none as
    SQLite and MySQL do (design/dialects.md §3)."""
    with pytest.raises(UnsupportedError) as raised:
        translate("SELECT ROUND(x, 2.0) FROM t", SCHEMA)
    assert raised.value.feature is Feature.COERCION
