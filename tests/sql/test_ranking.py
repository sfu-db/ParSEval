"""A pair's shared ranking (design/uexpr.md §9): two queries that end in the same
`ORDER BY`, `LIMIT` and `OFFSET` are compared without them; any other pair as
given."""

from __future__ import annotations

import pytest

from parseval.sql import without_shared_ranking

FIRST = "SELECT a FROM r ORDER BY a LIMIT 1"

STRIPPED = [
    ("one ranking", FIRST, "SELECT a FROM r WHERE b > 1 ORDER BY a LIMIT 1"),
    (
        "a set operation's",
        FIRST,
        "SELECT a FROM r UNION ALL SELECT a FROM r ORDER BY a LIMIT 1",
    ),
    (
        "an offset too",
        "SELECT a FROM r ORDER BY a LIMIT 2 OFFSET 3",
        "SELECT a FROM s ORDER BY a LIMIT 2 OFFSET 3",
    ),
]

KEPT = [
    ("another limit", FIRST, "SELECT a FROM r ORDER BY a LIMIT 2"),
    ("another order", FIRST, "SELECT a FROM r ORDER BY a DESC LIMIT 1"),
    ("one ranked", FIRST, "SELECT a FROM r"),
    ("none", "SELECT a FROM r", "SELECT a FROM s"),
]


@pytest.mark.parametrize(
    ("first", "second"), [p[1:] for p in STRIPPED], ids=[p[0] for p in STRIPPED]
)
def test_a_shared_ranking_is_stripped_from_both(first: str, second: str) -> None:
    for sql in without_shared_ranking(first, second, "sqlite"):
        assert "ORDER BY" not in sql and "LIMIT" not in sql and "OFFSET" not in sql


@pytest.mark.parametrize(
    ("first", "second"), [p[1:] for p in KEPT], ids=[p[0] for p in KEPT]
)
def test_a_pair_whose_rankings_differ_is_kept_as_given(first: str, second: str) -> None:
    assert without_shared_ranking(first, second, "sqlite") == (first, second)
