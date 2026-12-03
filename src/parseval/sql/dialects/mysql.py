"""`mysql`: MySQL's reading of SQL (design/dialects.md §6), the meanings it gives where
the dialects differ: Booleans as integers, text read as a double, dates read from
text and as numbers, decimals held and shown at MySQL's precision, `SUBSTRING`'s
positions; and its own SQL for the classes whose meaning sqlglot's trees do not state
in it (design/coverage.md §3.3). `MySQL` applies them where the translator or the
printer asks its dialect; each rule is one function."""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from enum import Enum
from typing import TYPE_CHECKING, Any, ClassVar

from sqlglot import exp
from sqlglot.dialects import mysql as sqlglot_mysql
from sqlglot.optimizer.helpers import projection_has_aggregate
from sqlglot.optimizer.scope import Scope, build_scope, find_all_in_scope, find_in_scope

from parseval.ir.sorts import (
    DATE,
    FLOAT,
    INT,
    STRING,
    TIMESTAMP,
    DateSort,
    DecimalSort,
    IntSort,
    NumericSort,
    StringSort,
    TimestampSort,
)
from parseval.ir.terms import (
    EQ3,
    LT3,
    Arithmetic,
    Avg,
    Case,
    Cast,
    Compare3,
    Const,
    DatePart,
    Div,
    Extract,
    Format,
    NumericPrefix,
    Substr,
    Sum,
    Term,
    Trunc,
    UninterpretedFunc,
)
from parseval.ir.terms.strings import whole_numeral
from parseval.ir.values import read
from parseval.sql.catalog import Entry, Key, Rewrite
from parseval.sql.coercion import cast, unify
from parseval.sql.dialects.dialect import CONCAT, Dialect, substring
from parseval.sql.errors import Feature, UnsupportedError

if TYPE_CHECKING:
    from sqlglot.optimizer.annotate_types import TypeAnnotator
    from sqlglot.schema import MappingSchema
    from sqlglot.typing import ExprMetadataType

    from parseval.ir.sorts import ScalarSort
    from parseval.ir.terms import Aggregate
    from parseval.sql.expressions import Expressions


def _concat(
    expressions: Expressions, node: exp.Concat, expected: ScalarSort | None
) -> Term | None:
    """`CONCAT(a, b, …)`: NULL where an argument is, each argument read as text, the
    base's `concat` left to right (§6.8); one that reads NULL as `''` is any other
    function."""
    if node.args.get("coalesce"):
        return None
    texts = [expressions.text_operand(arg) for arg in node.expressions]
    if not all(isinstance(text.sort, StringSort) for text in texts):
        return None  # an argument whose text is not yet MySQL's (§6.9)
    found = texts[0]
    for text in texts[1:]:
        found = UninterpretedFunc(CONCAT.name, (found, text), CONCAT.result)
    return found


def mysql_substring(text: Term, start: Term, count: Term | None) -> Term:
    """MySQL's substring: `''` from position `0`, for a `count` below `1`, and from a
    negative position before the first character; else `Substr`, whose positive and
    negative positions are MySQL's. Without `count`, a position is before the first
    character exactly when the one character there is `''` (§6)."""
    empty = Const("", STRING)
    one = Const(1, INT)
    match start, count:
        case Const(value=int(s)), None if s >= 1:
            return Substr(text, start, None)
        case Const(value=int(s)), Const(value=int(c)) if s >= 1 and c >= 1:
            return Substr(text, start, count)
    short = EQ3(Substr(text, start, one), empty) if count is None else LT3(count, one)
    return Case(
        ((EQ3(start, Const(0, INT)), empty), (short, empty)),
        Substr(text, start, count),
    )


# ---- decimal scales (§6.5) ----------------------------------------------------------

# MySQL's `div_precision_increment`, at its default; the largest precision and scale
# of a decimal; the digits of one word, the unit a quotient is held to.
_INCREMENT = 4
_PRECISION = 65
_MOST_SCALE = 30
_WORD = 9
# The clauses that keep MySQL from merging a derived table.
_UNMERGED = ("group", "having", "distinct", "limit", "offset")


