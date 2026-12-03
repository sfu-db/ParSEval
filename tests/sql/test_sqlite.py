"""SQLite's meanings against SQLite (design/dialects.md §4, §7): dates held as text,
`strftime`, `JULIANDAY`, comparison affinity, Booleans as integers, `LIKE`,
`SUBSTR`, `ABS`, `DATE`, `DATETIME`, `TIME`, the built-ins `||`, `LENGTH` and `INSTR`,
text read as a number or a moment, and a scalar subquery's first row; each query evaluated by the reference
evaluator, under `refute`'s parameters, which give the built-ins their meanings, and
run by SQLite on the same databases gives the same rows."""

from __future__ import annotations

import random
import sqlite3
import string
from collections import Counter
from datetime import date, datetime, time

import pytest
from seeded import random_database

from parseval.generate import parameters
from parseval.ir.eval import Database, Value, evaluate
from parseval.ir.sorts import FLOAT, INT
from parseval.ir.terms import (
    Const,
    Format,
    Like,
    Now,
    NumericPrefix,
    ReadMoment,
    Substr,
    Term,
    UninterpretedFunc,
)
from parseval.ir.terms.strings import moment_problem
from parseval.sql import read_schema, translate
from parseval.sql.dump import dump
from parseval.sql.errors import UnsupportedError

DDL = (
    "CREATE TABLE p (id INTEGER PRIMARY KEY, s TEXT, n INTEGER, x REAL, d DATE,"
    " ts DATETIME, w TEXT)"
)
SCHEMA = read_schema(DDL, "sqlite")
P = SCHEMA.tables[0].name

EDGES: Database = {
    P: {
        (1, "9", 9, 1.5, date(2024, 1, 31), datetime(2024, 1, 31, 12), "12:30"): 1,
        (
            2,
            "abc",
            0,
            None,
            date(2023, 12, 1),
            datetime(2024, 2, 1),
            "2024-01-31T08:15:30.25",
        ): 1,
        (3, "A1", None, 2.0, None, None, "2024-02-30"): 1,
        (
            4,
            None,
            -1,
            0.0,
            date(2024, 2, 29),
            datetime(2024, 2, 28, 23, 30),
            "2459000.5",
        ): 1,
        (
            5,
            "ba",
            3,
            9.0,
            date(2001, 1, 1),
            datetime(2001, 1, 1, 0, 0, 1),
            " 1.5e1x",
        ): 1,
        (6, " -7 ", 2, 0.5, date(2024, 3, 1), datetime(2024, 3, 1, 9), None): 1,
    }
}

