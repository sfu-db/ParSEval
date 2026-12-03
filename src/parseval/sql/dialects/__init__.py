"""SQL dialects (design/dialects.md): what each decides at translation, one class per
dialect; the base, what they share; and the fixed table of them by the sqlglot
dialect each reads (§2)."""

from __future__ import annotations

from sqlglot.dialects.dialect import Dialect as SqlglotDialect
from sqlglot.dialects.dialect import DialectType

from parseval.sql.dialects.dialect import Dialect
from parseval.sql.dialects.mysql import MySQL
from parseval.sql.dialects.postgres import PostgreSQL
from parseval.sql.dialects.sqlite import SQLite

__all__ = ["Dialect", "MySQL", "PostgreSQL", "SQLite", "dialect_of"]

# parseval's dialects by the sqlglot dialect class each reads: a subclass defined
# elsewhere is in none (§2).
_DIALECTS: dict[type[SqlglotDialect], type[Dialect]] = {
    cls.reads: cls for cls in (PostgreSQL, MySQL, SQLite) if cls.reads is not None
}


def dialect_of(dialect: DialectType) -> Dialect:
    """The dialect that reads sqlglot's `dialect`: parseval's class for it, else the
    base, PostgreSQL's meaning, as any sqlglot dialect without its own reads (§2,
    §5)."""
    found = type(SqlglotDialect.get_or_raise(dialect))
    return _DIALECTS.get(found, Dialect)(dialect)