class Kind(Enum):
    """MySQL's classes of numbers (MySQL Reference Manual, *Type Conversion in
    Expression Evaluation*, *Precision Math*)."""

    INTEGER = "integer"
    DECIMAL = "decimal"
    DOUBLE = "double"


@dataclass(frozen=True, slots=True)
class Number:
    """A class of number, with a decimal's scale."""

    kind: Kind
    scale: int = 0


def typed_number(node: exp.Expr) -> Number | None:
    """The class of number `node`'s type is: an integer or a Boolean, which MySQL's is
    (§6.2), an integer; a decimal of its scale; a float or a double a double; None for
    any other type."""
    found = node.type
    if found is None:
        return None
    if found.this in exp.DataType.INTEGER_TYPES or found.this == exp.DType.BOOLEAN:
        return Number(Kind.INTEGER)
    if found.this == exp.DType.DECIMAL:
        params = found.expressions
        return Number(Kind.DECIMAL, int(params[1].this.name) if len(params) == 2 else 0)
    if found.this in exp.DataType.REAL_TYPES:
        return Number(Kind.DOUBLE)
    return None


def read_number(node: exp.Expr) -> Number | None:
    """The class of number MySQL reads `node` as where a number is expected: its
    type's, a date's an integer (§6.4), text a double (§6.3); None for a node of no
    known type."""
    found = typed_number(node)
    if found is not None or node.type is None:
        return found
    if node.type.this in exp.DataType.TEMPORAL_TYPES:
        return Number(Kind.INTEGER)
    if node.type.this in exp.DataType.TEXT_TYPES:
        return Number(Kind.DOUBLE)
    return None


def scale(node: exp.Expr) -> int | None:
    """The scale MySQL types `node` with: a decimal's, `0` for an integer; None for any
    other value."""
    found = typed_number(node)
    return None if found is None or found.kind is Kind.DOUBLE else found.scale


def _arithmetic(node: exp.Expr) -> list[Number | None]:
    return [read_number(node.this), read_number(node.expression)]


def _argument(node: exp.Expr) -> list[Number | None]:
    return [read_number(node.this)]


def _choice(node: exp.Expr) -> list[Number | None]:
    # A branch of any other type makes the value text, which sqlglot types.
    return [typed_number(b) for b in _branches(node)]


# The expressions MySQL types as numbers of their own class, but numerals, each with
# the classes of the operands its class is given from (§6.5).
_OPERANDS: dict[type[exp.Expr], Callable[[exp.Expr], list[Number | None]]] = {
    **dict.fromkeys((exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod), _arithmetic),
    **dict.fromkeys((exp.Sum, exp.Avg, exp.Round, exp.Trunc), _argument),
    **dict.fromkeys((exp.Case, exp.If, exp.Coalesce, exp.Nullif), _choice),
}


def _result(node: exp.Expr) -> Number | None:
    """The class of number MySQL gives `node`, a numeral or one of `_OPERANDS`, from
    its operands' (§6.5); None where it is no number or an operand's class is not
    known."""
    match node:
        case exp.Literal(is_string=True):
            return None
        case exp.Literal():
            written = node.name
            if set(written) & set("eE"):
                return Number(Kind.DOUBLE)
            if "." in written:
                return Number(Kind.DECIMAL, len(written.split(".")[1]))
            return Number(Kind.INTEGER)
    operands = _OPERANDS[type(node)](node)
    if not operands or None in operands:
        return None
    numbers = [n for n in operands if n is not None]
    kinds = {n.kind for n in numbers}
    if Kind.DOUBLE in kinds:
        return Number(Kind.DOUBLE)
    first = numbers[0]
    match node:
        case exp.Div() | exp.Avg():
            return Number(Kind.DECIMAL, first.scale + _INCREMENT)
        case exp.Round() | exp.Trunc():
            digits = node.args.get("decimals")
            if digits is None:
                return Number(first.kind)
            if isinstance(digits, exp.Literal) and digits.is_int:
                return Number(first.kind, max(0, min(int(digits.name), first.scale)))
            return first
    kind = Kind.DECIMAL if Kind.DECIMAL in kinds else Kind.INTEGER
    if isinstance(node, exp.Mul):
        return Number(kind, sum(n.scale for n in numbers))
    return Number(kind, max(n.scale for n in numbers))


