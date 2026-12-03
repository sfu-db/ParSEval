"""`integrity`: the schema on a database (design/generate.md §8.2): NOT NULL, keys,
foreign keys and CHECK constraints, and the tables in an order that puts the tables
each references before it."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from parseval.ir.binding import instantiate
from parseval.ir.eval import Database, Params, Row, evaluate_value
from parseval.ir.specs import Schema, Table
from parseval.ir.terms import (
    Tuple,
)
from parseval.ir.values import literal


def valid(database: Database, schema: Schema, params: Params) -> bool:
    """Whether `database` meets every constraint of `schema`."""
    every = [(t.name, row) for t in schema.tables for row in database[t.name]]
    return valid_rows(database, every, schema, params)


def valid_rows(
    database: Database,
    rows: Iterable[tuple[tuple[str, ...], Row]],
    schema: Schema,
    params: Params,
) -> bool:
    """Whether each of `rows`, rows of `database`, meets its constraints beside the
    other rows of its table: the check of a database that met the schema before
    `rows` were added (design/generate.md §6.5)."""
    constraints = Constraints(database, schema, params)
    return all(
        _once(schema.table(name), row, database)
        and constraints.fits(schema.table(name), row)
        for name, row in rows
    )


class Constraints:
    """A database's rows with their key values and the values their foreign keys may
    reference, indexed by table as they are first asked about, so that a row is
    checked in time independent of the rows (design/generate.md §8.2). Rows are only
    added. One check's state."""

    def __init__(self, database: Database, schema: Schema, params: Params) -> None:
        self.database = {name: dict(rows) for name, rows in database.items()}
        self._schema = schema
        self._params = params
        self._keys: dict[tuple[tuple[str, ...], tuple[int, ...]], Counter[Row]] = {}
        self._referenced: dict[tuple[tuple[str, ...], tuple[str, ...]], set[Row]] = {}

    def fits(self, table: Table, row: Row) -> bool:
        """Whether `row` of `table` meets its constraints beside the other rows of
        its table: NOT NULL, keys (a key with a NULL conflicts with nothing),
        foreign keys (MATCH SIMPLE: one NULL satisfies it), and CHECK constraints not
        FALSE."""
        if any(v is None and not c.nullable for v, c in zip(row, table.columns)):
            return False
        for key in table.key_columns:
            values = tuple(row[i] for i in key)
            if None not in values and self._held_elsewhere(table, key, values, row):
                return False
        for fk in table.foreign_keys:
            values = fk.key(table, row)
            if None in values:
                continue
            parent = self._schema.table(fk.table)
            if values in self._references(parent, fk.references):
                continue
            if fk.table == table.name and fk.referenced(parent, row) == values:
                continue
            return False
        found = Tuple(tuple(literal(v, c.sort) for v, c in zip(row, table.columns)))
        return all(
            evaluate_value(instantiate(check, found), self.database, self._params)
            is not False
            for check in table.checks
        )

    def add(self, table: Table, row: Row, n: int) -> None:
        """Hold `row` of `table`, `n` times."""
        if row not in self.database[table.name]:
            for (name, key), held in self._keys.items():
                if name == table.name:
                    held[tuple(row[i] for i in key)] += 1
        self.database[table.name][row] = n
        for (name, columns), referenced in self._referenced.items():
            if name == table.name:
                referenced.add(tuple(row[table.index(c)] for c in columns))

    def _held_elsewhere(
        self, table: Table, key: tuple[int, ...], values: Row, row: Row
    ) -> bool:
        """Whether a row of `table` other than `row` holds `values` at `key`."""
        held = self._keys.get((table.name, key))
        if held is None:
            held = self._keys[(table.name, key)] = Counter(
                tuple(other[i] for i in key) for other in self.database[table.name]
            )
        own = 1 if row in self.database[table.name] else 0
        return held[values] > own

    def _references(self, parent: Table, columns: tuple[str, ...]) -> set[Row]:
        """The values the rows of `parent` hold at `columns`."""
        found = self._referenced.get((parent.name, columns))
        if found is None:
            at = [parent.index(c) for c in columns]
            found = self._referenced[(parent.name, columns)] = {
                tuple(r[i] for i in at) for r in self.database[parent.name]
            }
        return found


def keyed(table: Table, row: Row) -> bool:
    """Whether `row` has a key of `table` with no NULL, so that it occurs at most
    once (design/generate.md §6.5)."""
    return any(all(row[i] is not None for i in key) for key in table.key_columns)


def _once(table: Table, row: Row, database: Database) -> bool:
    """Whether `row` occurs at most once in `database` when it has a key."""
    return database[table.name][row] == 1 or not keyed(table, row)
