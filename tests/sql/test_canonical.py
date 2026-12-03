"""Preparation (design/uexpr.md §9, steps 3–4: `canonical.py`): one spelling per
construct, array literal texts read into their elements, and one name per time
unit."""

import pytest
import sqlglot
from sqlglot import exp

from parseval.sql import UnsupportedError
from parseval.sql.canonical import _array_literal, canonicalize, unit_name


def canonical(sql: str) -> str:
    return canonicalize(sqlglot.parse_one(sql, read="postgres"), "postgres").sql(
        "postgres"
    )


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT d + '7 months'::interval", "SELECT d + INTERVAL '7' MONTH"),
        ("SELECT CAST('1 year' AS INTERVAL)", "SELECT INTERVAL '1 year'"),
        ("SELECT x = ANY(ARRAY[1, 2])", "SELECT x = 1 OR x = 2"),
        ("SELECT x < ANY('{1, 2}')", "SELECT x < '1' OR x < '2'"),
        ("SELECT x = ANY('{}')", "SELECT FALSE"),
        ("SELECT x = ANY(SELECT y FROM t)", "SELECT x = ANY(SELECT y FROM t)"),
        (
            "SELECT TRY_CAST('1 day' AS INTERVAL)",
            "SELECT TRY_CAST('1 day' AS INTERVAL)",
        ),
    ],
)
def test_canonicalization_gives_one_spelling_per_construct(
    sql: str, expected: str
) -> None:
    assert canonical(sql) == sqlglot.parse_one(expected, read="postgres").sql(
        "postgres"
    )


def test_an_array_literal_text_is_split_into_its_elements() -> None:
    elements = _array_literal('{a, "b, c" , NULL,"NULL", " d ", e\\,f}')
    assert [e.sql() for e in elements] == [
        "'a'",
        "'b, c'",
        "NULL",
        "'NULL'",
        "' d '",
        "'e,f'",
    ]
    assert all(isinstance(e, (exp.Literal, exp.Null)) for e in elements)
    assert _array_literal(" { } ") == []


@pytest.mark.parametrize("text", ["1,2", "{{1},{2}}"])
def test_an_unbraced_or_nested_array_literal_is_unsupported(text: str) -> None:
    with pytest.raises(UnsupportedError):
        _array_literal(text)


@pytest.mark.parametrize(
    ("name", "canonical"),
    [
        ("yr", "YEAR"),
        ("YEARS", "YEAR"),
        ("mins", "MINUTE"),
        ("weeks", "WEEK"),
        ("dow", "DAYOFWEEK"),
        ("day", "DAY"),
    ],
)
def test_a_unit_has_one_name_whatever_its_spelling(name: str, canonical: str) -> None:
    """By the dialect's table of date parts; a plural it lacks as its singular."""
    assert unit_name(name, "postgres") == canonical
