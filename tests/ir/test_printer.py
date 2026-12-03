"""The printer (design/uexpr.md §3): `show` in the notation of the docs, with
operator precedence, binders named by depth and SQL literals, and `pretty`, which
breaks what does not fit and names shared bags."""

from collections.abc import Callable
from datetime import UTC, date, datetime, time
from fractions import Fraction

import pytest
from examples import (
    group_by_sum,
    left_join,
    not_exists,
    order_by_hidden_column,
    order_by_limit,
    select_where,
)

from parseval.ir.printer import pretty, show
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
    TupleSort,
)
from parseval.ir.terms import (
    EQ3,
    GT3,
    Add,
    And3,
    Attr,
    BVar,
    Case,
    Cast,
    Const,
    DateAdd,
    DatePart,
    Exists,
    Extract,
    FVar,
    Indicator,
    IsNull,
    Lam,
    Mul,
    Neg,
    Not3,
    Now,
    Null,
    Or3,
    Squash,
    Sub,
    Term,
    TimeUnit,
    UAdd,
    UMonus,
    UMul,
)

x, y, z = FVar("x", INT), FVar("y", INT), FVar("z", INT)


@pytest.mark.parametrize(
    ("example", "text"),
    [
        (
            select_where,
            (
                "λx0. Σx1. (λx2. Σx3. r(x3) · [x3.1 > 5] · [x2 ≡ (x3.0, x3.1, x3.2)])(x1)"
                " · [x0 ≡ (x1.0)]"
            ),
        ),
        (
            group_by_sum,
            (
                "λx0. Σx1. (λx2. ‖Σx3. (λx4. Σx5. r(x5) · [x4 ≡ (x5.0, x5.1, x5.2)])(x3) · "
                "[x2 ≡ (x3.0, SUM(λx4. Σx5. (λx6. Σx7. r(x7) · [x6 ≡ (x7.0, x7.1, x7.2)])(x5) · "
                "[x5.0 ≡ x3.0] · [x4 ≡ x5.1]))]‖)(x1) · [x0 ≡ (x1.0, x1.1)]"
            ),
        ),
        (
            left_join,
            (
                "λx0. (Σx1. Σx2. r(x1) · s(x2) · [x1.2 = x2.1] · [x0 ≡ (x1.0, x1.1, x1.2, x2.0, x2.1)])"
                " + (Σx1. r(x1) · not(Σx2. s(x2) · [x1.2 = x2.1]) · [x0 ≡ (x1.0, x1.1, x1.2, NULL, NULL)])"
            ),
        ),
        (
            not_exists,
            (
                "λx0. Σx1. (λx2. Σx3. r(x3) · [NOT EXISTS(λx4. Σx5. (λx6. Σx7. s(x7) · "
                "[x7.1 = x3.2] · [x6 ≡ (x7.0, x7.1)])(x5) · [x4 ≡ (1)])] · "
                "[x2 ≡ (x3.0, x3.1, x3.2)])(x1) · [x0 ≡ (x1.0)]"
            ),
        ),
    ],
    ids=lambda value: getattr(value, "__name__", ""),
)
def test_an_example_prints_in_the_docs_notation(
    example: Callable[[], Term], text: str
) -> None:
    assert show(example()) == text
    assert str(example()) == text


def test_pretty_breaks_what_does_not_fit_and_names_shared_bags() -> None:
    # The FROM/WHERE stage is used by the groups and by SUM: it is printed once.
    assert pretty(group_by_sum(), 60) == (
        "B1 = λx0. Σx1. r(x1) · [x0 ≡ (x1.0, x1.1, x1.2)]\n"
        "\n"
        "λx0. Σx1.\n"
        "  (λx2.\n"
        "     ‖Σx3.\n"
        "        B1(x3)\n"
        "        · [x2 ≡ (x3.0,\n"
        "           SUM(λx4. Σx5.\n"
        "               B1(x5) · [x5.0 ≡ x3.0] · [x4 ≡ x5.1]))]‖)(x1)\n"
        "  · [x0 ≡ (x1.0, x1.1)]"
    )
    # Without sharing, a term that fits is printed as by `show`.
    assert pretty(select_where(), 1000) == show(select_where())


