"""SQL data types to IR sorts (design/uexpr.md §2).

sqlglot already maps each dialect's type names to its canonical `DType`s (MySQL
`TIMESTAMP` is `TIMESTAMPTZ`, PostgreSQL `NUMERIC` is `DECIMAL`), so only those
need a sort.
"""

from __future__ import annotations

from sqlglot import exp

from parseval.ir.sorts import (
    BOOL,
    DATE,
    FLOAT,
    INT,
    STRING,
    TIME,
    TIMESTAMP,
    TIMESTAMPTZ,
    BoolSort,
    DateSort,
    DecimalSort,
    FloatSort,
    IntSort,
    ScalarSort,
    StringSort,
    TimeSort,
    TimestampSort,
    TimestampTZSort,
)
from parseval.sql.errors import Feature, UnsupportedError

T = exp.DataType.Type

# Types whose values are non-negative, and enumerations, both read as constraints
# (`ddl.py`).
UNSIGNED = frozenset({*exp.DataType.UNSIGNED_INTEGER_TYPES, T.UDECIMAL, T.UDOUBLE})
ENUMS = frozenset({T.ENUM, T.ENUM8, T.ENUM16})

# String types with a length; without one, CHAR and NCHAR have length 1 (PostgreSQL,
# MySQL), the others are unbounded.
_STRINGS = {T.CHAR: 1, T.NCHAR: 1, T.VARCHAR: None, T.NVARCHAR: None, T.BPCHAR: None}

_SORTS: dict[exp.DType, ScalarSort] = {
    **dict.fromkeys(
        (
            *exp.DataType.SIGNED_INTEGER_TYPES,
            *exp.DataType.UNSIGNED_INTEGER_TYPES,
            T.SERIAL, T.SMALLSERIAL, T.BIGSERIAL,
        ),
        INT,
    ),
    **dict.fromkeys((*exp.DataType.FLOAT_TYPES, T.UDOUBLE), FLOAT),
    # The text types without a length, and enumerations.
    **dict.fromkeys(
        (*(exp.DataType.TEXT_TYPES - _STRINGS.keys()), *ENUMS), STRING
    ),
    T.BOOLEAN: BOOL,
    **dict.fromkeys((T.DATE, T.DATE32), DATE),
    T.TIME: TIME,
    **dict.fromkeys(
        (
            T.TIMESTAMP, T.TIMESTAMPNTZ, T.TIMESTAMP_S, T.TIMESTAMP_MS, T.TIMESTAMP_NS,
            T.DATETIME, T.DATETIME2, T.DATETIME64, T.SMALLDATETIME,
        ),
        TIMESTAMP,
    ),
    **dict.fromkeys((T.TIMESTAMPTZ, T.TIMESTAMPLTZ), TIMESTAMPTZ),
}  # fmt: skip

_DECIMALS = frozenset(
    {
        T.DECIMAL,
        T.BIGDECIMAL,
        T.UDECIMAL,
        T.DECIMAL32,
        T.DECIMAL64,
        T.DECIMAL128,
        T.DECIMAL256,
    }
)


def sort_of(data_type: exp.DataType) -> ScalarSort:
    """The sort of a SQL data type. An unparameterized DECIMAL is unconstrained, as
    PostgreSQL's NUMERIC; `VARCHAR(n)` and `CHAR(n)` are `String(n)`."""
    kind = data_type.this
    if kind in _STRINGS:
        return StringSort(_length(data_type, _STRINGS[kind]))
    if kind in _DECIMALS:
        params = [int(param.name) for param in data_type.expressions]
        if not params:
            return DecimalSort()
        return DecimalSort(params[0], params[1] if len(params) > 1 else 0)
    sort = _SORTS.get(kind)
    if sort is None:
        raise UnsupportedError(Feature.DATA_TYPE, f"data type {data_type.sql()}")
    return sort


def _length(data_type: exp.DataType, default: int | None) -> int | None:
    """The declared length of a string type; `MAX` (SQL Server) is unbounded."""
    if not data_type.expressions:
        return default
    name = data_type.expressions[0].name
    if name.upper() == "MAX":
        return None
    if not name.isdigit():
        raise UnsupportedError(Feature.DATA_TYPE, f"data type {data_type.sql()}")
    return int(name)


_TYPE_NAMES: dict[type[ScalarSort], str] = {
    BoolSort: "BOOLEAN",
    IntSort: "BIGINT",
    FloatSort: "DOUBLE",
    StringSort: "TEXT",
    DateSort: "DATE",
    TimeSort: "TIME",
    TimestampSort: "TIMESTAMP",
    TimestampTZSort: "TIMESTAMPTZ",
}


def sql_type(sort: ScalarSort) -> str:
    """A SQL type name for `sort`, for sqlglot's schema."""
    if isinstance(sort, StringSort) and sort.length is not None:
        return f"VARCHAR({sort.length})"
    if isinstance(sort, DecimalSort):
        return (
            "DECIMAL"
            if sort.precision is None
            else f"DECIMAL({sort.precision}, {sort.scale})"
        )
    return _TYPE_NAMES[type(sort)]
