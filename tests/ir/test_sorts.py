"""Sorts (design/uexpr.md §2): their parameters, families, joins and
comparability, and what a function sort may range over."""

import pytest

from parseval.ir.sorts import (
    BOOL,
    DATE,
    DECIMAL,
    FLOAT,
    INT,
    STRING,
    TIMESTAMP,
    DecimalSort,
    FnSort,
    StringSort,
    TupleSort,
    U,
    comparable,
    join,
    same_family,
)


@pytest.mark.parametrize(
    ("precision", "scale"), [(0, 0), (5, 6), (5, -1), (5, None), (None, 2), (True, 0)]
)
def test_a_decimal_rejects_an_invalid_precision_or_scale(
    precision: object, scale: object
) -> None:
    with pytest.raises(ValueError):
        DecimalSort(precision, scale)  # type: ignore[arg-type]


@pytest.mark.parametrize("length", [0, True, 2.0])
def test_a_string_rejects_an_invalid_length(length: object) -> None:
    with pytest.raises(ValueError):
        StringSort(length)  # type: ignore[arg-type]


def test_sorts_of_one_family_differ_only_in_their_parameters() -> None:
    assert same_family(DecimalSort(10, 2), DecimalSort(5, 0))
    assert same_family(StringSort(5), STRING)
    assert not same_family(INT, DECIMAL)
    assert not same_family(TIMESTAMP, DATE)
    assert not same_family(U, U)


def test_join_is_the_least_sort_of_one_family_above_both() -> None:
    assert join(INT, INT) == INT
    assert join(DecimalSort(10, 2), DecimalSort(10, 2)) == DecimalSort(10, 2)
    assert join(DecimalSort(10, 2), DecimalSort(5, 0)) == DECIMAL
    assert join(StringSort(5), StringSort(5)) == StringSort(5)
    assert join(StringSort(5), StringSort(10)) == STRING
    assert join(StringSort(5), STRING) == STRING
    assert join(INT, FLOAT) is None
    assert join(STRING, BOOL) is None


def test_tuples_are_comparable_column_by_column_within_families() -> None:
    assert comparable(TupleSort((INT, DecimalSort(3, 1))), TupleSort((INT, DECIMAL)))
    assert not comparable(TupleSort((INT,)), TupleSort((FLOAT,)))
    assert not comparable(TupleSort((INT,)), TupleSort((INT, INT)))
    assert not comparable(TupleSort((INT,)), INT)


def test_a_function_sort_neither_takes_u_nor_returns_a_function() -> None:
    with pytest.raises(TypeError):
        FnSort(U, U)
    with pytest.raises(TypeError):
        FnSort(INT, FnSort(INT, U))