def test_an_ordered_query_prints_its_keys_and_visible_columns() -> None:
    assert show(order_by_limit()) == (
        "LIMIT(ORDER BY(λx0. Σx1. (λx2. Σx3. r(x3) · [x2 ≡ (x3.0, x3.1, x3.2)])(x1)"
        " · [x0 ≡ (x1.0, x1.1)]; (λx0. x0.0) ASC NULLS FIRST; visible 2), 10, 0)"
    )
    assert show(order_by_hidden_column()).endswith(
        "(λx0. x0.1) ASC NULLS FIRST; visible 1)"
    )


@pytest.mark.parametrize(
    ("term", "text"),
    [
        (Add(Add(x, y), z), "x + y + z"),
        (Add(x, Add(y, z)), "x + (y + z)"),
        (Sub(x, Sub(y, z)), "x - (y - z)"),
        (Mul(Add(x, y), z), "(x + y) * z"),
        (Add(x, Mul(y, z)), "x + y * z"),
        (Neg(Add(x, y)), "-(x + y)"),
        (
            And3((Or3((GT3(x, y), IsNull(z))), Not3(EQ3(x, z)))),
            "(x > y OR z IS NULL) AND NOT x = z",
        ),
        (EQ3(Add(x, y), z), "x + y = z"),
        (
            UMul(
                (
                    UAdd((Indicator(GT3(x, y)), Indicator(GT3(y, z)))),
                    Indicator(GT3(x, z)),
                )
            ),
            "([x > y] + [y > z]) · [x > z]",
        ),
        (
            UMonus(Squash(Indicator(GT3(x, y))), Indicator(GT3(y, z))),
            "‖[x > y]‖ ∸ [y > z]",
        ),
        (Lam(INT, Add(BVar(0, INT), BVar(1, INT))), "λx0. x0 + $0"),
        (
            Exists(
                Lam(
                    TupleSort((INT,)),
                    Indicator(GT3(Attr(BVar(0, TupleSort((INT,))), 0), x)),
                )
            ),
            "EXISTS(λx0. [x0.0 > x])",
        ),
    ],
)
def test_operators_are_parenthesized_by_precedence_and_binders_named_by_depth(
    term: Term, text: str
) -> None:
    assert show(term) == text


@pytest.mark.parametrize(
    ("term", "text"),
    [
        (Const(True, BOOL), "TRUE"),
        (Const(-3, INT), "-3"),
        (Const(Fraction(-5, 4), DecimalSort(4, 2)), "-1.25"),
        (Const(Fraction(1, 20), DECIMAL), "0.05"),
        (Const(Fraction(1, 3), DECIMAL), "1/3"),
        (Const(0.5, FLOAT), "0.5"),
        (Const("it's", STRING), "'it''s'"),
        (Const(date(2024, 1, 31), DATE), "DATE '2024-01-31'"),
        (Const(time(12, 30), TIME), "TIME '12:30:00'"),
        (
            Const(datetime(2024, 1, 31, 12, 30), TIMESTAMP),
            "TIMESTAMP '2024-01-31 12:30:00'",
        ),
        (
            Const(datetime(2024, 1, 31, 12, 30, tzinfo=UTC), TIMESTAMPTZ),
            "TIMESTAMPTZ '2024-01-31 12:30:00+00:00'",
        ),
        (Null(INT), "NULL"),
    ],
)
def test_a_literal_prints_as_sql_writes_it(term: Term, text: str) -> None:
    assert show(term) == text


def test_casts_cases_and_temporal_terms_print_as_sql_calls() -> None:
    day = Const(date(2024, 1, 31), DATE)
    assert show(Cast(x, DecimalSort(10, 2))) == "CAST(x AS Decimal(10, 2))"
    assert (
        show(Case(((GT3(x, y), x),), Null(INT)))
        == "CASE WHEN x > y THEN x ELSE NULL END"
    )
    assert (
        show(DateAdd(day, x, TimeUnit.MONTH)) == "DATEADD(DATE '2024-01-31', x, MONTH)"
    )
    assert show(Extract(Now(), DatePart.DOW)) == "EXTRACT(DOW FROM NOW())"
