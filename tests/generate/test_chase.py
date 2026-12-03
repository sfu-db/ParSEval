"""The chase on concrete rows (design/generate.md §5.1): a foreign key that references no
row gets a parent with that key and fresh values elsewhere; one that references a
row, or is NULL, gets none; and a foreign-key cell a proposal leaves free reuses a
fixed parent's key."""

from __future__ import annotations

from collections.abc import Mapping

from rst import SCHEMA, R, query
from seeded import seeded_params

from parseval.generate import generate
from parseval.generate.instance.chase import chase
from parseval.generate.instance.integrity import valid
from parseval.ir.eval import Database, Row
from parseval.solver import Z3Adapter

PARAMS = seeded_params(0)


T, U, V = ("public", "t"), ("public", "u"), ("public", "v")


def _database(rows: Mapping[tuple[str, ...], Mapping[Row, int]]) -> Database:
    return {t.name: dict(rows.get(t.name, {})) for t in SCHEMA.tables}


def _chased(rows: Mapping[tuple[str, ...], Mapping[Row, int]]) -> Database:
    return chase(_database(rows), SCHEMA)


def test_a_dangling_foreign_key_gets_a_parent_with_its_key() -> None:
    found = _chased({T: {(1, 7, None, None): 1}})
    (parent,) = found[R]
    assert parent[0] == 7
    assert valid(found, SCHEMA, PARAMS)


def test_a_two_column_foreign_key_gets_a_parent_with_both_columns() -> None:
    found = _chased({V: {(1, 5, 6): 1}})
    assert set(found[U]) == {(6, 5)}
    assert valid(found, SCHEMA, PARAMS)


def test_a_null_or_satisfied_foreign_key_gets_no_parent() -> None:
    rows = {R: {(7, 0, 0): 1}, T: {(1, 7, None, None): 1, (2, None, None, None): 1}}
    found = _chased(rows)
    assert found == _database(rows)


def test_a_free_foreign_key_cell_adds_no_parent() -> None:
    """Covering `t`'s branches after `r`'s adds no row of `r`: a row of `t` whose
    foreign key no condition reads references a row of `r` already there, or none
    (design/generate.md §6.4, §8.2)."""
    database = _first_database(
        "SELECT a FROM r WHERE b > 1 UNION ALL SELECT k FROM t WHERE v = 'ab'"
    )
    assert database[T]
    assert {row[1] for row in database[T]} - {None} <= {row[0] for row in database[R]}
    assert len(database[R]) == len(_first_database("SELECT a FROM r WHERE b > 1")[R])


def _first_database(sql: str) -> Database:
    """The first database of the query's suite."""
    return generate(query(sql), SCHEMA, Z3Adapter).databases[1]
