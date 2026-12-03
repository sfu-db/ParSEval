"""Identifier normalization shared by DDL and queries (design/uexpr.md §5.8)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypeVar

from sqlglot import exp
from sqlglot.dialects import TSQL, DuckDB, Postgres, Snowflake, SQLite
from sqlglot.dialects.dialect import Dialect, DialectType, NormalizationStrategy
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

E = TypeVar("E", bound=exp.Expr)


def normalize(expression: E, dialect: DialectType) -> E:
    """Normalize every identifier in `expression` as `dialect` resolves names, so
    that canonical names compare with plain `==`."""
    return normalize_identifiers(expression, dialect=dialect)


def normalize_name(name: str, dialect: DialectType) -> str:
    """Normalize a bare name, such as a default schema, as an unquoted identifier."""
    return normalize(exp.to_identifier(name), dialect).name


def function_name(name: str, dialect: DialectType) -> str:
    """A function's name as `dialect` resolves it, where it is declared and where it
    is called alike: as an unquoted identifier, but in lower case where the
    dialect's identifiers are case-sensitive, since its functions' names are not, as
    MySQL's (design/dialects.md §6.6)."""
    found = normalize_name(name, dialect)
    strategy = Dialect.get_or_raise(dialect).NORMALIZATION_STRATEGY
    return found.lower() if strategy is NormalizationStrategy.CASE_SENSITIVE else found


_DEFAULT_SCHEMAS: tuple[tuple[type[Dialect], str], ...] = (
    (Postgres, "public"),  # also Redshift
    (Snowflake, "public"),
    (TSQL, "dbo"),
    (DuckDB, "main"),
    (SQLite, "main"),
)


def default_schema(dialect: DialectType) -> str | None:
    """The schema an unqualified table belongs to by default in `dialect`, if it
    has a fixed one."""
    resolved = Dialect.get_or_raise(dialect)
    for kind, schema in _DEFAULT_SCHEMAS:
        if isinstance(resolved, kind):
            return schema
    return None


@dataclass(frozen=True)
class Namespace:
    """The normalized default schema that completes table and function names
    (design/uexpr.md §9)."""

    db: str | None

    @classmethod
    def of(cls, dialect: DialectType) -> Namespace:
        """The dialect's fixed default schema, if it has one."""
        db = default_schema(dialect)
        return cls(normalize_name(db, dialect) if db is not None else None)

    def complete(self, parts: tuple[str, ...]) -> tuple[str, ...]:
        """The qualified path of a table or function name: an unqualified name gets
        `db`."""
        if len(parts) == 1 and self.db is not None:
            return (self.db, *parts)
        return parts

    def path(self, table: exp.Table) -> tuple[str, ...]:
        return self.complete(tuple(part.name for part in table.parts))
