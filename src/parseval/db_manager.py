"""`db_manager`: a database system by its URL, SQLite, PostgreSQL or MySQL, through the
driver the project has: a database loaded by its dump into an isolated database of
the system, and queries run there (design/api.md §5)."""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from decimal import Decimal
from fractions import Fraction
from itertools import count
from typing import TYPE_CHECKING, Any, LiteralString, Protocol, Self, cast
from urllib.parse import urlparse

import sqlglot
from sqlglot import exp

from parseval.ir.eval import Database
from parseval.ir.specs import ParsevalError, Schema
from parseval.sql.dump import dump

if TYPE_CHECKING:
    import psycopg
    import pymysql

__all__ = ["DDLError", "DatabaseManager", "ExistingDatabase", "Fetched", "Rejected"]

Fetched = list[tuple[object, ...]]  # the rows a query fetched


class Rejected(Exception):
    """The system rejects `statement`, with the driver's `error`: its one meaning."""

    def __init__(self, statement: str, error: str) -> None:
        super().__init__(f"{error} (in: {statement[:200]})")
        self.statement = statement
        self.error = error


class DDLError(ParsevalError):
    """The system rejects the schema's DDL, with its error (design/api.md §2)."""


# The errors SQLite reports on a statement; its others are a misuse of the driver.
_SQLITE_REPORTS = (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DataError)
# MySQL's client error codes (`CR_*`): the driver's failures, not the server's report.
_MYSQL_CLIENT = range(2000, 3000)


def _rejection(statement: str, ddl: str, error: str) -> Exception:
    """What the system's `error` on `statement` raises: `DDLError` where the
    statement is the schema's `ddl`, else `Rejected`."""
    return DDLError(error) if statement == ddl else Rejected(statement, error)


class DatabaseManager:
    """The database system at `url`, holding the tables of `ddl`, the DDL `schema` was
    read from, for each run: one connection, opened on entering and closed on exit,
    reused by every `run`; each run an isolated database of its own, loaded by a
    dump in the schema's dialect (design/api.md §5)."""

    def __init__(self, url: str, ddl: str, schema: Schema) -> None:
        self.schema = schema
        self._system = _system(url, ddl, schema.dialect)

    def __enter__(self) -> Self:
        self._system.open()
        return self

    def __exit__(self, *_: object) -> None:
        self._system.close()

    def run(self, database: Database, queries: Sequence[str]) -> tuple[Fetched, ...]:
        """Each of `queries`' rows on `database`, loaded by its dump into an isolated
        database of the system and gone after; `Rejected` where the system reports
        an error on a statement, `DDLError` where on the schema's DDL; any other
        failure of the driver propagates (design/api.md §5)."""
        script = dump(database, self.schema)
        inserts = [s.rstrip(";") for s in script.split(";\n") if s.strip()]
        return self._system.run(inserts, queries)


class ExistingDatabase:
    """The database at `url` as it is, which `coverage` probes (design/api.md §5,
    design/coverage.md §2): one connection, opened on entering and closed on exit;
    each statement run in a read-only transaction, nothing created, loaded or
    dropped. A SQLite file is `sqlite:///path`, the path as SQLite opens it."""

    def __init__(self, url: str) -> None:
        self._system = _existing(url)

    def __enter__(self) -> Self:
        self._system.open()
        return self

    def __exit__(self, *_: object) -> None:
        self._system.close()

    def run(self, queries: Sequence[str]) -> tuple[Fetched, ...]:
        """Each of `queries`' rows on the database; `Rejected` where the system
        reports an error on one; any other failure of the driver propagates."""
        return tuple(self._system.run(query) for query in queries)


# ---- the systems ---------------------------------------------------------------------


class _System(Protocol):
    def open(self) -> None: ...
    def close(self) -> None: ...
    def run(
        self, inserts: Sequence[str], queries: Sequence[str]
    ) -> tuple[Fetched, ...]: ...


def _system(url: str, ddl: str, dialect: str) -> _System:
    """The system `url`'s scheme names."""
    scheme = urlparse(url).scheme
    match scheme:
        case "sqlite":
            return _SQLite(ddl)
        case "postgresql" | "postgres":
            return _PostgreSQL(url, ddl)
        case "mysql":
            return _MySQL(url, ddl, dialect)
    raise ValueError(f"no database system for the URL scheme {scheme!r}")


def _value(v: object) -> object:
    """A value as the evaluator holds it: a decimal as a fraction."""
    return Fraction(v) if isinstance(v, Decimal) else v


