"""`chase`: the restricted chase on concrete rows (design/generate.md §8.2): after a
branch is solved, each non-NULL foreign key that references no row gets a parent
row, holding the key it references and fresh values elsewhere."""

from __future__ import annotations

from collections.abc import Callable

from parseval.generate.instance.fresh import FreshValues, held
from parseval.ir.eval import Database, Row, Value
from parseval.ir.sorts import ScalarSort
from parseval.ir.specs import ForeignKey, Schema, Table


def chase(database: Database, schema: Schema) -> Database:
    """`database` with a parent row for every non-NULL foreign key that references no
    row, its other cells values fresh in `database` (§8.1). A parent's own foreign
    keys are NULL where they may be; else they reference an existing row, or a fresh
    key that the chase gives a parent in turn."""
    found = {name: dict(rows) for name, rows in database.items()}
    # A family's values are read from the rows when it is first asked, the parents
    # added before then among them.
    fresh = FreshValues(lambda sort: held(found, schema, sort))
    pending: list[tuple[Table, Row]] = [
        (table, row) for table in schema.tables for row in found[table.name]
    ]
    while pending:
        table, row = pending.pop()
        for fk in table.foreign_keys:
            key = fk.key(table, row)
            parent = schema.table(fk.table)
            if None in key or _referenced(key, fk, parent, found):
                continue
            at = [parent.index(c) for c in fk.references]
            new = completed(parent, dict(zip(at, key)), found, schema, fresh.take)
            found[parent.name].setdefault(new, 1)
            pending.append((parent, new))
    return found


def _referenced(
    key: tuple[Value, ...], fk: ForeignKey, parent: Table, database: Database
) -> bool:
    return any(fk.referenced(parent, r) == key for r in database[parent.name])


def completed(
    table: Table,
    given: dict[int, Value],
    database: Database,
    schema: Schema,
    take: Callable[[ScalarSort], Value],
) -> Row:
    """A row of `table` with the cells `given`: each foreign key of its own NULL when
    its columns may be, else the key of an existing row of the table it references,
    else fresh; every other cell fresh. A parent's rows, and a context's
    (design/generate.md §6.3)."""
    cells: dict[int, Value] = dict(given)
    for fk in table.foreign_keys:
        columns = [table.index(c) for c in fk.columns]
        if any(j in cells for j in columns):
            continue
        if all(table.columns[j].nullable for j in columns):
            cells.update({j: None for j in columns})
            continue
        target = schema.table(fk.table)
        existing = next(iter(database[target.name]), None)
        if existing is not None:
            cells.update(zip(columns, fk.referenced(target, existing)))
    for j, column in enumerate(table.columns):
        if j not in cells:
            cells[j] = take(column.sort)
    return tuple(cells[j] for j in range(len(table.columns)))
