"""Implicit promotion, common sorts, and casts folded on constants
(design/uexpr.md §5.6, §9: `coercion.py`)."""

from datetime import date, datetime
from fractions import Fraction

import pytest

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
    ScalarSort,
    StringSort,
)
from parseval.ir.terms import Cast, Const, FVar, Null
from parseval.sql import Feature, UnsupportedError
from parseval.sql.coercion import cast, promote, unify

MONEY = DecimalSort(10, 2)


@pytest.mark.parametrize(
    ("left", "right", "target"),
    [
        (INT, MONEY, DECIMAL),
        (MONEY, DecimalSort(5, 0), DECIMAL),
        (MONEY, FLOAT, FLOAT),
        (INT, FLOAT, FLOAT),
        (DATE, TIMESTAMP, TIMESTAMP),
        (TIMESTAMP, TIMESTAMPTZ, TIMESTAMPTZ),
        (DATE, TIMESTAMPTZ, TIMESTAMPTZ),
    ],
)
def test_promote_gives_the_common_sort_of_two_sorts(
    left: ScalarSort, right: ScalarSort, target: ScalarSort
) -> None:
    assert promote(left, right) == target
    assert promote(right, left) == target


@pytest.mark.parametrize(
    ("left", "right"), [(INT, STRING), (BOOL, INT), (TIME, TIMESTAMP), (DATE, INT)]
)
def test_sorts_without_an_implicit_conversion_are_unsupported(
    left: ScalarSort, right: ScalarSort
) -> None:
    """SQLite and MySQL convert between them; the IR's sorts do not (design/uexpr.md
    §9)."""
    with pytest.raises(UnsupportedError) as raised:
        promote(left, right)
    assert raised.value.feature is Feature.COERCION


def test_unify_casts_the_operand_of_the_narrower_sort() -> None:
    i, n = FVar("i", INT), FVar("n", MONEY)
    assert unify(i, n) == (Cast(i, DECIMAL), n)
    assert unify(n, Const(1, INT)) == (n, Const(Fraction(1), DECIMAL))
    assert unify(i, i) == (i, i)


def test_cast_folds_constants_and_null() -> None:
    """By the evaluator's casts, the only ones (design/uexpr.md §5.6)."""
    assert cast(Const(1, INT), MONEY) == Const(Fraction(1), MONEY)
    assert cast(Const(Fraction(5, 2), DECIMAL), INT) == Const(3, INT)
    assert cast(Const("2024-01-31", STRING), DATE) == Const(date(2024, 1, 31), DATE)
    assert cast(Const(date(2024, 1, 31), DATE), TIMESTAMP) == Const(
        datetime(2024, 1, 31), TIMESTAMP
    )
    assert cast(Const(True, BOOL), INT) == Const(1, INT)
    assert cast(Null(INT), DATE) == Null(DATE)
    assert cast(Const("abcdef", STRING), StringSort(3)) == Const("abc", StringSort(3))
    assert cast(Const(12345, INT), StringSort(2)) == Const("12", StringSort(2))
    assert cast(Const(0.1, FLOAT), MONEY) == Const(Fraction(1, 10), MONEY)
    s = FVar("s", StringSort(5))
    assert cast(s, StringSort(3)) == Cast(s, StringSort(3))
    assert unify(s, Const("a long string", STRING)) == (
        s,
        Const("a long string", STRING),
    )


def test_cast_keeps_what_cannot_be_folded() -> None:
    i = FVar("i", INT)
    assert cast(i, FLOAT) == Cast(i, FLOAT)
    assert cast(Const("abc", STRING), INT) == Cast(Const("abc", STRING), INT)
    assert cast(Const(10**9, INT), MONEY) == Cast(Const(10**9, INT), MONEY)
    assert cast(i, INT) is i
