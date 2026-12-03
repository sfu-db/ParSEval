"""Errors raised by `parseval.sql` for a query (design/api.md §2): one that is no query,
and one parseval does not translate; a term with no SQL of its meaning in a dialect
(design/coverage.md §3.4); a query's one statement, and the check that no clause goes
unread (design/uexpr.md §9)."""

from __future__ import annotations

from collections.abc import Collection
from enum import Enum

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import DialectType
from sqlglot.errors import ParseError, TokenError

from parseval.ir.specs import ParsevalError


class Feature(Enum):
    """What `UnsupportedError` could not translate (design/uexpr.md §9)."""

    STATEMENT = "statement"
    DATA_TYPE = "data type"
    CLAUSE = "query clause"
    LATERAL = "LATERAL"
    RECURSIVE_CTE = "recursive CTE"
    EXPRESSION = "expression"
    AGGREGATE = "aggregate"
    WINDOW = "window function"
    VOLATILE_FUNCTION = "volatile function"
    UNKNOWN_FUNCTION = "function without a signature"
    TABLE_FUNCTION = "table function"
    COERCION = "implicit conversion"
    CAST = "cast"


class QueryError(ParsevalError):
    """The text is no query in any dialect: not one statement, not parsed, a name the
    schema lacks, or parts that do not fit (design/api.md §2)."""


class UnsupportedError(ParsevalError):
    """Valid SQL that parseval cannot translate yet; the engine reports *unknown*."""

    def __init__(self, feature: Feature, detail: str) -> None:
        super().__init__(f"{feature.value}: {detail}")
        self.feature = feature
        self.detail = detail


class Unprobed(ParsevalError):
    """A term with no SQL of its meaning in the dialect, by its class: the branch whose
    context holds it has no probe (design/coverage.md §3.4)."""

    def __init__(self, term: str, detail: str) -> None:
        super().__init__(f"{term}: {detail}")
        self.term = term
        self.detail = detail


def check_args(node: exp.Expr, read: Collection[str]) -> None:
    """Raise `UnsupportedError` for an argument of `node` that is set, but not one of
    the arguments `read` that its translator reads: a clause it would drop
    (design/uexpr.md §9). sqlglot leaves an unset argument None or an empty list; a
    False is set, as `GROUP BY DISTINCT` sets `all`."""
    for key, value in node.args.items():
        if key not in read and value is not None and value != []:
            feature = Feature.LATERAL if key == "laterals" else Feature.CLAUSE
            raise UnsupportedError(feature, f"{key}: {node.sql()}")


def one_statement(sql: str, dialect: DialectType) -> exp.Expr:
    """The one statement of `sql` in `dialect`; `QueryError` where sqlglot does not
    tokenize or parse it, or where it is not one statement (design/api.md §2)."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except (TokenError, ParseError) as error:
        raise QueryError(str(error)) from error
    if len(statements) != 1:
        raise QueryError(f"not one statement: {sql}")
    return statements[0]