QUERIES = [
    # window functions read the rows HAVING keeps (uexpr.md §9)
    "SELECT n, RANK() OVER (ORDER BY n DESC), COUNT(*) FROM p GROUP BY n HAVING COUNT(*) = 1",
    # dates and times as text (§4.1)
    "SELECT id FROM p WHERE strftime('%Y', d) = '2024'",
    "SELECT strftime('%Y-%m-%d %H:%M', ts), strftime('%j', d) FROM p",
    "SELECT id FROM p WHERE d = '2024-1-31'",
    "SELECT id FROM p WHERE d >= '2024-01-31'",
    "SELECT id FROM p WHERE ts < '2024-02-01 00:00:00'",
    "SELECT id FROM p WHERE ts = '2024-01-31 12:00:00.0'",
    "SELECT id FROM p WHERE ts = '2024-01-31 12:00:00'",
    "SELECT id FROM p WHERE julianday(ts) - julianday(d) > 0.4",
    # comparison affinity (§4.2)
    "SELECT id FROM p WHERE s = 9",
    "SELECT id FROM p WHERE s > 1",
    "SELECT id FROM p WHERE n = '9'",
    "SELECT id FROM p WHERE n = 'abc'",
    "SELECT id FROM p WHERE d > 2000",
    # numerals with a point are reals (§4.3)
    "SELECT COUNT(s) * 100.0 / COUNT(*), SUM(n) * 1.0 / COUNT(n) FROM p",
    "SELECT id, n * 100.0 / 3, 1.5 + n, 7.0 / 2, 7 / 2, x * 2.50 FROM p",
    "SELECT id FROM p WHERE s = 9.0 OR x > 1.25",
    # a real cast to an integer truncates, and ROUND's digits are read so (§3, §4.5)
    "SELECT id, CAST(x AS INTEGER), CAST(-x AS INTEGER), CAST(1.6 AS INTEGER) FROM p",
    "SELECT id, ROUND(x, 2.0), ROUND(x, 1.6), ROUND(1.23456, '2.7') FROM p",
    "SELECT id, 99999999999999999999 / 7, 9223372036854775807 / 7 FROM p",
    # Booleans as integers (§4.3)
    "SELECT SUM(n = 9) FROM p",
    "SELECT CAST(SUM(n > 0) AS REAL) * 100 / COUNT(*) FROM p",
    "SELECT id FROM p WHERE n",
    "SELECT id, (n > 0) + 1 FROM p",
    # division by zero is NULL (SAFE_DIVISION, §2)
    "SELECT id, 10 / n, 10 % n FROM p",
    "SELECT id, x / n FROM p WHERE n IS NOT NULL",
    # string functions (§4.4)
    "SELECT id FROM p WHERE s LIKE 'A%'",
    "SELECT id FROM p WHERE s NOT LIKE '_b%'",
    "SELECT SUBSTR(s, 2, 1), SUBSTR(s, -2), SUBSTR(s, 0, 2) FROM p",
    "SELECT id FROM p WHERE SUBSTR(s, 1, 1) = 'a'",
    "SELECT id, ABS(n), ABS(x), ABS(n - 5) FROM p",
    "SELECT id, DATE(ts), DATE(d) FROM p",
    "SELECT id FROM p WHERE DATE(ts) > '2024-01-31'",
    # built-ins (§4.4): a number read as its text
    "SELECT id, s || 'x', s || n, n || x, 'a' || s || 'b' FROM p",
    "SELECT id, LENGTH(s), LENGTH(n), LENGTH(x) FROM p",
    "SELECT id, INSTR(s, 'a'), INSTR(s, ''), INSTR('abcab', s), INSTR(n, 9) FROM p",
    "SELECT id FROM p WHERE LENGTH(s) = 2 AND INSTR(s, 'b') > 0",
    # a date or moment read as a string is its text (§4.1, §4.4)
    "SELECT id FROM p WHERE d LIKE '2024%'",
    "SELECT id, SUBSTR(ts, 1, 13), SUBSTR(d, 6), ts || '', LENGTH(d) FROM p",
    "SELECT id, INSTR(ts, ':'), d || ' ' || s FROM p",
    # text read as a number (§4.5)
    "SELECT id, CAST(s AS INTEGER), CAST(s AS REAL), CAST(w AS INTEGER) FROM p",
    "SELECT id, CAST(w AS REAL), CAST(d AS INTEGER), CAST(ts AS REAL) FROM p",
    "SELECT AVG(s), AVG(w) FROM p",
    # avg() is a real, of integers and conditions too (§4.3)
    "SELECT AVG(n), AVG(id), AVG(n > 0) FROM p",
    "SELECT id FROM p WHERE w",
    "SELECT id FROM p WHERE s OR '+-'",
    "SELECT id FROM p WHERE n > 0 OR '0.5'",
    (
        "SELECT id, '12abc' + n, n + '1.5', CAST('1.9' AS INTEGER), CAST('1e3x' AS REAL)"
        " FROM p"
    ),
    (
        "SELECT id, strftime('%Y', ts) - strftime('%Y', d), strftime('%Y%m', d) + 0,"
        " '1999' - strftime('%Y', d), strftime('%d', d) * 2 FROM p"
    ),
    "SELECT id, d - 1, ts - d, d + n, CAST(strftime('%m', ts) AS REAL) FROM p",
    "SELECT id, CAST(strftime('%Y', d) AS INTEGER) - strftime('%Y', ts) FROM p",
    "SELECT SUM(strftime('%m', d)), SUM(strftime('%Y-%m', d)), SUM(d), SUM(ts) FROM p",
    "SELECT SUM(strftime('%Y ', d)) / 7, SUM(strftime(' %m', d)) / 7 FROM p",
    (
        "SELECT id, '\u0661' + 1, n + '\u00a07', x + '1\u0663', CAST('\u0663' AS REAL),"
        " '99999999999999999999' + 0, ' 7 ' + n FROM p"
    ),
    "SELECT id FROM p WHERE n = ' 9 ' OR n = '\u0669'",
    # text read as a moment (§4.5)
    "SELECT id, strftime('%Y-%m-%d %H:%M:%S', w), DATE(w), DATETIME(w), TIME(w) FROM p",
    "SELECT id, DATETIME(ts), TIME(ts), DATETIME(d), TIME(d) FROM p",
    "SELECT id FROM p WHERE strftime('%Y', w) = '2024'",
    "SELECT id FROM p WHERE julianday(w) - julianday(d) > 0.5",
    "SELECT id, DATE(' now'), DATE('now '), julianday('9999-12-31 23:59 -01:00') FROM p",
    "SELECT id, strftime('%Y', '2024-02-30'), DATE('12:30'), TIME('2459000.5') FROM p",
    # a scalar subquery over several rows yields its first row (§2)
    "SELECT id, (SELECT q.n FROM p AS q ORDER BY q.id DESC) FROM p",
    "SELECT id FROM p WHERE n = (SELECT q.n FROM p AS q WHERE q.id > p.id ORDER BY q.id)",
]