def _fetched(rows: Any) -> Fetched:
    return [tuple(_value(v) for v in row) for row in rows]


class _Existing(Protocol):
    def open(self) -> None: ...
    def close(self) -> None: ...
    def run(self, query: str) -> Fetched: ...


def _existing(url: str) -> _Existing:
    """The database `url` names, as it is."""
    scheme = urlparse(url).scheme
    match scheme:
        case "sqlite":
            return _SQLiteFile(url)
        case "postgresql" | "postgres":
            return _PostgreSQLAsIs(url)
        case "mysql":
            return _MySQLAsIs(url)
    raise ValueError(f"no database system for the URL scheme {scheme!r}")


class _SQLite:
    """SQLite: each run a new database in memory, which needs no connection kept."""

    def __init__(self, ddl: str) -> None:
        self.ddl = ddl

    def open(self) -> None:
        pass

    def close(self) -> None:
        pass

    def run(
        self, inserts: Sequence[str], queries: Sequence[str]
    ) -> tuple[Fetched, ...]:
        connection = sqlite3.connect(":memory:")
        statement = self.ddl
        try:
            connection.executescript(self.ddl)
            for statement in inserts:
                connection.execute(statement)
            found = []
            for statement in queries:
                found.append(_fetched(connection.execute(statement).fetchall()))
            return tuple(found)
        except _SQLITE_REPORTS as error:
            raise _rejection(statement, self.ddl, str(error)) from error
        finally:
            connection.close()


class _SQLiteFile:
    """A SQLite file as it is, opened read only."""

    def __init__(self, url: str) -> None:
        prefix = "sqlite:///"
        if not url.startswith(prefix) or url == prefix:
            raise ValueError(f"a SQLite database is a file, sqlite:///path: {url!r}")
        self.path = url[len(prefix) :]
        self._connection: sqlite3.Connection | None = None

    def open(self) -> None:
        self._connection = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()

    def run(self, query: str) -> Fetched:
        connection = self._connection
        assert connection is not None, "an ExistingDatabase is used inside `with`"
        try:
            return _fetched(connection.execute(query).fetchall())
        except _SQLITE_REPORTS as error:
            raise Rejected(query, str(error)) from error


# A schema-qualified name in PostgreSQL's default schema, moved to a run's own.
_PUBLIC = re.compile(r'"?public"?\.', re.IGNORECASE)
_RUNS = count()


class _PostgreSQL:
    """PostgreSQL: each run in a schema of its own, inside a transaction rolled back
    after."""

    def __init__(self, url: str, ddl: str) -> None:
        self.url = url
        self.ddl = ddl
        self._connection: psycopg.Connection[Any] | None = None

    def open(self) -> None:
        self._connection = _postgres(self.url)

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()

    def run(
        self, inserts: Sequence[str], queries: Sequence[str]
    ) -> tuple[Fetched, ...]:
        import psycopg
        from psycopg import sql

        connection = self._connection
        assert connection is not None, "a DatabaseManager is used inside `with`"
        name = f"parseval_{os.getpid()}_{next(_RUNS)}"
        schema = sql.Identifier(name)

        def inside(text: str) -> sql.SQL:
            """A statement the caller gives, the schema's DDL, the dump or a query,
            moved into the run's schema: SQL text run as written, which psycopg types
            as a literal to keep values out of statements."""
            return sql.SQL(cast(LiteralString, _PUBLIC.sub(f'"{name}".', text)))

        statement = self.ddl
        try:
            with connection.transaction(force_rollback=True):
                connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
                connection.execute(
                    sql.SQL("SET LOCAL search_path TO {}").format(schema)
                )
                connection.execute(inside(self.ddl))
                for statement in inserts:
                    connection.execute(inside(statement))
                found = []
                for statement in queries:
                    rows = connection.execute(inside(statement)).fetchall()
                    found.append(_fetched(rows))
                return tuple(found)
        except psycopg.Error as error:
            # Only the server sends a SQLSTATE; without one, the driver failed.
            if error.sqlstate is None:
                raise
            raise _rejection(statement, self.ddl, str(error)) from error


def _postgres(url: str) -> psycopg.Connection[Any]:
    """A connection to the PostgreSQL database at `url`, each statement its own
    transaction unless one is opened."""
    import psycopg

    return psycopg.connect(url, autocommit=True)


