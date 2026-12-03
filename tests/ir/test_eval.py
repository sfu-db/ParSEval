"""The reference evaluator (design/normalize.md §6): against SQLite on queries where
SQLite and PostgreSQL agree, and on the semantics SQLite does not share."""

import math
import sqlite3
from collections import Counter
from datetime import date, datetime
from fractions import Fraction

import pytest
from rst import RS_DDL, R, S
from seeded import random_database, seeded_params

from parseval.ir.eval import (
    Params,
    ReadsParameter,
    Ties,
    evaluate,
    evaluate_value,
    tied_outcome,
)
from parseval.ir.sorts import (
    DATE,
    INT,
    STRING,
    TIMESTAMP,
    DecimalSort,
    StringSort,
)
from parseval.ir.terms import (
    LT3,
    Cast,
    Const,
    DateAdd,
    DateDiff,
    DatePart,
    DateTrunc,
    Extract,
    Null,
    TimeUnit,
    TryCast,
    Tuple,
    unordered,
)
from parseval.sql import read_schema, translate

# r and s alone, the tables SQLite loads.
SCHEMA = read_schema(RS_DDL, "postgres")
SEEDS = range(12)

# Queries on which SQLite and PostgreSQL agree: integers and NULLs, no division.
AGREED = [
    "SELECT a FROM r WHERE b > 1",
    "SELECT DISTINCT b FROM r",
    "SELECT b, SUM(c) FROM r GROUP BY b",
    "SELECT b, COUNT(*), COUNT(c), MIN(c), MAX(c) FROM r GROUP BY b",
    "SELECT COUNT(*), SUM(c) FROM r",
    "SELECT COUNT(*) FROM s WHERE c > 100",
    "SELECT SUM(DISTINCT c) FROM r",
    "SELECT r.a, s.b FROM r LEFT JOIN s ON r.c = s.c",
    "SELECT r.a, s.c FROM r JOIN s ON r.b = s.b WHERE s.c > 0",
    "SELECT r.a FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.c = r.c)",
    "SELECT r.a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.c = r.c)",
    "SELECT r.a FROM r WHERE r.b IN (SELECT s.b FROM s)",
    "SELECT r.a FROM r WHERE r.b NOT IN (SELECT s.b FROM s)",
    "SELECT r.a FROM r WHERE r.b > 1 OR EXISTS (SELECT 1 FROM s WHERE s.c = r.c)",
    "SELECT b FROM r UNION SELECT b FROM s",
    "SELECT b FROM r UNION ALL SELECT b FROM s",
    "SELECT b FROM r INTERSECT SELECT b FROM s",
    "SELECT b FROM r EXCEPT SELECT b FROM s",
    "SELECT a FROM r WHERE b = (SELECT MAX(b) FROM s)",
    "SELECT a, CASE WHEN b > 0 THEN 'p' WHEN b < 0 THEN 'n' ELSE 'z' END FROM r",
    "SELECT b, COUNT(*) FROM r GROUP BY b HAVING COUNT(*) > 1",
    "SELECT a FROM r WHERE b IS NULL OR c IS NOT NULL",
    "SELECT a, b + c, b - c, b * c, -b FROM r",
    "SELECT x.b FROM (SELECT b, c FROM r WHERE c > 0) AS x WHERE x.b < 2",
    "WITH t AS (SELECT b FROM s) SELECT COUNT(*) FROM t",
    "SELECT a FROM r WHERE b BETWEEN 0 AND 2",
    "SELECT a, RANK() OVER (ORDER BY b NULLS LAST) FROM r",
    "SELECT a, ROW_NUMBER() OVER (ORDER BY a DESC) FROM r",
    "SELECT b, SUM(c) OVER (PARTITION BY b) FROM r",
    "SELECT a, COUNT(*) OVER (ORDER BY a ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) FROM r",
    "SELECT r.a, (SELECT COUNT(*) FROM s WHERE s.b = r.b) FROM r",
    "SELECT a FROM r WHERE (b, c) = (1, 2)",
    "SELECT COALESCE(b, c, 0) FROM r",
    "SELECT r.a, s.c FROM r JOIN s ON r.b IS NOT DISTINCT FROM s.b",
    "SELECT r.a, s.c, x.c FROM r JOIN s ON r.b = s.b JOIN s AS x ON x.b = s.c",
]
ORDERED = [
    "SELECT a FROM r ORDER BY a LIMIT 2",
    "SELECT a, b FROM r ORDER BY a DESC",
    "SELECT a FROM r ORDER BY a LIMIT 2 OFFSET 1",
]