def _branches(node: exp.Expr) -> list[exp.Expr]:
    """The values `node` may take, NULL left out, which takes any class."""
    match node:
        case exp.Case():
            found = [i.args["true"] for i in node.args["ifs"]]
            found.append(node.args.get("default"))
        case exp.If():
            found = [node.args["true"], node.args.get("false")]
        case exp.Coalesce():
            found = [node.this, *node.expressions]
        case _:
            found = [node.this]
    return [b for b in found if b is not None and not isinstance(b, exp.Null)]


def _typed(cls: type[exp.Expr]) -> Callable[[TypeAnnotator, exp.Expr], Any]:
    """The annotator of `cls`: MySQL's class of number where `node` is one, else
    sqlglot's."""
    own = sqlglot_mysql.MySQL.EXPRESSION_METADATA[cls]

    def annotate(annotator: TypeAnnotator, node: exp.Expr) -> exp.Expr:
        found = _result(node)
        if found is None:
            if "annotator" in own:
                own["annotator"](annotator, node)
            else:
                annotator._set_type(node, own["returns"])
            return node
        match found.kind:
            case Kind.INTEGER:
                annotator._set_type(node, exp.DType.BIGINT)
            case Kind.DOUBLE:
                annotator._set_type(node, exp.DType.DOUBLE)
            case Kind.DECIMAL:
                written = f"DECIMAL({_PRECISION}, {min(found.scale, _MOST_SCALE)})"
                annotator._set_type(node, exp.DataType.build(written))
        return node

    return annotate