class _PostgreSQLAsIs:
    """A PostgreSQL database as it is, each query in a read-only transaction rolled
    back after."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._connection: psycopg.Connection[Any] | None = None

    def open(self) -> None:
        self._connection = _postgres(self.url)

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()

    def run(self, query: str) -> Fetched:
        import psycopg
        from psycopg import sql

        connection = self._connection
        assert connection is not None, "an ExistingDatabase is used inside `with`"
        try:
            with connection.transaction(force_rollback=True):
                connection.execute(sql.SQL("SET TRANSACTION READ ONLY"))
                text = sql.SQL(cast(LiteralString, query))
                return _fetched(connection.execute(text).fetchall())
        except psycopg.Error as error:
            if error.sqlstate is None:
                raise
            raise Rejected(query, str(error)) from error


_LOCK = "parseval_checks"
_BINARY = "utf8mb4_0900_bin"


class _MySQL:
    """MySQL: each run's tables made under one lock and dropped after, since its DDL is
    not transactional and a temporary table cannot be read twice in one query; in
    the binary collation the dialect compares strings by (design/dialects.md §6.1)."""

    def __init__(self, url: str, ddl: str, dialect: str) -> None:
        self.url = url
        creates = [
            s for s in sqlglot.parse(ddl, read=dialect) if isinstance(s, exp.Create)
        ]
        self.names = [c.this.this.name for c in creates]
        self.creates = [_binary(c, dialect) for c in creates]
        self._connection: pymysql.Connection[Any] | None = None

    def open(self) -> None:
        self._connection = _mysql(self.url)

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()

    def run(
        self, inserts: Sequence[str], queries: Sequence[str]
    ) -> tuple[Fetched, ...]:
        import pymysql

        ddl = statement = "\n".join(self.creates)
        try:
            with self._tables() as cursor:
                for statement in inserts:
                    cursor.execute(statement)
                found = []
                for statement in queries:
                    cursor.execute(statement)
                    found.append(_fetched(cursor.fetchall()))
                return tuple(found)
        except pymysql.Error as error:
            code = error.args[0] if error.args else None
            if not isinstance(code, int) or code <= 0 or code in _MYSQL_CLIENT:
                raise
            raise _rejection(statement, ddl, str(error)) from error

    @contextmanager
    def _tables(self) -> Generator[Any]:
        """A cursor with the schema's tables made, under the lock, dropped after."""
        connection = self._connection
        assert connection is not None, "a DatabaseManager is used inside `with`"
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT GET_LOCK('{_LOCK}', -1)")
            try:
                self._drop(cursor)
                # A schema may reference a table it creates later.
                cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
                for create in self.creates:
                    cursor.execute(create)
                cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
                yield cursor
            finally:
                self._drop(cursor)
                cursor.execute(f"SELECT RELEASE_LOCK('{_LOCK}')")

    def _drop(self, cursor: Any) -> None:
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
        for name in self.names:
            cursor.execute(f"DROP TABLE IF EXISTS `{name}`")
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")


def _mysql(url: str) -> pymysql.Connection[Any]:
    """A connection to the MySQL database at `url`, in the binary collation the
    dialect compares strings by (design/dialects.md §6.1)."""
    import pymysql

    parts = urlparse(url)
    connection = pymysql.connect(
        host=parts.hostname,
        port=parts.port or 3306,
        user=parts.username,
        password=parts.password or "",
        database=parts.path.lstrip("/"),
        autocommit=True,
    )
    with connection.cursor() as cursor:
        cursor.execute(f"SET NAMES utf8mb4 COLLATE {_BINARY}")
    return connection


class _MySQLAsIs:
    """A MySQL database as it is, each query in a read-only transaction rolled back
    after."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._connection: pymysql.Connection[Any] | None = None

    def open(self) -> None:
        self._connection = _mysql(self.url)

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()

    def run(self, query: str) -> Fetched:
        import pymysql

        connection = self._connection
        assert connection is not None, "an ExistingDatabase is used inside `with`"
        with connection.cursor() as cursor:
            try:
                cursor.execute("START TRANSACTION READ ONLY")
                cursor.execute(query)
                return _fetched(cursor.fetchall())
            except pymysql.Error as error:
                code = error.args[0] if error.args else None
                if not isinstance(code, int) or code <= 0 or code in _MYSQL_CLIENT:
                    raise
                raise Rejected(query, str(error)) from error
            finally:
                cursor.execute("ROLLBACK")


def _binary(create: exp.Create, dialect: str) -> str:
    """`create` with the binary collation."""
    create = create.copy()
    create.set(
        "properties",
        exp.Properties(expressions=[exp.CollateProperty(this=exp.var(_BINARY))]),
    )
    return create.sql(dialect)
