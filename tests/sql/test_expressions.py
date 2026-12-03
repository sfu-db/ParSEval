"""Scalar and boolean expressions (design/uexpr.md §9: `expressions.py`): each
translates to its term in every dialect's spelling, strings keep the lengths their
columns and casts give, and ill-sorted or unsupported expressions are errors."""

from datetime import UTC, date, datetime, time
from fractions import Fraction

import pytest
from sqlglot import exp, parse_one
from sqlglot.optimizer.qualify import qualify
from sqlglot.schema import MappingSchema

from parseval.ir.sorts import (
    BOOL,
    DATE,
    DECIMAL,
    FLOAT,
    INT,
    STRING,
    TIME,
    TIMESTAMP,
    TIMESTAMPTZ,
    DecimalSort,
    StringSort,
)
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    Add,
    And3,
    Case,
    Cast,
    Const,
    DateAdd,
    DateDiff,
    DatePart,
    DateTrunc,
    Div,
    Extract,
    FVar,
    IsNull,
    Like,
    Mul,
    Neg,
    Not3,
    Now,
    Null,
    NullSafeEQ,
    Or3,
    Round,
    SortError,
    Substr,
    Term,
    TimeUnit,
    Trunc,
    TryCast,
    Tuple,
    UninterpretedFunc,
)
from parseval.ir.values import read
from parseval.sql import UnsupportedError
from parseval.sql.canonical import prepare
from parseval.sql.coercion import scalar
from parseval.sql.datatypes import sql_type
from parseval.sql.dialects import dialect_of
from parseval.sql.expressions import Context, Expressions

MONEY = DecimalSort(10, 2)
MICROS = TimeUnit.MICROSECOND
COLUMNS = {
    name: FVar(name, sort)
    for name, sort in {
        "i": INT,
        "j": INT,
        "n": MONEY,
        "f": FLOAT,
        "s": STRING,
        "v": StringSort(5),
        "b": BOOL,
        "d": DATE,
        "t": TIME,
        "ts": TIMESTAMP,
        "ts2": TIMESTAMP,
        "tz": TIMESTAMPTZ,
    }.items()
}
i, j, n, f, s, b, d, ts, ts2, tz = (
    COLUMNS[name] for name in ("i", "j", "n", "f", "s", "b", "d", "ts", "ts2", "tz")
)


def node(sql: str, dialect: str = "postgres") -> exp.Expr:
    """`sql` as `translate` sees it: qualified, canonicalized and typed by sqlglot over
    a table `t` with the columns of `COLUMNS`."""
    columns = {name: sql_type(scalar(var)) for name, var in COLUMNS.items()}
    table = MappingSchema({"t": columns}, dialect=dialect)
    select = parse_one(f"SELECT {sql} FROM t", read=dialect)
    metadata = dialect_of(dialect).expression_metadata
    qualified = qualify(select, schema=table, dialect=dialect)
    select = prepare(qualified, dialect, table, metadata)
    assert isinstance(select, exp.Select)
    first: exp.Expr = select.expressions[0].unalias()
    return first


class _Columns(Context):
    """The columns of `COLUMNS`; qualify normalizes names for the dialect
    (Snowflake upper-cases them)."""

    def column(self, node: exp.Column) -> Term:
        return COLUMNS[node.name.lower()]


def translate(sql: str, dialect: str = "postgres") -> Term:
    return Expressions(_Columns(), dialect_of(dialect)).translate(node(sql, dialect))


def c(value: object, sort: object = INT) -> Const:
    return Const(value, sort)  # type: ignore[arg-type]


