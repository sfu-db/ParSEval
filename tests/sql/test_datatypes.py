"""`sort_of` (design/uexpr.md §2, §9: `datatypes.py`): the sort of each dialect's
data types."""

import pytest
from sqlglot import exp

from parseval.ir.sorts import (
    BOOL,
    DATE,
    DECIMAL,
    FLOAT,
    INT,
    STRING,
    TIME,
    TIMESTAMP,
    TIMESTAMPTZ,
    DecimalSort,
    ScalarSort,
    StringSort,
)
from parseval.sql.datatypes import sort_of


@pytest.mark.parametrize(
    ("type_sql", "dialect", "sort"),
    [
        ("INT", "postgres", INT),
        ("NUMERIC(10,2)", "postgres", DecimalSort(10, 2)),
        ("DECIMAL(5)", "mysql", DecimalSort(5, 0)),
        ("NUMERIC", "postgres", DECIMAL),
        ("REAL", "postgres", FLOAT),
        ("VARCHAR(20)", "postgres", StringSort(20)),
        ("CHAR(16)", "postgres", StringSort(16)),
        ("CHAR", "postgres", StringSort(1)),
        ("NCHAR", "mysql", StringSort(1)),
        ("VARCHAR", "postgres", STRING),
        ("VARCHAR(MAX)", "tsql", STRING),
        ("TEXT", "postgres", STRING),
        ("ENUM('a', 'b')", "mysql", STRING),
        ("BOOLEAN", "postgres", BOOL),
        ("DATE", "postgres", DATE),
        ("TIME", "postgres", TIME),
        ("TIMESTAMP", "postgres", TIMESTAMP),
        ("DATETIME", "mysql", TIMESTAMP),
        ("TIMESTAMP", "mysql", TIMESTAMPTZ),
        ("TIMESTAMPTZ", "postgres", TIMESTAMPTZ),
    ],
)
def test_a_data_type_has_the_sort_its_dialect_gives_it(
    type_sql: str, dialect: str, sort: ScalarSort
) -> None:
    assert sort_of(exp.DataType.build(type_sql, dialect=dialect)) == sort