def _held(node: exp.Expr, term: Term) -> Term:
    """The quotient `term` of `node`, of scale `s`, as MySQL holds it: truncated to
    `9·⌈s/9⌉` places (§6.5)."""
    found = scale(node)
    if found is None:
        raise UnsupportedError(
            Feature.EXPRESSION, f"a quotient whose scale is not typed: {node.sql()}"
        )
    return Trunc(term, Const(-(-found // _WORD) * _WORD, INT))


class MySQL(Dialect):
    """MySQL's reading of SQL (design/dialects.md §6): the base's, with the meanings
    MySQL gives where the dialects differ."""

    reads: ClassVar[type | None] = sqlglot_mysql.MySQL
    numeric_booleans: ClassVar[bool] = True
    keyless_references: ClassVar[bool] = True
    having_filters: ClassVar[bool] = True
    exact_division: ClassVar[bool] = True
    integer_arguments_cast: ClassVar[bool] = True
    expression_metadata: ClassVar[ExprMetadataType | None] = {
        **sqlglot_mysql.MySQL.EXPRESSION_METADATA,
        exp.Literal: {"annotator": _typed(exp.Literal)},
        **{cls: {"annotator": _typed(cls)} for cls in _OPERANDS},
    }
    functions: ClassVar[Mapping[Key, Entry]] = {
        **Dialect.functions,
        exp.Substring: Rewrite(substring(mysql_substring)),
        exp.Concat: Rewrite(_concat, frozenset({"safe", "coalesce"})),
        "ADDDATE": Rewrite(lambda e, node, expected: _add_date(e, node, exp.DateAdd)),
        "SUBDATE": Rewrite(lambda e, node, expected: _add_date(e, node, exp.DateSub)),
    }

    def printed(
        self, term: Term, operand: Callable[[Term], exp.Expr]
    ) -> exp.Expr | None:
        """MySQL's SQL where sqlglot's tree does not state the class's meaning
        (design/coverage.md §3.3): a quotient of integers by `DIV`, as its `/` divides
        them exactly; text read as a number by its prefix, as its `CAST` reads it;
        the day of the week from Sunday as `0` and the day of the year by their
        functions, as its `EXTRACT` has neither."""
        match term:
            case Div(left=left, right=right) if isinstance(term.sort, IntSort):
                return exp.IntDiv(this=operand(left), expression=operand(right))
            case NumericPrefix(arg=arg, sort=sort):
                target = "SIGNED" if isinstance(sort, IntSort) else "DOUBLE"
                return exp.Cast(
                    this=operand(arg), to=exp.DataType.build(target, dialect="mysql")
                )
            case Extract(arg=arg, part=DatePart.DOW):
                day = exp.DayOfWeek(this=operand(arg))
                return exp.Sub(this=day, expression=exp.Literal.number(1))
            case Extract(arg=arg, part=DatePart.DOY):
                return exp.DayOfYear(this=operand(arg))
        return None

    def resolve(self, statement: exp.Expr, schema: MappingSchema) -> exp.Expr:
        """`GROUP BY` and `HAVING` read a name from `FROM` first, then the select list:
        an unqualified name that columns of several `FROM` items have is the one
        select-list item of that name (§6.6)."""
        root = build_scope(statement)
        if root is None:
            return statement
        for scope in root.traverse():
            if isinstance(scope.expression, exp.Select):
                _resolve_grouped(scope, schema)
        return statement

    def literal(self, text: str, expected: ScalarSort) -> Term:
        """A string literal where a number or a condition is expected (§6.3): a
        numeral throughout, but for spaces around it, that `expected` reads is that
        number; any other stays text, which its reader reads as a number."""
        if isinstance(expected, DateSort | TimestampSort):
            return _moment_literal(text)
        if not isinstance(expected, NumericSort):
            return super().literal(text, expected)
        found = whole_numeral(text)
        value = None if found is None else read(found, expected)
        return Const(text, STRING) if value is None else Const(value, expected)

    def moment(self, term: Term) -> Term | None:
        """A string literal a date function reads is the date or moment MySQL reads it
        as (§6.4); a date or moment as it is."""
        match term:
            case Const(value=str(text)):
                return _moment_literal(text)
        return super().moment(term)

    def condition(self, term: Term) -> Term:
        """A date read as a condition is its number (§6.4), read as the base reads a
        number; text the double it spells (§6.2)."""
        return super().condition(date_number(term))

    def compare(
        self, cls: type[Compare3], a: exp.Expr, left: Term, b: exp.Expr, right: Term
    ) -> Term | None:
        """Text compared with a number compares two doubles (§6.3); a date with a
        number, its number (§6.4); a condition with a number the base's."""
        if isinstance(left.sort, StringSort) and isinstance(right.sort, NumericSort):
            return cls(_double(left), cast(right, FLOAT))
        if isinstance(left.sort, NumericSort) and isinstance(right.sort, StringSort):
            return cls(cast(left, FLOAT), _double(right))
        if isinstance(right.sort, NumericSort) and _temporal(left):
            return cls(*unify(date_number(left), right))
        if isinstance(left.sort, NumericSort) and _temporal(right):
            return cls(*unify(left, date_number(right)))
        return super().compare(cls, a, left, b, right)

    def operands(self, node: exp.Binary, left: Term, right: Term) -> tuple[Term, Term]:
        """Arithmetic's operands, each read as the class of number MySQL types its node
        with (§6.5): text, a string literal among it, as the double it spells (§6.3);
        a condition as the base reads it."""
        left, right = _read(node.this, left), _read(node.expression, right)
        return super().operands(node, left, right)

    def aggregand(self, term: Term, kind: type[Aggregate]) -> Term:
        """Text summed or averaged as the double it spells (§6.3), a condition as the
        base reads it."""
        term = super().aggregand(term, kind)
        return _double(date_number(term)) if kind in (Sum, Avg) else term

    def cast_target(self, to: exp.DataType) -> ScalarSort:
        """`CAST(x AS CHAR)` without a length is a string of any length, where a
        `CHAR` column is `CHAR(1)` (§6.3)."""
        if to.this == exp.DType.CHAR and not to.expressions:
            return STRING
        return super().cast_target(to)

    def cast_operand(self, value: Term, target: ScalarSort) -> Term:
        """A date cast to a number is its number (§6.4); text read as the base reads
        it, `CAST(s AS SIGNED)` its longest integer prefix, to a double its longest
        numeral prefix (§6.3); a cast of text to a decimal not yet (§6.9)."""
        if isinstance(target, NumericSort):
            value = date_number(value)
        return super().cast_operand(value, target)

    def text(self, term: Term) -> Term:
        """A date, a moment or an integer read as a string is its text (§6.4); a
        decimal or a double as it is, whose text is not yet MySQL's (§6.9)."""
        if isinstance(term.sort, IntSort | DateSort | TimestampSort):
            return cast(term, STRING)
        return term

    def held_text(self, term: Term) -> Term | None:
        """A string as it is (§6.3); a date is read as a number by its digits
        (§6.4)."""
        return term if isinstance(term.sort, StringSort) else None

    def arithmetic(self, node: exp.Binary, term: Arithmetic) -> Term:
        """A quotient of exact numbers held to `9·⌈s/9⌉` places, truncated, `s` its
        scale (§6.5); else the base's."""
        found = super().arithmetic(node, term)
        if isinstance(node, exp.Div) and isinstance(found.sort, DecimalSort):
            return _held(node, found)
        return found

    def aggregated(self, node: exp.Expr, term: Term) -> Term:
        """A window function's value as MySQL stores it; an `AVG` of exact numbers
        held as a quotient is (§6.5)."""
        if isinstance(node, exp.Window):
            return self.stored(node, term)
        if isinstance(node, exp.Avg) and isinstance(term.sort, DecimalSort):
            return _held(node, term)
        return term

    def materializes(self, node: exp.Expr) -> bool:
        """Whether MySQL materializes the derived table or CTE `node` rather than
        merging it into the query reading it (MySQL Reference Manual, *Optimizing
        Derived Tables*): a set operation, or a SELECT that aggregates, groups, has
        DISTINCT, HAVING, LIMIT, a window function or a subquery in its select list,
        or reads no table (§6.5)."""
        if not isinstance(node, exp.Select):
            return True
        if any(node.args.get(key) for key in _UNMERGED):
            return True
        items = node.expressions
        return (
            any(projection_has_aggregate(item) for item in items)
            or any(find_in_scope(item, exp.Window) for item in items)
            or any(item.find(exp.Subquery) for item in items)
            or not node.args.get("from_")
        )

    def stored(self, node: exp.Expr, term: Term) -> Term:
        """A decimal MySQL computed, stored in its type: rounded half away from zero to
        its scale, `CAST(x AS DECIMAL(65, s))` (§6.5)."""
        found = scale(node)
        sort = term.sort
        if found is None or not (isinstance(sort, DecimalSort) and sort.scale is None):
            return term
        return Cast(term, DecimalSort(_PRECISION, found))


def _double(term: Term) -> Term:
    """Text where a number is read: the double it spells (§6.3)."""
    return NumericPrefix(term, FLOAT) if isinstance(term.sort, StringSort) else term


def _read(node: exp.Expr, term: Term) -> Term:
    """The operand `term` of arithmetic, translated from `node`: text the double it
    spells, a date its number, as wherever a number is read; and a double where MySQL
    types `node` as one, as a string literal read as a number is (§6.3–§6.5)."""
    term = _double(date_number(term))
    found = read_number(node)
    return (
        cast(term, FLOAT) if found is not None and found.kind is Kind.DOUBLE else term
    )


# ---- dates (§6.4) ------------------------------------------------------------------

# A date MySQL reads from text: a year of four digits or two, a month and a day, with
# any punctuation between them, then a time after spaces or a `T`, its minutes,
# seconds and fraction optional; or six or eight digits. Trailing text is ignored.
_DELIMITED = re.compile(
    r"\s*(\d{4}|\d{2})[^\w\s](\d{1,2})[^\w\s](\d{1,2})"
    r"(?:(?:\s+|T)(\d{1,2})(?::(\d{1,2})(?::(\d{1,2})(?:\.(\d{1,6}))?)?)?)?"
)
_PACKED = re.compile(r"\s*(\d{4}|\d{2})(\d{2})(\d{2})(?!\d)")


def mysql_moment(text: str) -> date | datetime | None:
    """The date, or the moment where `text` has a time, MySQL reads from `text` (MySQL
    Reference Manual, *Date and Time Literals*); None where it reads none, which is
    an error in MySQL."""
    found = _DELIMITED.match(text) or _PACKED.fullmatch(text.rstrip()) or None
    if found is None:
        return None
    year, month, day, *clock = found.groups()
    century = 0 if len(year) == 4 else 1900 if int(year) >= 70 else 2000
    day_of = _valid(century + int(year), int(month), int(day))
    if day_of is None or not clock or clock[0] is None:
        return day_of
    hour, minute, second = (int(c or "0") for c in clock[:3])
    if not (hour < 24 and minute < 60 and second < 60):
        return None
    micros = int((clock[3] or "").ljust(6, "0"))
    return datetime.combine(day_of, time(hour, minute, second, micros))


def _valid(year: int, month: int, day: int) -> date | None:
    """The date of `year`, `month` and `day`, None where there is none or the IR's
    dates, years 1 to 9999, hold none (`uexpr.md` §2)."""
    if (
        not 1 <= year <= 9999
        or not 1 <= month <= 12
        or not 1 <= day <= calendar.monthrange(year, month)[1]
    ):
        return None
    return date(year, month, day)


def _moment_literal(text: str) -> Term:
    """The string literal `text` read as a date or a moment (§6.4)."""
    found = mysql_moment(text)
    if found is None:
        raise UnsupportedError(
            Feature.EXPRESSION, f"text MySQL reads no date from: {text!r}"
        )
    if isinstance(found, datetime):
        return Const(found, TIMESTAMP)
    return Const(found, DATE)


def date_number(term: Term) -> Term:
    """A date or a moment read as a number: the integer of its digits, `YYYYMMDD` or
    `YYYYMMDDHHMMSS` (§6.4); any other value as it is."""
    match term.sort:
        case DateSort():
            return NumericPrefix(Format(term, "%Y%m%d"), INT)
        case TimestampSort():
            return NumericPrefix(Format(term, "%Y%m%d%H%M%S"), INT)
    return term


def _add_date(
    expressions: Expressions, node: exp.Expr, cls: type[exp.DateAdd | exp.DateSub]
) -> Term | None:
    """`ADDDATE(d, n)` and `SUBDATE(d, n)`: `DATE_ADD` and `DATE_SUB` of an interval,
    or of `n` days (§6.4)."""
    match node.expressions:
        case [this, exp.Interval() as interval]:
            spelled = cls(this=this.copy(), expression=interval.copy())
        case [this, amount]:
            spelled = cls(
                this=this.copy(), expression=amount.copy(), unit=exp.var("DAY")
            )
        case _:
            return None
    return expressions.date_add_function(spelled, None)


def _temporal(term: Term) -> bool:
    return isinstance(term.sort, DateSort | TimestampSort)


# ---- names (§6.6) ------------------------------------------------------------------


def _resolve_grouped(scope: Scope, schema: MappingSchema) -> None:
    """In `scope`'s `GROUP BY` and `HAVING`, each unqualified name that several of its
    sources have, replaced by the one select-list item of that name; a name with no
    such item, or two, left for `qualify`, which rejects it as MySQL does."""
    select = scope.expression
    owners: dict[str, int] = {}
    for _, source in scope.selected_sources.values():
        for name in _source_names(source, schema):
            owners[name.lower()] = owners.get(name.lower(), 0) + 1
    items: dict[str, list[exp.Expr]] = {}
    for item in select.expressions:
        items.setdefault(item.alias_or_name.lower(), []).append(item)
    for clause in (select.args.get("group"), select.args.get("having")):
        if clause is None:
            continue
        for column in list(find_all_in_scope(clause, exp.Column)):
            name = column.name.lower()
            found = items.get(name, [])
            if column.table or owners.get(name, 0) < 2 or len(found) != 1:
                continue
            column.replace(found[0].unalias().copy())


def _source_names(source: exp.Table | Scope, schema: MappingSchema) -> list[str]:
    """The column names a `FROM` source has."""
    if isinstance(source, Scope):
        query = source.expression
        return list(query.named_selects) if isinstance(query, exp.Query) else []
    return list(schema.column_names(source)) if schema.find(source) else []
