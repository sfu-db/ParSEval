"""The values of the scalar sorts (design/uexpr.md §5.6): a text read by a sort's input
function, and a value fitted to a sort's limits."""

from datetime import UTC, date, datetime, time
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
from parseval.ir.terms.scalar import ConstValue
from parseval.ir.values import fitted, half_away, read, written


@pytest.mark.parametrize(
    ("text", "sort", "value"),
    [
        (" 42 ", INT, 42),
        ("4.2", INT, None),
        ("12.345", DecimalSort(5, 2), Fraction(1235, 100)),
        ("-12.345", DecimalSort(5, 2), Fraction(-1235, 100)),
        ("1000", DecimalSort(5, 2), None),
        ("1e2", DECIMAL, Fraction(100)),
        ("0.5", FLOAT, 0.5),
        ("NaN", FLOAT, None),
        ("yes", BOOL, True),
        ("off", BOOL, False),
        ("maybe", BOOL, None),
        ("2024-02-29", DATE, date(2024, 2, 29)),
        ("2023-02-29", DATE, None),
        ("2000-4-1", DATE, date(2000, 4, 1)),
        ("12000-4-01", DATE, None),
        ("12:30", TIME, time(12, 30)),
        ("12:30+02:00", TIME, time(12, 30)),
        ("2024-01-01 10:00+02:00", TIMESTAMP, datetime(2024, 1, 1, 10)),
        ("2024-01-01 10:00", TIMESTAMP, datetime(2024, 1, 1, 10)),
        ("2024-01-01", TIMESTAMP, datetime(2024, 1, 1)),
        ("2024-1-1 10:00", TIMESTAMP, datetime(2024, 1, 1, 10)),
        ("2024-01-01 02:00+02:00", TIMESTAMPTZ, datetime(2024, 1, 1, tzinfo=UTC)),
        ("2024-01-01 02:00", TIMESTAMPTZ, None),
        (" a ", STRING, " a "),
        (" abc ", StringSort(3), " ab"),
    ],
)
def test_a_text_is_read_as_a_value_of_a_sort(
    text: str, sort: ScalarSort, value: object
) -> None:
    assert read(text, sort) == value


def test_rounding_is_half_away_from_zero_and_a_decimal_fits_its_precision() -> None:
    assert half_away(Fraction(5, 2)) == 3
    assert half_away(Fraction(-5, 2)) == -3
    assert fitted(Fraction(1, 3), DecimalSort(4, 2)) == Fraction(33, 100)
    assert fitted(Fraction(99999, 1000), DecimalSort(4, 2)) is None
    assert fitted(Fraction(1, 3), DECIMAL) == Fraction(1, 3)
    assert fitted(float("inf"), FLOAT) is None


@pytest.mark.parametrize(
    ("value", "sort"),
    [
        (True, BOOL),
        (-3, INT),
        (Fraction(-5, 4), DECIMAL),
        (Fraction(7), DECIMAL),
        (0.1, FLOAT),
        (" a'b ", STRING),
        (date(400, 3, 1), DATE),
        (time(1, 2, 3, 400), TIME),
        (datetime(2024, 1, 1, 10, 0, 5), TIMESTAMP),
        (datetime(2024, 1, 1, 10, 0, 5, 450_000), TIMESTAMP),
        (datetime(2024, 1, 1, 10, tzinfo=UTC), TIMESTAMPTZ),
    ],
    ids=lambda v: repr(v),
)
def test_a_written_value_is_read_back_as_itself(
    value: ConstValue, sort: ScalarSort
) -> None:
    text = written(value)
    assert text is not None
    assert read(text, sort) == value


def test_a_decimal_whose_expansion_does_not_end_has_no_text() -> None:
    assert written(Fraction(1, 3)) is None
    assert written(Fraction(1, 8)) == "0.125"
