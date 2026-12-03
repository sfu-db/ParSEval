"""MySQL's meanings (design/dialects.md §6, §7): each expression, evaluated by the
reference evaluator, gives the value MySQL documents for it and, where a server is
reachable (`PARSEVAL_MYSQL`), the value MySQL itself returns; queries over seeded
databases give the rows MySQL returns on them. Booleans are integers, text read as a
number is the double its prefix spells, text against a date the date MySQL reads
from it and a date read as a number its digits, a quotient of exact numbers is held to whole
words of nine digits and shown at its scale, and `SUBSTRING` gives `''` from position `0`,
for a length below `1`, and from a negative position before the first character."""

from __future__ import annotations

import os
from collections import Counter
from datetime import date
from fractions import Fraction

import pytest
from seeded import random_database

from parseval.db_manager import DatabaseManager
from parseval.generate import parameters
from parseval.ir.eval import Database, Value, evaluate
from parseval.ir.terms import Term, UninterpretedFunc
from parseval.sql import read_schema, translate

DDL = "CREATE TABLE t (id INT PRIMARY KEY, s VARCHAR(20), q VARCHAR(20), n INT, d DATE)"
SCHEMA = read_schema(DDL, "mysql")
T = SCHEMA.tables[0].name
ROW: Database = {T: {(1, "Sakila", "Quadratically", -5, date(2019, 7, 31)): 1}}

URL = os.environ.get("PARSEVAL_MYSQL")
on_mysql_server = pytest.mark.skipif(URL is None, reason="PARSEVAL_MYSQL is not set")

# MySQL 8.0 Reference Manual, String Functions, SUBSTRING.
SUBSTRINGS = [
    ("SUBSTRING(q, 5)", "ratically"),
    ("SUBSTRING(q, 5, 6)", "ratica"),
    ("SUBSTRING(s, -3)", "ila"),
    ("SUBSTRING(s, -5, 3)", "aki"),
    ("SUBSTRING(s FROM -4 FOR 2)", "ki"),
    ("SUBSTRING(s, 0)", ""),
    ("SUBSTRING(s, 2, 0)", ""),
    ("SUBSTRING(s, 2, -1)", ""),
    ("SUBSTRING(s, -10)", ""),
    ("SUBSTRING(s, -10, 3)", ""),
    ("SUBSTRING(s, n, 3)", "aki"),  # a position that is no constant: n = -5
    ("SUBSTRING(s, n - 5)", ""),
]

# §6.2: Booleans are integers; §6.3: text read as a number is a double.
NUMBERS = [
    ("(1 = 1) + (2 = 2)", 2),
    ("(n < 0) * 10", 10),
    ("NOT 2", 0),
    ("IF(0.5, 'y', 'n')", "y"),
    ("IF('0.5', 'y', 'n')", "y"),
    ("IF('abc', 'y', 'n')", "n"),
    ("'abc' OR 0", 0),
    ("'12abc' + 1", 13.0),
    ("'1.5' + 1", 2.5),
    ("' 7 ' + 0", 7.0),
    ("'1e3x' + 0", 1000.0),
    ("'0x10' + 0", 0.0),
    ("s + 1", 1.0),
    ("'abc' = 0", 1),
    ("'1e3' = 1000", 1),
    ("'10' > 9", 1),
    ("'10' > '9'", 0),
    ("s = 0", 1),
    ("n = '-5'", 1),
    ("n = '-5.0'", 1),
    ("CAST('1.9' AS SIGNED)", 1),
    ("CAST(' 12x' AS SIGNED)", 12),
    ("CAST('abc' AS SIGNED)", 0),
    ("CAST(n AS CHAR)", "-5"),
    ("CONCAT(CAST(id AS CHAR), CAST(n AS CHAR))", "1-5"),
    # ROUND's digits read as CAST(… AS SIGNED) reads them (dialects.md §3).
    ("ROUND(1.23456, 2.0)", Fraction("1.23")),
    ("ROUND(1.23456, 2.5)", Fraction("1.235")),
    ("ROUND(1.23456, '2.7')", Fraction("1.23")),
]