def _sqlite_rows(sql: str, database: Database) -> list[tuple[Value, ...]]:
    connection = sqlite3.connect(":memory:")
    connection.executescript(DDL)
    for statement in dump(database, SCHEMA).split(";\n"):
        if statement.strip():
            connection.execute(statement.rstrip(";"))
    return connection.execute(sql).fetchall()


def _as_sqlite(row: tuple[Value, ...]) -> tuple[Value, ...]:
    """A row as SQLite returns it: dates and times as their text."""
    return tuple(
        v.isoformat(sep=" ")
        if isinstance(v, datetime)
        else v.isoformat()
        if isinstance(v, date | time)
        else v
        for v in row
    )


@pytest.mark.parametrize("sql", QUERIES)
@pytest.mark.parametrize("seed", [None, 0, 1, 2])
def test_a_query_evaluates_as_sqlite_runs_it(sql: str, seed: int | None) -> None:
    database = EDGES if seed is None else random_database(SCHEMA, seed, 4)
    term = translate(sql, SCHEMA)
    found = evaluate(term, database, parameters(SCHEMA))
    assert not isinstance(found, tuple)
    ours = Counter({_typed(_as_sqlite(row)): n for row, n in found.items()})
    assert ours == Counter(_typed(row) for row in _sqlite_rows(sql, database))


def _typed(row: tuple[Value, ...]) -> tuple[tuple[str, Value], ...]:
    """A row with each value's Python type, so that an integer and a real differ
    though `2 == 2.0`."""
    return tuple((type(v).__name__, v) for v in row)


def _terms(term: Term) -> set[type]:
    return {type(term)} | {t for c in term.children for t in _terms(c)}


def test_the_string_functions_have_meanings() -> None:
    term = translate(
        "SELECT strftime('%Y', d), SUBSTR(s, 2) FROM p WHERE s LIKE 'a%'", SCHEMA
    )
    assert {Format, Like, Substr} <= _terms(term)


def test_text_is_read_as_a_number_or_a_moment() -> None:
    """A date function reads text by `ReadMoment`, a cast to a number by
    `NumericPrefix` (design/dialects.md §4.5)."""
    term = translate("SELECT DATE(SUBSTR(s, 1, 10)), CAST(s AS REAL) FROM p", SCHEMA)
    assert {ReadMoment, NumericPrefix} <= _terms(term)
    assert UninterpretedFunc not in _terms(term)


def test_a_numeral_with_a_point_is_a_real() -> None:
    """`100.0` is the `Float` 100, as SQLite reads it, not a `Decimal`
    (design/dialects.md §4.3)."""
    term = translate("SELECT 100.0, 2 FROM p", SCHEMA)
    assert Const(100.0, FLOAT) in _consts(term) and Const(2, INT) in _consts(term)


def _consts(term: Term) -> set[Term]:
    found = {term} if isinstance(term, Const) else set()
    return found.union(*(_consts(c) for c in term.children))


