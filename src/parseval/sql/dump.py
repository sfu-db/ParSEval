"""`dump`: a database as a script of `INSERT` statements in its schema's dialect
(design/generate.md §9), written by sqlglot: tables in foreign-key order, and the rows of a
self-referencing table parents first, so a system that checks foreign keys accepts
each row as it arrives."""

from __future__ import annotations

from collections.abc import Mapping

from sqlglot import exp

from parseval.ir.eval import Database, Row
from parseval.ir.specs import Schema, Table, referenced_first
from parseval.sql.printer import sql_literal


def dump(database: Database, schema: Schema) -> str:
    """The rows of `database` as `INSERT` statements in the dialect `schema` was read
    in, one per row."""
    dialect = schema.dialect or None
    lines: list[str] = []
    for table in referenced_first(schema):
        for row in _parents_first(table, database[table.name]):
            for _ in range(database[table.name][row]):
                lines.append(_insert(table, row).sql(dialect) + ";")
    return "\n".join(lines)


def _insert(table: Table, row: Row) -> exp.Expr:
    """One row's `INSERT`, every name quoted: a table may be called `order`."""
    values = exp.values([tuple(sql_literal(v) for v in row)])
    *qualifiers, name = table.name
    catalog, db = ([None, None] + qualifiers)[-2:]
    target = exp.table_(name, db=db, catalog=catalog, quoted=True)
    columns = [exp.to_identifier(c.name, quoted=True) for c in table.columns]
    return exp.insert(values, target, columns=columns)


def _parents_first(table: Table, rows: Mapping[Row, int]) -> list[Row]:
    """The rows of `table`, each after the rows its self-references point to."""
    own = [fk for fk in table.foreign_keys if fk.table == table.name]
    if not own:
        return list(rows)
    done: list[Row] = []
    pending = list(rows)
    while pending:
        placed = {fk.referenced(table, r) for r in done for fk in own}
        ready = [
            r
            for r in pending
            if all(
                None in (key := fk.key(table, r))
                or key in placed
                or key == fk.referenced(table, r)
                for fk in own
            )
        ] or pending[:1]
        for r in ready:
            pending.remove(r)
            done.append(r)
    return done
