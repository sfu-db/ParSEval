"""The schema on rows (design/generate.md §8.2): `valid` rejects a database that breaks
NOT NULL, a key or a foreign key, or holds a row with a key twice, and accepts a
foreign key with a NULL (MATCH SIMPLE) and a row without a key twice (§6.5)."""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from rst import SCHEMA, R
from seeded import seeded_params

from parseval.generate.instance.integrity import valid
from parseval.ir.eval import Database, Row

T, W = ("public", "t"), ("public", "w")


def _database(rows: Mapping[tuple[str, ...], Mapping[Row, int]]) -> Database:
    return {t.name: dict(rows.get(t.name, {})) for t in SCHEMA.tables}


DATABASES = [
    ("valid", {R: {(1, 2, 3): 1}, T: {(1, 1, "ab", None): 1}}, True),
    ("a NULL foreign key", {T: {(1, None, None, None): 1}}, True),
    ("a NULL primary key", {R: {(None, 2, 3): 1}}, False),
    ("two rows with one key", {R: {(1, 2, 3): 1, (1, 4, 5): 1}}, False),
    ("a row with a key twice", {R: {(1, 2, 3): 2}}, False),
    ("a row without a key twice", {("public", "s"): {(1, 2): 2}}, True),
    ("a dangling foreign key", {T: {(1, 7, None, None): 1}}, False),
    ("a NULL in a NOT NULL foreign key", {W: {(1, None): 1}}, False),
]


@pytest.mark.parametrize(
    ("rows", "expected"),
    [(rows, expected) for _, rows, expected in DATABASES],
    ids=[name for name, _, _ in DATABASES],
)
def test_valid_checks_not_null_keys_and_foreign_keys(
    rows: Mapping[tuple[str, ...], Mapping[Row, int]], expected: bool
) -> None:
    assert valid(_database(rows), SCHEMA, seeded_params(0)) is expected
