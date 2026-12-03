"""`ranking`: two queries as a pair is compared, without the final `ORDER BY`, `LIMIT`
and `OFFSET` both end in (design/uexpr.md §9, design/api.md §3)."""

from __future__ import annotations

from sqlglot import exp

from parseval.sql.errors import one_statement

_RANKING = ("order", "limit", "offset")


def without_shared_ranking(first: str, second: str, dialect: str) -> tuple[str, str]:
    """`first` and `second` without their final `ORDER BY`, `LIMIT` and `OFFSET` where
    they end in the same ones, compared as sqlglot writes each clause, and one of them
    is there; else both as given. Two queries that rank and cut their rows alike are
    judged by the rows they rank. A text that is not one statement raises
    `QueryError`."""
    trees = [one_statement(sql, dialect) for sql in (first, second)]
    written = [_ranking(tree) for tree in trees]
    if written[0] != written[1] or all(c is None for c in written[0]):
        return first, second
    stripped = [_unranked(tree).sql(dialect) for tree in trees]
    return stripped[0], stripped[1]


def _ranking(tree: exp.Expr) -> tuple[str | None, ...]:
    """The query's final `ORDER BY`, `LIMIT` and `OFFSET`, as sqlglot writes each."""
    clauses = (tree.args.get(key) for key in _RANKING)
    return tuple(None if c is None else c.sql() for c in clauses)


def _unranked(tree: exp.Expr) -> exp.Expr:
    """The query without its final `ORDER BY`, `LIMIT` and `OFFSET`."""
    found = tree.copy()
    for key in _RANKING:
        found.set(key, None)
    return found