def sqlite_rows(sql: str, db) -> list[tuple]:
    connection = sqlite3.connect(":memory:")
    connection.executescript(RS_DDL)
    for path, rows in db.items():
        for row, count in rows.items():
            marks = ", ".join("?" * len(row))
            for _ in range(count):
                connection.execute(f"INSERT INTO {path[-1]} VALUES ({marks})", row)
    return connection.execute(sql).fetchall()


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("sql", AGREED)
def test_a_query_evaluates_as_in_sqlite(sql, seed):
    db = random_database(SCHEMA, seed)
    term = translate(sql, SCHEMA)
    assert evaluate(term, db, seeded_params(seed)) == Counter(sqlite_rows(sql, db))


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("sql", ORDERED)
def test_ordered_queries_agree_with_sqlite(sql, seed):
    db = random_database(SCHEMA, seed)
    term = translate(sql, SCHEMA)
    assert evaluate(term, db, seeded_params(seed)) == tuple(sqlite_rows(sql, db))


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize(
    "sql", ["SELECT a, b FROM r ORDER BY a DESC", "SELECT a FROM r ORDER BY b, c"]
)
def test_an_ordered_query_read_as_a_bag_has_its_rows(sql, seed):
    """`unordered` is the bag of an ordered query's rows (design/uexpr.md §4.6, §6)."""
    db = random_database(SCHEMA, seed)
    term = translate(sql, SCHEMA)
    params = seeded_params(seed)
    assert evaluate(unordered(term), db, params) == Counter(evaluate(term, db, params))


# ---- what SQLite does differently ----

DB = {R: {(1, 0, 5): 1, (2, 2, 6): 1}, S: {(0, 1): 2}}
PARAMS = seeded_params(0)


def run(sql, db=DB, params=PARAMS):
    return evaluate(translate(sql, SCHEMA), db, params)


# A partial operation where it fails takes the interpretation's value of
# `undefined:<operator>` (design/uexpr.md §5.4); this one gives 42.
UNDEFINED = Params(PARAMS.tiebreak, PARAMS.now, PARAMS.zone, lambda func, args: 42)


def test_division_by_zero_takes_an_arbitrary_value():
    assert run("SELECT c / b FROM r", params=UNDEFINED) == {(42,): 1, (3,): 1}


def test_rows_filtered_by_where_are_not_evaluated():
    assert run("SELECT c / b FROM r WHERE b <> 0") == {(3,): 1}


def test_a_conjunct_of_a_where_probes_and_filters_alone():
    """`[φ ∧ ψ]` is planned as `[φ]·[ψ]` (design/normalize.md §6): `r.b = s.b` probes
    `s`, so `SIGN`, an uninterpreted function, is read on the one joined pair, not on
    the nine pairs of the product."""
    calls = []

    def functions(func, args):
        calls.append(args)
        return 1

    params = Params(PARAMS.tiebreak, PARAMS.now, PARAMS.zone, functions)
    db = {
        R: {(1, 0, 5): 1, (2, 2, 6): 1, (3, 7, 7): 1},
        S: {(0, 1): 1, (8, 1): 1, (9, 1): 1},
    }
    sql = "SELECT r.a FROM r, s WHERE SIGN(r.a + s.c) = 1 AND r.b = s.b"
    assert run(sql, db, params) == {(1,): 1}
    assert len(calls) == 1


def test_a_table_is_looked_up_by_every_known_column():
    """`r.b = s.b` and `r.c = s.c` put each column of `s` in a class `r` makes known
    (design/normalize.md §6): `s` is looked up by both at once, so `SIGN`, read first,
    is read on the one row of `s` that meets both, not on the three that meet `b`."""
    calls = []

    def functions(func, args):
        calls.append(args)
        return 1

    params = Params(PARAMS.tiebreak, PARAMS.now, PARAMS.zone, functions)
    db = {R: {(1, 0, 5): 1}, S: {(0, 5): 1, (0, 6): 1, (0, 7): 1}}
    sql = "SELECT r.a FROM r, s WHERE SIGN(r.a + s.c) = 1 AND r.b = s.b AND r.c = s.c"
    assert run(sql, db, params) == {(1,): 1}
    assert len(calls) == 1


