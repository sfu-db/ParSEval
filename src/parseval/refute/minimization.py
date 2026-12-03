"""`minimization`: a counterexample made small (design/refute.md §5): rows removed,
then cells simplified, while the database meets the schema and the difference
stays."""

from __future__ import annotations

from collections.abc import Callable

from parseval.generate.instance.fresh import least
from parseval.generate.instance.integrity import valid
from parseval.generate.parameters import Given, parameters
from parseval.ir.eval import Database, Row
from parseval.ir.specs import Schema


def minimized(
    database: Database,
    schema: Schema,
    given: Given,
    still_differs: Callable[[Database], bool],
) -> Database:
    """`database` with rows removed, then cells simplified, while it meets the schema
    and `still_differs` holds: each row in turn, removed with the rows referencing
    it, then each cell moved to the first value of its column's sort (delta
    debugging at its finest granularity, Zeller and Hildebrandt; §5). Removing a
    row and those referencing it keeps a database that meets the schema meeting it:
    a CHECK reads one row."""
    current = database
    for name, row in _rows(database):
        if row not in current[name]:
            continue
        trial = _without(current, schema, name, row)
        if still_differs(trial):
            current = trial
    for name, row in _rows(current):
        table = schema.table(name)
        for j, column in enumerate(table.columns):
            if row not in current[name]:
                break
            simpler = least(column.sort)
            if simpler is None or row[j] == simpler or row[j] is None:
                continue
            changed = (*row[:j], simpler, *row[j + 1 :])
            trial = _replaced(current, name, row, changed)
            if valid(trial, schema, parameters(schema, given=given)) and still_differs(
                trial
            ):
                current, row = trial, changed
    return current


def _rows(database: Database) -> list[tuple[tuple[str, ...], Row]]:
    return [(name, row) for name, rows in database.items() for row in rows]


def _without(
    database: Database, schema: Schema, name: tuple[str, ...], row: Row
) -> Database:
    """`database` without `row` of `name` and, transitively, the rows whose foreign
    keys reference it."""
    found = {n: dict(rows) for n, rows in database.items()}
    pending: list[tuple[tuple[str, ...], Row]] = [(name, row)]
    while pending:
        n, r = pending.pop()
        if r not in found[n]:
            continue
        del found[n][r]
        parent = schema.table(n)
        for child in schema.tables:
            for fk in child.foreign_keys:
                if fk.table != n:
                    continue
                key = fk.referenced(parent, r)
                pending.extend(
                    (child.name, other)
                    for other in found[child.name]
                    if fk.key(child, other) == key
                )
    return found


def _replaced(
    database: Database, name: tuple[str, ...], row: Row, changed: Row
) -> Database:
    found = {n: dict(rows) for n, rows in database.items()}
    count = found[name].pop(row)
    found[name][changed] = found[name].get(changed, 0) + count
    return found