CASES: list[tuple[str, Term]] = [
    # literals
    ("1", c(1)),
    ("1.25", c(Fraction(5, 4), DecimalSort(3, 2))),
    ("0.5", c(Fraction(1, 2), DecimalSort(1, 1))),
    ("1e3", c(1000.0, FLOAT)),
    ("'abc'", c("abc", STRING)),
    ("TRUE", c(True, BOOL)),
    ("NULL", Null(STRING)),
    ("-5", c(-5)),
    ("-1.5", c(Fraction(-3, 2), DecimalSort(2, 1))),
    ("-i", Neg(i)),
    ("DATE '2024-01-31'", c(date(2024, 1, 31), DATE)),
    # arithmetic and implicit casts
    ("i + 1", Add(i, c(1))),
    ("i + n", Add(Cast(i, DECIMAL), n)),
    ("n + 1", Add(n, c(Fraction(1), DECIMAL))),
    ("i * f", Mul(Cast(i, FLOAT), f)),
    ("i / 2", Div(i, c(2))),
    # comparisons and untyped literals
    ("i = NULL", EQ3(i, Null(INT))),
    ("NULL = i", EQ3(Null(INT), i)),
    ("d = '2024-01-31'", EQ3(d, c(date(2024, 1, 31), DATE))),
    ("ts > '2024-01-01'", GT3(ts, c(datetime(2024, 1, 1), TIMESTAMP))),
    ("d < ts", LT3(Cast(d, TIMESTAMP), ts)),
    (
        "tz = '2024-01-01 02:00+02:00'",
        EQ3(tz, c(datetime(2024, 1, 1, tzinfo=UTC), TIMESTAMPTZ)),
    ),
    (
        "tz = '2024-01-01 02:00'",
        EQ3(tz, Cast(c("2024-01-01 02:00", STRING), TIMESTAMPTZ)),
    ),
    # PostgreSQL's `time` input ignores an offset.
    ("t = '12:30+02:00'", EQ3(COLUMNS["t"], c(time(12, 30), TIME))),
    ("(i, j) = (1, NULL)", EQ3(Tuple((i, j)), Tuple((c(1), Null(INT))))),
    # logic
    ("i > 1 AND j < 2 AND b", And3((GT3(i, c(1)), LT3(j, c(2)), b))),
    ("(i > 1 OR b) AND NOT b", And3((Or3((GT3(i, c(1)), b)), Not3(b)))),
    ("i IS NULL", IsNull(i)),
    ("b IS TRUE", NullSafeEQ(b, c(True, BOOL))),
    ("i IS NOT DISTINCT FROM j", NullSafeEQ(i, j)),
    ("i IS DISTINCT FROM j", Not3(NullSafeEQ(i, j))),
    ("i BETWEEN 1 AND 2", And3((GTE3(i, c(1)), LTE3(i, c(2))))),
    ("i IN (1, 2)", Or3((EQ3(i, c(1)), EQ3(i, c(2))))),
    ("i IN (1)", EQ3(i, c(1))),
    ("s LIKE 'a%'", Like(s, c("a%", STRING), False)),
    ("s ILIKE 'a%'", Like(s, c("a%", STRING), True)),
    # conditional expressions
    (
        "CASE WHEN b THEN 1 ELSE 2.5 END",
        Case(((b, c(Fraction(1), DECIMAL)),), c(Fraction(5, 2), DecimalSort(2, 1))),
    ),
    (
        "CASE i WHEN 1 THEN 'a' END",
        Case(((EQ3(i, c(1)), c("a", STRING)),), Null(STRING)),
    ),
    ("CASE WHEN b THEN NULL ELSE i END", Case(((b, Null(INT)),), i)),
    (
        (
            "CASE WHEN i = 1 THEN CAST(s AS VARCHAR(5)) "
            "WHEN i = 2 THEN CAST(s AS VARCHAR(10)) ELSE 'abc' END"
        ),
        Case(
            (
                (EQ3(i, c(1)), Cast(s, StringSort(5))),
                (EQ3(i, c(2)), Cast(s, StringSort(10))),
            ),
            c("abc", STRING),
        ),
    ),
    ("COALESCE(i, 0)", Case(((Not3(IsNull(i)), i),), c(0))),
    ("COALESCE(n, i)", Case(((Not3(IsNull(n)), n),), Cast(i, DECIMAL))),
    ("NULLIF(i, 0)", Case(((EQ3(i, c(0)), Null(INT)),), i)),
    # casts
    ("CAST(i AS NUMERIC(10,2))", Cast(i, MONEY)),
    ("CAST('12.345' AS NUMERIC(5,2))", c(Fraction(1235, 100), DecimalSort(5, 2))),
    ("CAST('abc' AS INT)", Cast(c("abc", STRING), INT)),
    ("CAST(NULL AS DATE)", Null(DATE)),
    ("1::numeric", c(Fraction(1), DECIMAL)),
    ("TRY_CAST(s AS INT)", TryCast(s, INT)),
    ("TRY_CAST('12' AS INT)", c(12)),
    ("TRY_CAST('abc' AS INT)", Null(INT)),
    ("TRY_CAST(NULL AS INT)", Null(INT)),
    # functions
    ("ROUND(n, 1)", Round(n, c(1))),
    ("ROUND(n)", Round(n, c(0))),
    ("TRUNC(f)", Trunc(f, c(0))),
    # `||` is uninterpreted like any other function (design/uexpr.md §5.9).
    ("s || i", UninterpretedFunc("concat", (s, Cast(i, STRING)), STRING)),
    ("UPPER(s)", UninterpretedFunc("UPPER", (s,), STRING)),
    ("LENGTH(s)", UninterpretedFunc("length", (s,), INT)),
    ("LENGTH(i)", UninterpretedFunc("LENGTH", (i,), INT)),
    ("ABS(n)", Case(((LT3(n, Const(read("0", MONEY), MONEY)), Neg(n)),), n)),
    ("SUBSTRING(s, 1, 2)", Substr(s, c(1), c(2))),
    ("SUBSTRING(s, 3)", Substr(s, c(3), None)),
    # temporal
    ("d + INTERVAL '1 month'", DateAdd(d, c(1), TimeUnit.MONTH)),
    ("d + INTERVAL '1 year'", DateAdd(d, c(12), TimeUnit.MONTH)),
    ("d - INTERVAL '2 weeks'", DateAdd(d, c(-14), TimeUnit.DAY)),
    (
        "ts + INTERVAL '1 day 2 hours'",
        DateAdd(DateAdd(ts, c(1), TimeUnit.DAY), c(7_200_000_000), MICROS),
    ),
    ("d + INTERVAL '3 hours'", DateAdd(Cast(d, TIMESTAMP), c(10_800_000_000), MICROS)),
    ("d + 3", DateAdd(d, c(3), TimeUnit.DAY)),
    ("d - 3", DateAdd(d, c(-3), TimeUnit.DAY)),
    ("d - d", DateDiff(d, d, TimeUnit.DAY)),
    ("date_trunc('month', ts)", DateTrunc(ts, TimeUnit.MONTH)),
    ("EXTRACT(DOW FROM ts)", Extract(ts, DatePart.DOW)),
    ("CURRENT_DATE", Cast(Now(), DATE)),
    ("NOW()", Now()),
]