def test_a_join_follows_its_equalities_before_a_constant_lookup():
    """Each of `x` and `y` can be looked up at the constant `c = 0`, and `z` ties
    them (design/normalize.md §6): the join binds `x`, then `z` along `z.b = x.a`,
    then `y` along `z.c = y.a`, so `SIGN` is read on the one tied pair, not on the
    nine pairs of `x` and `y`."""
    calls = []

    def functions(func, args):
        calls.append(args)
        return 1

    params = Params(PARAMS.tiebreak, PARAMS.now, PARAMS.zone, functions)
    db = {R: {(1, 0, 0): 1, (2, 0, 0): 1, (3, 0, 0): 1}, S: {(1, 2): 1}}
    sql = (
        "SELECT x.a FROM r x, r y, s z WHERE x.c = 0 AND y.c = 0"
        " AND z.b = x.a AND z.c = y.a AND SIGN(x.b + y.b) = 1"
    )
    assert run(sql, db, params) == {(1,): 1}
    assert len(calls) == 1


def test_a_correlated_join_starts_at_the_outer_row_before_a_constant():
    """`z` can be looked up at the outer row (`z.b = r.a`) and `y` at the constant
    `c = 0` (design/normalize.md §6): for each outer row the join starts at `z`, which
    only `r.a = 1` finds and which ties no `y`, so `SIGN(y.b)` is never read, where
    starting at `y` reads it on every `y` for each of the three outer rows."""
    calls = []

    def functions(func, args):
        calls.append(args)
        return 1

    params = Params(PARAMS.tiebreak, PARAMS.now, PARAMS.zone, functions)
    db = {R: {(1, 0, 0): 1, (2, 0, 0): 1, (3, 0, 0): 1}, S: {(1, 9): 1}}
    sql = (
        "SELECT r.a FROM r WHERE NOT EXISTS (SELECT 1 FROM r y, s z"
        " WHERE y.c = 0 AND z.b = r.a AND y.a = z.c AND SIGN(y.b) = 1)"
    )
    assert run(sql, db, params) == {(1,): 1, (2,): 1, (3,): 1}
    assert not calls


def test_a_case_branch_is_evaluated_only_when_chosen():
    sql = "SELECT CASE WHEN b = 0 THEN 0 ELSE c / b END FROM r"
    assert run(sql) == {(0,): 1, (3,): 1}


def test_a_scalar_subquery_with_two_rows_takes_an_arbitrary_value():
    assert run("SELECT (SELECT s.b FROM s) FROM r", params=UNDEFINED) == {(42,): 2}


def test_integer_division_truncates_toward_zero():
    assert run("SELECT -7 / 2, -7 % 2 FROM r WHERE a = 1") == {(-3, -1): 1}


def test_decimal_arithmetic_is_exact():
    sql = "SELECT CAST(1 AS DECIMAL(5, 2)) / 3 FROM r WHERE a = 1"
    assert run(sql) == {(Fraction(1, 3),): 1}


def test_avg_of_integers_is_exact():
    assert run("SELECT AVG(c) FROM r") == {(Fraction(11, 2),): 1}


def test_a_float_sum_past_the_largest_double_is_infinite():
    """As IEEE 754 rounds, and as SQLite answers (design/uexpr.md §2)."""
    big = "CAST(1.7e308 AS DOUBLE PRECISION)"
    db = {R: {(1, 0, 0): 1, (2, 0, 0): 1}, S: {}}
    assert run(f"SELECT SUM({big}), AVG({big}) FROM r", db) == {(math.inf, math.inf): 1}


def test_ties_are_broken_by_the_tie_breaker():
    db = {R: {(1, 0, 5): 1, (2, 0, 5): 1, (3, 0, 5): 1}, S: {}}
    outcomes = {
        run("SELECT a FROM r ORDER BY b LIMIT 1", db, seeded_params(seed))
        for seed in range(20)
    }
    assert len(outcomes) > 1  # τ decides
    assert all(len(rows) == 1 for rows in outcomes)