# §6.5: a quotient of exact numbers is a decimal of the dividend's scale plus 4, held
# to nine digits, truncated, and shown at its scale.
QUOTIENTS = [
    ("5 / 2", Fraction(5, 2)),
    ("2 / 3", Fraction("0.6667")),
    ("1 / 3 * 3", 1),
    ("(1 / 3) * 3 = 1", 0),
    ("(2 / 3) * 3 = 2", 0),
    ("2 / 3 = 0.666666666", 1),
    ("1.0 / 3", Fraction("0.33333")),
    ("1.000000 / 3", Fraction("0.3333333333")),
    ("1 / 3 / 3", Fraction("0.11111111")),
    ("10 / 4 * 2", 5),
    ("ROUND(2 / 3, 2)", Fraction("0.67")),
    ("ROUND(1 / 3, 12)", Fraction("0.3333")),
    ("n / 2", Fraction(-5, 2)),
    ("n / 0", None),
    ("n % 3", -2),
    ("1e0 / 4", 0.25),
    ("'1' / 4", 0.25),
]

# §6.4: text against a date is the date MySQL reads from it; a date read as a number
# is the integer of its digits, read as text its ISO text.
DATES = [
    ("d = '2019-7-31'", 1),
    ("d = '2019/07/31'", 1),
    ("d = '20190731'", 1),
    ("d = '190731'", 1),
    ("d = '2019-07-31x'", 1),
    ("d < '2019-07-31 10:00:00'", 1),
    ("d + 1", 20190732),
    ("d - 1", 20190730),
    ("d - d", 0),
    ("d > 20190700", 1),
    ("d = 20190731", 1),
    ("CAST(d AS SIGNED)", 20190731),
    ("IF(d, 1, 0)", 1),
    ("d LIKE '2019-07%'", 1),
    ("n LIKE '-5'", 1),
    ("SUBDATE(d, 1)", date(2019, 7, 30)),
    ("SUBDATE(d, INTERVAL 1 MONTH)", date(2019, 6, 30)),
    ("ADDDATE(d, INTERVAL 1 MONTH)", date(2019, 8, 31)),
    ("DATE_SUB(d, INTERVAL 31 DAY)", date(2019, 6, 30)),
    ("DATEDIFF(d, '2019-7-1')", 30),
    ("SUBDATE(d, 1) + 1", 20190731),
]

# §6.8: CONCAT is NULL where an argument is, and reads a number or a date as its text.
CONCATS = [
    ("CONCAT(s, '-', n)", "Sakila--5"),
    ("CONCAT(s, NULL, q)", None),
    ("CONCAT(d, 'x')", "2019-07-31x"),
    ("CONCAT(s)", "Sakila"),
]

VALUES = SUBSTRINGS + NUMBERS + QUOTIENTS + DATES + CONCATS

