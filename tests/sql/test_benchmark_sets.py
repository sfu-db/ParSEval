"""Translate every query of the LeetCode set (`scripts/leetcode.py`) and of BIRD
(`scripts/bird.py`), one case for each problem or database.

The queries are answers and predictions, many wrong, so these tests check what
translation alone can (design/uexpr.md §9): each query translates, or fails with a
`QueryError`, not a query of its schema, or an `UnsupportedError` naming its
feature; never with another exception.
"""

from __future__ import annotations

import contextlib

import bird
import leetcode
import pytest

from parseval.sql import QueryError, UnsupportedError, read_schema, translate

pytestmark = pytest.mark.dataset


def _queries() -> dict[tuple[str, str], tuple[str, list[str]]]:
    """Each set's problems or databases, with their DDL and their distinct queries."""
    found: dict[tuple[str, str], tuple[str, list[str]]] = {}
    for pair in leetcode.PAIRS:
        _, queries = found.setdefault(
            ("leetcode", pair.db), (leetcode.ddl(pair.db), [])
        )
        queries.extend((pair.first, pair.second))
    for case in bird.PAIRS:
        _, queries = found.setdefault(("bird", case.db), (bird.ddl(case.db), []))
        queries.extend((case.gold, case.predicted))
    return {key: (ddl, list(dict.fromkeys(qs))) for key, (ddl, qs) in found.items()}


QUERIES = _queries()
DIALECTS = {"leetcode": leetcode.DIALECT, "bird": bird.DIALECT}


@pytest.mark.parametrize(
    ("dataset", "db"), sorted(QUERIES), ids=[f"{s}-{db}" for s, db in sorted(QUERIES)]
)
def test_every_query_translates_or_names_why_not(dataset: str, db: str) -> None:
    ddl, queries = QUERIES[dataset, db]
    schema = read_schema(ddl, DIALECTS[dataset])
    for sql in queries:
        with contextlib.suppress(QueryError, UnsupportedError):
            translate(sql, schema)
