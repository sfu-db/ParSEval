"""`postgres`: PostgreSQL's reading of SQL (design/dialects.md §5), the meanings it
gives where the dialects differ: `SUBSTRING` by the SQL standard's positions; and its
own SQL for the classes whose meaning sqlglot's trees do not state in it
(design/coverage.md §3.3). `PostgreSQL` applies them where the translator or the printer
asks its dialect; each rule is one function."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import ClassVar

from sqlglot import exp
from sqlglot.dialects import postgres as sqlglot_postgres

from parseval.ir.sorts import INT, DateSort
from parseval.ir.terms import (
    LT3,
    Add,
    Case,
    Const,
    DateDiff,
    DatePart,
    Extract,
    Substr,
    Term,
    TimeUnit,
)
from parseval.sql.catalog import Entry, Key, Rewrite
from parseval.sql.dialects.dialect import Dialect, substring
from parseval.sql.errors import Unprobed


def standard_substring(text: Term, start: Term, count: Term | None) -> Term:
    """The SQL standard's substring: the characters of `text` at positions `start` to
    `start + count - 1` that exist, from `start` on without `count`. From a start of
    `1` or more it is `Substr`; from one below, the characters before `start` count
    against `count`: `Substr(text, 1, max(start + count - 1, 0))`, all of `text`
    without `count`. A negative `count`, an error in PostgreSQL, takes `Substr`'s
    value (§5)."""
    one = Const(1, INT)
    from_start = Substr(text, start, count)
    if count is None:
        from_first = Substr(text, one, None)
    else:
        end = Add(start, count)  # one past the last position asked
        length = Add(end, Const(-1, INT))
        clipped = Case(((LT3(length, Const(0, INT)), Const(0, INT)),), length)
        from_first = Substr(text, one, clipped)
    match start:
        case Const(value=int(value)):
            return from_start if value >= 1 else from_first
    # A NULL start takes the default, `Substr`'s, which is NULL.
    return Case(((LT3(start, one), from_first),), from_start)


class PostgreSQL(Dialect):
    """PostgreSQL's reading of SQL (design/dialects.md §5): the base's, with the
    meanings PostgreSQL gives where the dialects differ."""

    reads: ClassVar[type | None] = sqlglot_postgres.Postgres
    functions: ClassVar[Mapping[Key, Entry]] = {
        **Dialect.functions,
        exp.Substring: Rewrite(substring(standard_substring)),
    }

    def printed(
        self, term: Term, operand: Callable[[Term], exp.Expr]
    ) -> exp.Expr | None:
        """PostgreSQL's SQL where sqlglot's tree does not state the class's meaning
        (design/coverage.md §3.3): a difference of moments by its epoch, as PostgreSQL
        has no `TIMESTAMPDIFF`; a second, which `EXTRACT` gives with its fraction,
        whole; a microsecond, which it gives with the seconds, without them."""
        match term:
            case DateDiff(left=left, right=right, unit=unit):
                return _difference(operand(left), operand(right), unit, left)
            case Extract(arg=arg, part=DatePart.SECOND):
                return exp.Floor(this=_extract("SECOND", operand(arg)))
            case Extract(arg=arg, part=DatePart.MICROSECOND):
                field = _extract("MICROSECOND", operand(arg))
                return exp.Mod(this=field, expression=exp.Literal.number(1_000_000))
        return None


def _extract(field: str, value: exp.Expr) -> exp.Expr:
    return exp.Extract(this=exp.Var(this=field), expression=value)


def _difference(
    left: exp.Expr, right: exp.Expr, unit: TimeUnit, operand: Term
) -> exp.Expr:
    """Whole `unit`s from `right` to `left`, truncated toward zero: of dates, their
    difference in days; of moments, the seconds of their interval."""
    if isinstance(operand.sort, DateSort) and unit is TimeUnit.DAY:
        return exp.Sub(this=left, expression=right)
    seconds = _extract("EPOCH", exp.Paren(this=exp.Sub(this=left, expression=right)))
    match unit:
        case TimeUnit.DAY:
            day = exp.Literal.number(86_400)
            days = exp.Div(this=seconds, expression=day, typed=True, safe=False)
            return exp.Trunc(this=days)
        case TimeUnit.MICROSECOND:
            return exp.Mul(this=seconds, expression=exp.Literal.number(1_000_000))
    raise Unprobed("DateDiff", f"PostgreSQL has no difference in {unit.name}")