# Queries over seeded databases, each run by the evaluator and by MySQL.
QUERIES = [
    "SELECT id, SUBSTRING(s, n, 2), SUBSTRING(q, n) FROM t",
    "SELECT id, (n > 0) + (id > 1), s + 0, s = 0, q > n FROM t",
    "SELECT SUM(n > 0), SUM(s), COUNT(*) FROM t",
    "SELECT id FROM t WHERE n",
    "SELECT id FROM t WHERE s OR n > 0",
    "SELECT id, CAST(s AS SIGNED), CAST(q AS DOUBLE) FROM t",
    "SELECT n, SUM(id = 1) FROM t GROUP BY n HAVING MAX(n)",
    "SELECT id, n / id, n / id * id = n, ROUND(n / id, 2), n / id * 100 FROM t",
    "SELECT x * 3, x * 3 = n FROM (SELECT n, n / id AS x FROM t) AS d",
    "SELECT x * 3 FROM (SELECT n / id AS x FROM t LIMIT 10) AS d",
    "SELECT x * 3 FROM (SELECT DISTINCT n / id AS x FROM t) AS d",
    "SELECT AVG(n), SUM(n) / COUNT(*), AVG(n) * 3, AVG(n) * 3 = SUM(n) FROM t",
    "SELECT x * 3 FROM (SELECT AVG(n) AS x FROM t) AS d",
    (
        "WITH c AS (SELECT id, n / id AS x FROM t) "
        "SELECT c1.x * 3 FROM c AS c1 JOIN c AS c2 ON c1.id = c2.id"
    ),
    "SELECT n / id FROM t UNION ALL SELECT 1 / 3",
    "SELECT id, AVG(n) OVER (ORDER BY id) * 7 FROM t",
    "SELECT id, SUM(n / 3) OVER (ORDER BY id) * 3, LAG(n / 3) OVER (ORDER BY id) * 3 FROM t",
    "SELECT id, n / 3 * 3, ROW_NUMBER() OVER (ORDER BY id) FROM t",
    "SELECT n, RANK() OVER (ORDER BY n DESC) FROM t GROUP BY n HAVING COUNT(*) = 1",
    "SELECT id FROM t WHERE d = '2000-1-1' OR d < '20000101' OR d > '2000-01-01 10:00'",
    "SELECT id, d + 1, d - d, d > 20000101, d - n FROM t",
    "SELECT SUM(d), COUNT(*) FROM t",
    "SELECT id, SUBDATE(d, 1), ADDDATE(d, INTERVAL 2 DAY) FROM t",
    "SELECT id FROM t WHERE d LIKE '20%' OR d",
    "SELECT id, n / id AS x FROM t HAVING x > 0.5 OR id = 1",
    "SELECT c / COUNT(*), c FROM (SELECT COUNT(*) AS c FROM t WHERE n > 0) AS a, t",
    "SELECT t.id FROM t JOIN t AS u ON t.id = u.id GROUP BY id HAVING SUM(t.n) > 0",
    "SELECT id, CONCAT(s, q), CONCAT(n, '|', d, '|', s) FROM t",
    # A CTE the query does not read makes no GROUP BY name ambiguous: `id` is t's.
    "WITH c AS (SELECT 1 AS id) SELECT t.n AS id, COUNT(*) FROM t GROUP BY id",
]


def _ours(sql: str, database: Database) -> Counter[tuple[Value, ...]]:
    found = evaluate(translate(sql, SCHEMA), database, parameters(SCHEMA))
    assert not isinstance(found, tuple)
    return Counter(found)


def _mysql(sql: str, database: Database) -> Counter[tuple[object, ...]]:
    """`sql`'s rows in MySQL on `database` (design/api.md §5)."""
    assert URL is not None
    with DatabaseManager(URL, DDL, SCHEMA) as system:
        (rows,) = system.run(database, (sql,))
    return Counter(rows)


@pytest.mark.parametrize(("sql", "expected"), VALUES, ids=[s for s, _ in VALUES])
def test_an_expression_gives_mysqls_documented_value(
    sql: str, expected: object
) -> None:
    assert _ours(f"SELECT {sql} FROM t", ROW) == Counter({(expected,): 1})


@on_mysql_server
@pytest.mark.parametrize(("sql", "expected"), VALUES, ids=[s for s, _ in VALUES])
def test_mysql_returns_the_documented_value(sql: str, expected: object) -> None:
    assert _mysql(f"SELECT {sql} FROM t", ROW) == Counter({(expected,): 1})


@on_mysql_server
@pytest.mark.parametrize("sql", QUERIES)
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_a_query_evaluates_as_mysql_runs_it(sql: str, seed: int) -> None:
    database = random_database(SCHEMA, seed, 4)
    assert _ours(sql, database) == _mysql(sql, database)


def _functions(term: Term) -> set[str]:
    found = {term.name} if isinstance(term, UninterpretedFunc) else set()
    return found | {f for child in term.children for f in _functions(child)}


def test_a_string_function_of_a_decimal_is_any_other_function() -> None:
    """A decimal's text is not yet MySQL's (design/dialects.md §6.9): a string function
    of one is uninterpreted, not the base's built-in."""
    for sql in ("SELECT LOCATE('1', n / 2) FROM t", "SELECT CONCAT(s, n / 2) FROM t"):
        assert "concat" not in _functions(translate(sql, SCHEMA))
