"""`instance`: the database `generate` builds in memory (design/generate.md §6.5): the rows
of the branches covered so far, which are the evaluator's `Database`."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import partial

from parseval.generate.instance.fresh import FreshValues, held
from parseval.generate.instance.integrity import keyed
from parseval.ir.eval import Database, Row, Value
from parseval.ir.sorts import ScalarSort
from parseval.ir.specs import Schema, Table

Rows = dict[tuple[tuple[str, ...], Row], int]  # rows of tables, with multiplicities


class Instance:
    """The fixed rows of one run, by table. Rows are only added (§6.5)."""

    def __init__(self, schema: Schema) -> None:
        self.schema = schema
        self.database: Database = {t.name: {} for t in schema.tables}
        self._fixed = self._values()

    def extended(self, rows: Mapping[tuple[tuple[str, ...], Row], int]) -> Database:
        """The database of the fixed rows and `rows` (`extended`); the instance
        itself is unchanged."""
        return extended(self.database, rows)

    def commit(self, database: Database) -> None:
        """Make the rows of `database`, an extension of the instance, fixed."""
        self.database = database
        self._fixed = self._values()

    def held(self, sort: ScalarSort) -> set[Value]:
        """The values the fixed cells of `sort`'s family hold (§8.1)."""
        return self._fixed.held(sort)

    def _values(self) -> FreshValues:
        """The fixed cells' values of each family, read when it is first asked."""
        return FreshValues(partial(held, self.database, self.schema))


def extended(
    database: Database, rows: Mapping[tuple[tuple[str, ...], Row], int]
) -> Database:
    """`database` and `rows`, each new row's multiplicity added to that of an equal
    row of `database` (§6.5)."""
    found = {name: dict(table) for name, table in database.items()}
    for (name, row), n in rows.items():
        found[name][row] = found[name].get(row, 0) + n
    return found


def made_rows(entries: Iterable[tuple[Table, Row]]) -> Rows:
    """The rows `entries` give, each an input row's values or a copy's, with their
    multiplicities. Equal rows are one row: of multiplicity one when it has a key,
    their number otherwise (§6.5). A row whose key meets an earlier one's is that
    row: the schema's requirements made them equal on the columns read, and the rest
    are its (§8.2)."""
    found: Rows = {}
    keys: dict[tuple[tuple[str, ...], tuple[int, ...], Row], Row] = {}
    for table, row in entries:
        at = [
            (table.name, key, tuple(row[i] for i in key))
            for key in table.key_columns
            if all(row[i] is not None for i in key)
        ]
        row = next((keys[k] for k in at if k in keys), row)
        for k in at:
            keys.setdefault(k, row)
        key = (table.name, row)
        found[key] = 1 if keyed(table, row) else found.get(key, 0) + 1
    return found