# Where τ decides an outcome (design/normalize.md §6): r's rows (a, b, c), b tied.
TIED = {R: {(1, 0, 5): 1, (2, 0, 5): 1, (3, 1, 5): 1}, S: {}}
TIES = [
    ("SELECT a FROM r ORDER BY b LIMIT 1", Ties(cut=True, order=False)),
    ("SELECT a FROM r ORDER BY b LIMIT 1 OFFSET 1", Ties(cut=True, order=False)),
    ("SELECT a FROM r ORDER BY b LIMIT 2", Ties(cut=False, order=True)),
    ("SELECT a FROM r ORDER BY b DESC LIMIT 1", Ties(cut=False, order=False)),
    ("SELECT c FROM r ORDER BY b LIMIT 1", Ties(cut=False, order=False)),
    ("SELECT a FROM r ORDER BY b", Ties(cut=False, order=True)),
    ("SELECT a FROM r ORDER BY b, a", Ties(cut=False, order=False)),
    ("SELECT a FROM r LIMIT 1", Ties(cut=True, order=False)),
    (
        "SELECT a FROM r WHERE a IN (SELECT a FROM r ORDER BY b LIMIT 1)",
        Ties(cut=True, order=False),
    ),
    ("SELECT a FROM r", Ties(cut=False, order=False)),
]


@pytest.mark.parametrize(("sql", "ties"), TIES, ids=[sql for sql, _ in TIES])
def test_the_evaluator_says_where_the_tie_breaker_decides(sql, ties):
    """A LIMIT cutting through tied rows that show differently decides anywhere; tied
    rows that show alike, a tie away from the cut, or one the keys break do not."""
    assert tied_outcome(translate(sql, SCHEMA), TIED, PARAMS)[1] == ties


# ---- values ----


def value(term):
    return evaluate_value(term, {}, UNDEFINED)


def test_casts_convert_round_and_cut_and_a_failed_cast_is_arbitrary():
    assert value(Cast(Const("12", STRING), INT)) == 12
    assert value(Cast(Const("x", STRING), INT)) == 42
    assert value(TryCast(Const("x", STRING), INT)) is None
    assert value(Cast(Const(Fraction(5, 2), DecimalSort(3, 1)), INT)) == 3
    assert value(Cast(Const(Fraction(-5, 2), DecimalSort(3, 1)), INT)) == -3
    too_wide = Cast(Const(Fraction(12345, 100), DecimalSort(5, 2)), DecimalSort(3, 1))
    assert value(too_wide) == 42
    assert value(
        Cast(Const(Fraction(1234, 100), DecimalSort(4, 2)), DecimalSort(3, 1))
    ) == Fraction(123, 10)
    assert value(Cast(Const("abcdef", STRING), StringSort(3))) == "abc"


def test_temporal_operations_follow_the_calendar():
    jan31 = Const(date(2024, 1, 31), DATE)
    assert value(DateAdd(jan31, Const(1, INT), TimeUnit.MONTH)) == date(2024, 2, 29)
    assert value(DateDiff(Const(date(2024, 3, 30), DATE), jan31, TimeUnit.MONTH)) == 1
    assert value(DateDiff(Const(date(2024, 2, 29), DATE), jan31, TimeUnit.MONTH)) == 0
    assert value(Extract(Const(date(2024, 3, 10), DATE), DatePart.DOW)) == 0  # Sunday
    noon = Const(datetime(2024, 3, 13, 12, 45), TIMESTAMP)
    assert value(DateTrunc(noon, TimeUnit.WEEK)) == datetime(2024, 3, 11)


def test_row_comparisons_stop_at_the_first_unequal_pair():
    one_null = Tuple((Const(1, INT), Null(INT)))
    assert value(LT3(one_null, Tuple((Const(2, INT), Const(0, INT))))) is True
    assert value(LT3(one_null, Tuple((Const(1, INT), Const(0, INT))))) is None


def test_reading_a_parameter_without_parameters_is_reported():
    with pytest.raises(ReadsParameter):
        evaluate_value(Cast(Const("x", STRING), INT), {})
    assert evaluate_value(Cast(Const("12", STRING), INT), {}) == 12