def test_a_strftime_is_read_as_its_number_alike() -> None:
    """`strftime('%Y', d)` in arithmetic and cast to an integer are one term
    (design/dialects.md §4.5)."""
    left = translate("SELECT strftime('%Y', d) - 0 FROM p", SCHEMA)
    right = translate("SELECT CAST(strftime('%Y', d) AS INTEGER) - 0 FROM p", SCHEMA)
    assert left is right


def test_a_call_a_rewrite_does_not_state_is_uninterpreted() -> None:
    """`strftime('%W', d)` has a directive `Format` lacks: the rewrite does not cover
    it, so it is any other function, as `DATE` of text is (design/dialects.md
    §3.2.1)."""
    term = translate("SELECT strftime('%W', d) FROM p", SCHEMA)
    assert UninterpretedFunc in _terms(term) and Format not in _terms(term)


def test_now_is_the_statement_moment() -> None:
    for text in ("now", "NOW", "subsec", "SubSecond"):
        term = translate(f"SELECT strftime('%Y', '{text}') FROM p", SCHEMA)
        assert Now in _terms(term), text


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM p WHERE s LIKE 'a!%' ESCAPE '!'",
        "SELECT id FROM p WHERE s + 1 > 2",
        "SELECT SUM(s) FROM p",
        "SELECT CAST(s AS NUMERIC) FROM p",
        "SELECT CAST(d AS NUMERIC) FROM p",
        "SELECT CAST(strftime('%Y', d) AS NUMERIC) FROM p",
        "SELECT CAST(s AS VARCHAR(4)) + 1 FROM p",
        "SELECT DATETIME(ts, 'localtime') FROM p",
    ],
    ids=[
        "escape",
        "arithmetic over text",
        "sum of text",
        "numeric cast of text",
        "numeric cast of a date",
        "numeric cast of a strftime",
        "arithmetic over a cast of text",
        "a modifier",
    ],
)
def test_what_sqlite_reads_otherwise_is_unsupported(sql: str) -> None:
    with pytest.raises(UnsupportedError):
        translate(sql, SCHEMA)


def test_a_date_before_the_year_1000_dumps_as_sqlite_reads_it() -> None:
    """A date is written with four digits of year, as SQLite's date functions read
    it: `'0400-03-01'`, not `'400-03-01'` (design/generate.md §9)."""
    database: Database = {
        SCHEMA.tables[0].name: {(1, "a", 1, 1.0, date(400, 3, 1), None, None): 1}
    }
    assert _sqlite_rows("SELECT STRFTIME('%Y', d) FROM p", database) == [("0400",)]


# ---- the readings of text (design/dialects.md §4.5, §7) ---------------------------------

NUMBERS = [
    *("12abc", " 7 ", ".5", "5.", "1e3x", "1.e5", ".e5", "0x10", "abc", "-", "+-"),
    *("-0", "  -12.5e-1z", "1e", "\t3", "\u0663", ""),
]
MOMENTS = [
    *("2020-03-10", "2020-03-10T12:00:00", "2020-03-10 12:00:00.0", "2020-3-10"),
    *("2459000.5", "2020-03-10 12:00", " 2020-03-10 ", "2020-03-10Z", "12:00"),
    *("2020-03-10 12:00:00+02:00", "2020-03-10 25:00:00", "2020-02-30", "now"),
    *("2020-03-10 24:00+01:00", "2020-03-10 12:00:00.123456", "2020-13-01"),
    *("2020-03-10  T 12:00", "2020-03-10 12:00 -14:59", "2020-03-10 12:00 +15:00"),
    *("5373484.5", "-1", "9999-12-31 23:59:59.999", "2020-03-10 12:00:00.", "abc"),
]


