"""Statement preparation shared by queries and DDL (design/uexpr.md §9, steps 3–4):
canonicalization, so that spellings that mean the same thing become one form and
the translator handles each construct once, then sqlglot's type annotation."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, TypeVar

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect, DialectType, map_date_part
from sqlglot.dialects.tsql import TSQL
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.schema import MappingSchema

from parseval.ir.specs import Table
from parseval.sql.datatypes import sql_type
from parseval.sql.errors import Feature, UnsupportedError

if TYPE_CHECKING:
    from sqlglot.typing import ExprMetadataType

E = TypeVar("E", bound=exp.Expr)

# The comparison operators, in the order `expressions` maps them to the IR's.
COMPARISONS = (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE)


def prepare(
    expression: E,
    dialect: DialectType,
    schema: MappingSchema,
    metadata: ExprMetadataType | None,
) -> E:
    """`expression`, with names already normalized, canonicalized and typed over
    the columns of `schema`: every node gets sqlglot's type for `dialect`, or the type
    `metadata` gives it where the dialect types otherwise (design/dialects.md §6.5),
    from which uninterpreted built-ins take their sorts."""
    canonical = canonicalize(expression, dialect)
    return annotate_types(
        canonical, schema=schema, expression_metadata=metadata, dialect=dialect
    )


def mapping(tables: Iterable[Table], dialect: DialectType) -> MappingSchema:
    """`tables` as sqlglot's nested mapping, each column of the type it is declared
    with; names are already normalized."""
    # Nested to the depth of each path, so the values are dynamic.
    root: dict[str, Any] = {}
    for table in tables:
        level = root
        for part in table.name[:-1]:
            level = level.setdefault(part, {})
        level[table.name[-1]] = {
            column.name: sql_type(column.sort) for column in table.columns
        }
    return MappingSchema(root, dialect=dialect, normalize=False)


def canonicalize(expression: E, dialect: DialectType) -> E:
    """`expression` with its non-canonical spellings rewritten in place."""
    result = expression.transform(lambda n: _canonical(n, dialect), copy=False)
    assert isinstance(result, type(expression))
    return result


# Interval text: a signed amount and a unit, repeated (`'1 year 2 months'`).
INTERVAL_PART = re.compile(r"\s*([+-]?\d+)\s*([A-Za-z]+)\s*")


def unit_name(name: str, dialect: DialectType) -> str:
    """The canonical name of a date or time unit, `YR` and `YEARS` as `YEAR`, by the
    dialect's table of date parts. PostgreSQL accepts every unit in the plural; a
    plural the table lacks, such as `WEEKS`, is read as its singular."""
    found = map_date_part(exp.var(name), dialect).name.upper()
    if found == name.upper() and found.endswith("S"):
        found = map_date_part(exp.var(found[:-1]), dialect).name.upper()
    return found


def _canonical(node: exp.Expr, dialect: DialectType) -> exp.Expr:
    if isinstance(node, exp.Var) and (
        node.arg_key == "unit" or isinstance(node.parent, exp.Extract)
    ):
        return exp.var(unit_name(node.name, dialect))
    if isinstance(node, exp.Interval):
        return _interval(node, dialect)
    if isinstance(node, exp.DateDiff) and isinstance(
        Dialect.get_or_raise(dialect), TSQL
    ):
        # SQL Server's DATEDIFF counts the unit boundaries crossed, as MySQL's and
        # Snowflake's do, which sqlglot marks; it does not mark SQL Server's.
        node.set("date_part_boundary", True)
    if (
        type(node) is exp.Cast
        and node.to.this == exp.DataType.Type.INTERVAL
        and not node.to.expressions
        and isinstance(node.this, exp.Literal)
        and node.this.is_string
    ):
        # '7 months'::interval is the interval literal INTERVAL '7 months', built
        # by sqlglot's parser exactly as that spelling is.
        return _interval(exp.to_interval(node.this.sql()), dialect)
    if isinstance(node, COMPARISONS) and isinstance(node.expression, exp.Any):
        elements = _array(node.expression.this.unnest())
        if elements is not None:
            # x op ANY (array): some comparison with an element holds.
            tests = [type(node)(this=node.this.copy(), expression=e) for e in elements]
            return exp.or_(*tests) if tests else exp.false()
    return node


def _interval(node: exp.Interval, dialect: DialectType) -> exp.Interval:
    """`node` with its units by their canonical names: its unit, or those its text
    gives (`'1 year 2 months'`)."""
    unit = node.args.get("unit")
    if isinstance(unit, exp.Var):
        node.set("unit", exp.var(unit_name(unit.name, dialect)))
    elif isinstance(node.this, exp.Literal) and node.this.is_string:
        text = INTERVAL_PART.sub(
            lambda m: f"{m.group(1)} {unit_name(m.group(2), dialect)} ", node.this.name
        )
        node.set("this", exp.Literal.string(text.strip()))
    return node


def _array(node: exp.Expr) -> list[exp.Expr] | None:
    """The elements of an array value: `ARRAY[…]`, or a PostgreSQL array literal
    `'{…}'`; None for anything else, such as a subquery."""
    if isinstance(node, exp.Array):
        return list(node.expressions)
    if isinstance(node, exp.Literal) and node.is_string:
        return _array_literal(node.name)
    return None


def _array_literal(text: str) -> list[exp.Expr]:
    """The elements of a one-dimensional PostgreSQL array literal `'{a, "b c", NULL}'`:
    string literals, which take the sort of the compared value, and NULLs."""
    body = text.strip()
    if not (body.startswith("{") and body.endswith("}")):
        raise UnsupportedError(Feature.EXPRESSION, f"array literal {text!r}")
    body = body[1:-1]
    if not body.strip():
        return []
    elements: list[exp.Expr] = []
    chars: list[str] = []
    quoted = in_quotes = escaped = False
    for char in body + ",":
        if escaped:
            chars.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            in_quotes = not in_quotes
            quoted = True
        elif in_quotes:
            chars.append(char)
        elif char in "{}":
            raise UnsupportedError(
                Feature.EXPRESSION, f"multidimensional array literal {text!r}"
            )
        elif char == ",":
            value = "".join(chars) if quoted else "".join(chars).strip()
            null = not quoted and value.upper() == "NULL"
            elements.append(exp.Null() if null else exp.Literal.string(value))
            chars, quoted = [], False
        elif quoted or (char.isspace() and not chars):
            continue
        else:
            chars.append(char)
    return elements