@pytest.mark.parametrize(("sql", "term"), CASES, ids=[sql for sql, _ in CASES])
def test_an_expression_translates_to_its_term(sql: str, term: Term) -> None:
    assert translate(sql) == term


@pytest.mark.parametrize(
    ("sql", "dialect", "term"),
    [
        ("DATE_ADD(d, INTERVAL 1 DAY)", "mysql", DateAdd(d, c(1), TimeUnit.DAY)),
        ("DATE_SUB(d, INTERVAL 1 YEAR)", "mysql", DateAdd(d, c(-12), TimeUnit.MONTH)),
        ("DATEADD(month, 1, d)", "snowflake", DateAdd(d, c(1), TimeUnit.MONTH)),
        # SQL Server counts the unit boundaries crossed (design/uexpr.md §5.7).
        (
            "DATEDIFF(month, ts, ts2)",
            "tsql",
            DateDiff(
                DateTrunc(ts2, TimeUnit.MONTH),
                DateTrunc(ts, TimeUnit.MONTH),
                TimeUnit.MONTH,
            ),
        ),
        (
            "DATEDIFF(year, ts, ts2)",
            "tsql",
            Div(
                DateDiff(
                    DateTrunc(ts2, TimeUnit.YEAR),
                    DateTrunc(ts, TimeUnit.YEAR),
                    TimeUnit.MONTH,
                ),
                c(12),
            ),
        ),
        ("IF(b, 1, 2)", "mysql", Case(((b, c(1)),), c(2))),
    ],
)
def test_a_dialect_spelling_translates_to_the_canonical_term(
    sql: str, dialect: str, term: Term
) -> None:
    assert translate(sql, dialect) == term


def test_a_string_has_a_length_only_from_its_column_or_a_cast() -> None:
    v = COLUMNS["v"]
    # A literal next to a bounded string stays unbounded: it is neither cut nor an error.
    assert translate("v = 'a long string'") == EQ3(v, c("a long string", STRING))
    # String functions give unbounded strings.
    assert translate("v || s") == UninterpretedFunc("concat", (v, s), STRING)
    # Casts to a length keep the first characters.
    assert translate("CAST('abcdef' AS VARCHAR(3))") == c("abc", StringSort(3))
    assert translate("CAST(v AS CHAR(2))") == Cast(v, StringSort(2))
    assert translate("CASE WHEN b THEN v ELSE 'xyz' END").sort == STRING


@pytest.mark.parametrize(
    ("sql", "error"),
    [("i = s", UnsupportedError), ("b + 1", UnsupportedError), ("d + ts", SortError)],
)
def test_an_ill_sorted_expression_is_rejected(sql: str, error: type[Exception]) -> None:
    """Operands of two families are unsupported, as SQLite and MySQL convert between
    them (design/uexpr.md §9); an operator the IR does not define on its sorts is the
    IR's `SortError`."""
    with pytest.raises(error):
        translate(sql)


def test_condition_must_be_bool() -> None:
    resolver = Expressions(_Columns(), dialect_of(None))
    assert resolver.condition(node("i > 1")) == GT3(i, c(1))
    with pytest.raises(UnsupportedError):
        resolver.condition(node("i + 1"))


@pytest.mark.parametrize(
    "sql",
    [
        "foo(i)",
        "SUM(i)",
        "(SELECT 1)",
        "i IN (SELECT 1)",
        "ROW_NUMBER() OVER ()",
        "EXTRACT(EPOCH FROM ts)",
        "ts + INTERVAL '1 fortnight'",
    ],
)
def test_an_expression_scalar_translation_does_not_cover_is_unsupported(
    sql: str,
) -> None:
    with pytest.raises(UnsupportedError):
        translate(sql)