def _seeded_moment(rng: random.Random) -> str:
    """A text near SQLite's time values, so most are read and the rest just miss."""
    if rng.random() < 0.1:
        return str(rng.uniform(1_721_000, 5_400_000))
    parts = [
        f"{rng.randint(1, 9999):04d}-{rng.randint(0, 13):02d}-{rng.randint(0, 32):02d}"
        if rng.random() < 0.8
        else "",
        rng.choice(["", " ", "T", "  ", "x"]),
        f"{rng.randint(0, 25):02d}:{rng.randint(0, 60):02d}"
        if rng.random() < 0.7
        else "",
        f":{rng.randint(0, 60):02d}" if rng.random() < 0.6 else "",
        "." + "".join(rng.choices(string.digits, k=rng.randint(0, 5)))
        if rng.random() < 0.5
        else "",
        rng.choice(["", "Z", " +01:30", "-14:59", "+15:00", "+00:00", " ", "x"]),
    ]
    return "".join(parts)


_RNG = random.Random(0)
SEEDED_MOMENTS = [_seeded_moment(_RNG) for _ in range(300)]


def _texts_database(texts: list[str]) -> Database:
    return {P: {(i, None, None, None, None, None, t): 1 for i, t in enumerate(texts)}}


def test_text_reads_as_the_number_sqlite_reads() -> None:
    """`NumericPrefix` at `Int` and `Float` gives SQLite's `CAST` of text to an integer
    and a real (design/uexpr.md §5.10)."""
    sql = "SELECT id, CAST(w AS INTEGER), CAST(w AS REAL) FROM p"
    database = _texts_database(NUMBERS)
    found = evaluate(translate(sql, SCHEMA), database, parameters(SCHEMA))
    assert not isinstance(found, tuple)
    assert Counter(found) == Counter(_sqlite_rows(sql, database))


def test_text_reads_as_the_moment_sqlite_reads() -> None:
    """`ReadMoment` gives the moment SQLite's date functions read from text, its fields
    and its Julian day, where it has a defined value (design/uexpr.md §5.10)."""
    texts = [
        t for t in MOMENTS + SEEDED_MOMENTS if t != "now" and not moment_problem(t)
    ]
    sql = "SELECT id, strftime('%Y-%m-%d %H:%M:%S', w), julianday(w) * 86400000 FROM p"
    database = _texts_database(texts)
    found = evaluate(translate(sql, SCHEMA), database, parameters(SCHEMA))
    assert not isinstance(found, tuple)
    ours = {row[0]: row[1:] for row in found}
    differ = [
        (texts[i], ours[i], (fields, millis))
        for i, fields, millis in _sqlite_rows(sql, database)
        if ours[i][0] != fields or ours[i][1] != pytest.approx(millis, abs=1)
    ]
    assert not differ, (
        f"SQLite {sqlite3.sqlite_version}: (text, ours, SQLite's) {differ}"
    )


def test_a_moment_whose_fields_no_moment_has_is_undefined() -> None:
    """SQLite writes `24:00` and seconds that rounded up as it read them, and reads a
    Julian day before the year 1: no `Timestamp` holds them (design/uexpr.md §5.10)."""
    for text in ("2020-03-10 24:00", "2020-03-10 12:00:00.9999", "1991"):
        assert moment_problem(text) is not None
    for text in ("2020-03-10 24:00+01:00", "2020-03-10 12:00:00.9999+01:00"):
        assert moment_problem(text) is None


DECIMALS = read_schema(
    "CREATE TABLE q (id INTEGER PRIMARY KEY, price DECIMAL(10, 2))", "sqlite"
)


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_a_string_literal_beside_a_decimal_is_a_real(seed: int) -> None:
    """SQLite has no exact decimal: `'1.555'` beside a `DECIMAL(10, 2)` column is the
    real 1.555, not rounded to the column's scale (design/dialects.md §4.3, §4.5)."""
    sql = "SELECT id, price + '1.555', price * '0.125', price + 1.555 FROM q"
    database = random_database(DECIMALS, seed, 4)
    found = evaluate(translate(sql, DECIMALS), database, parameters(DECIMALS))
    assert not isinstance(found, tuple)
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        "CREATE TABLE q (id INTEGER PRIMARY KEY, price DECIMAL(10, 2))"
    )
    for statement in dump(database, DECIMALS).split(";\n"):
        if statement.strip():
            connection.execute(statement.rstrip(";"))
    theirs = Counter(_typed(row) for row in connection.execute(sql).fetchall())
    assert Counter({_typed(row): n for row, n in found.items()}) == theirs
