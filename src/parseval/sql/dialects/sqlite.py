"""`sqlite`: SQLite's reading of SQL (design/dialects.md §4), the meanings the IR fixes
at translation: dates and times held as text, comparison affinity, Booleans as
integers, `LIKE` ignoring case, `JULIANDAY`, `DATETIME` and `TIME`, and text read as
a number or a moment; and its own SQL for the classes whose meaning sqlglot's trees do
not state in it (design/coverage.md §3.3). `SQLite` applies them where the translator
or the printer asks its dialect; each rule is one function."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime
from enum import Enum
from typing import TYPE_CHECKING, ClassVar

from sqlglot import exp
from sqlglot.dialects import sqlite as sqlglot_sqlite

from parseval.ir.sorts import (
    BOOL,
    FLOAT,
    INT,
    STRING,
    TIME,
    TIMESTAMP,
    DateSort,
    DecimalSort,
    FloatSort,
    IntSort,
    NumericSort,
    ScalarSort,
    Sort,
    StringSort,
    TimeSort,
    TimestampSort,
    TimestampTZSort,
)
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    NEQ3,
    Add,
    Avg,
    Case,
    Cast,
    Compare3,
    Const,
    DateAdd,
    DateDiff,
    DatePart,
    DateTrunc,
    Div,
    Extract,
    Format,
    IsNull,
    Mod,
    Now,
    Null,
    NumericPrefix,
    Or3,
    ReadMoment,
    Round,
    Substr,
    Sum,
    Term,
    TimeUnit,
    Trunc,
)
from parseval.ir.terms.strings import (
    CURRENT,
    FIELDS,
    prefix_numeral,
    whole_numeral,
)
from parseval.ir.values import read
from parseval.sql.catalog import Entry, Key, Rewrite
from parseval.sql.coercion import cast, scalar
from parseval.sql.dialects.dialect import (
    BUILTINS,
    REWRITES,
    Dialect,
    reads,
    substring,
)
from parseval.sql.errors import Feature, Unprobed, UnsupportedError
from parseval.sql.expressions import Expressions

if TYPE_CHECKING:
    from parseval.ir.terms import Aggregate


class SQLite(Dialect):
    """SQLite's reading of SQL (design/dialects.md §4)."""

    reads: ClassVar[type | None] = sqlglot_sqlite.SQLite
    like_fold: ClassVar[bool] = True
    numeric_booleans: ClassVar[bool] = True
    scalar_first_row: ClassVar[bool] = True
    integer_arguments_cast: ClassVar[bool] = True
    # The functions SQLite has that the IR states (§4.4): the rewrites it shares, and
    # `JULIANDAY`; the common built-ins (§5); every other is uninterpreted.
    functions: ClassVar[Mapping[Key, Entry]] = {
        **{
            cls: Rewrite(REWRITES[cls], reads(cls))
            for cls in (
                exp.If,
                exp.Coalesce,
                exp.Nullif,
                exp.Round,
                exp.TimeToStr,
                exp.TsOrDsToTimestamp,
                exp.CurrentDate,
                exp.CurrentTimestamp,
                exp.CurrentTime,
                exp.Abs,
                exp.Date,
            )
        },
        # `SUBSTR(s, start [, n])` is `Substr`, whose positions are SQLite's (§4.4).
        exp.Substring: Rewrite(substring(Substr)),
        **BUILTINS,
        "JULIANDAY": Rewrite(
            lambda expressions, node, _: _julianday(expressions, node)
        ),
        "DATETIME": Rewrite(
            lambda expressions, node, _: _clock_function(expressions, node, TIMESTAMP)
        ),
        "TIME": Rewrite(
            lambda expressions, node, _: _clock_function(expressions, node, TIME)
        ),
    }

    def printed(
        self, term: Term, operand: Callable[[Term], exp.Expr]
    ) -> exp.Expr | None:
        """SQLite's SQL where sqlglot's tree does not state the class's meaning
        (design/coverage.md §3.3): text read as a number by `CAST`, which reads its
        prefix; a real truncated or rounded to an integer by `CAST` and `ROUND`;
        moments, held as ISO text, read and written by `STRFTIME` and counted apart
        by `JULIANDAY`; and the classes SQLite has no SQL for, unprobed."""
        match term:
            case NumericPrefix(arg=arg, sort=sort):
                target = "INTEGER" if isinstance(sort, IntSort) else "REAL"
                return _cast(operand(arg), target)
            case Trunc(arg=arg, digits=Const(value=0)):
                if isinstance(arg.sort, IntSort):
                    return operand(arg)
                return _cast(_cast(operand(arg), "INTEGER"), "REAL")
            case Trunc():
                raise Unprobed("Trunc", "SQLite truncates to an integer alone")
            case Round(arg=arg, digits=Const(value=int(digits))) if (
                isinstance(arg.sort, IntSort) and digits >= 0
            ):
                return operand(arg)
            case Round(arg=arg) if isinstance(arg.sort, IntSort):
                raise Unprobed("Round", "SQLite rounds an integer to a real")
            case Mod() if not isinstance(term.sort, IntSort):
                raise Unprobed("Mod", "SQLite's % reads its operands as integers")
            case Cast(arg=arg, sort=sort):
                return _cast_held(operand(arg), arg.sort, sort)
            case ReadMoment(arg=arg):
                return _moment(operand(arg))
            case Now():
                return _moment(exp.Literal.string("now"))
            case DateTrunc(arg=arg, unit=unit):
                return _strftime(_truncated(unit, term.sort), operand(arg))
            case Extract(arg=arg, part=part):
                return _field(part, operand(arg))
            case DateDiff(left=left, right=right, unit=unit):
                return _difference(operand(left), operand(right), unit)
            case DateAdd(arg=arg, amount=amount, unit=TimeUnit.DAY):
                days = exp.DPipe(
                    this=operand(amount), expression=exp.Literal.string(" days")
                )
                if isinstance(term.sort, DateSort):
                    return _strftime("%Y-%m-%d", operand(arg), days)
                return _moment(operand(arg), days)
            case DateAdd(unit=unit):
                raise Unprobed("DateAdd", f"SQLite adds no {unit.name} as the IR does")
        return None

    def numeral_sort(self, text: str) -> ScalarSort:
        """A numeral is a real, `Float`, with a point or an exponent or past the 64-bit
        integers; else an integer (§4.3)."""
        return numeral_class(text)

    def literal(self, text: str, expected: ScalarSort) -> Term:
        """A string literal where a number or a condition is expected, read as SQLite
        reads text (§4.3, §4.5): a numeral throughout, but for spaces around it, is
        that number, of its own class where a decimal is expected; any other stays
        text, which its reader reads as a number."""
        if not isinstance(expected, NumericSort):
            return super().literal(text, expected)
        found = whole_numeral(text)
        if found is None:
            return Const(text, STRING)
        own = numeral_class(found)
        sort = expected if isinstance(expected, IntSort | FloatSort) else own
        value = read(found, sort)
        if value is None or (isinstance(sort, IntSort) and own == FLOAT):
            return Const(text, STRING)
        return Const(value, sort)

    def moment(self, term: Term) -> Term | None:
        """Text as the date functions read it, `ReadMoment`, a literal of `CURRENT` the
        statement's moment (§4.5); a date or moment as it is."""
        match term:
            case Const(value=str(text)) if text.lower() in CURRENT:
                return Now()
        if isinstance(term.sort, StringSort):
            return ReadMoment(term)
        return super().moment(term)

    def compare(
        self, cls: type[Compare3], a: exp.Expr, left: Term, b: exp.Expr, right: Term
    ) -> Term | None:
        """A comparison as SQLite makes it where its storage classes and affinities
        decide it (§4.1–§4.3); None where the IR's own does."""
        for node, other, number_left in ((b, left, True), (a, right, False)):
            literal = node.unnest()
            if not (isinstance(literal, exp.Literal) and literal.is_string):
                continue
            if isinstance(other.sort, DateSort | TimestampSort):
                return textual(cls, other, literal.name, other is left)
            if isinstance(other.sort, NumericSort) and (
                numeral(literal, other.sort) is None
            ):
                # Text that spells no number stays text, after every number.
                return by_class(cls, left, right, number_left)
        found = super().compare(cls, a, left, b, right)
        if found is not None:
            return found
        number_left = isinstance(left.sort, NumericSort)
        if not (
            (number_left and held_as_text(scalar(right)))
            or (held_as_text(scalar(left)) and isinstance(right.sort, NumericSort))
        ):
            return None
        number, text = (left, right) if number_left else (right, left)
        number_node, text_node = (a, b) if number_left else (b, a)
        text_affinity = affinity(text_node, text)
        number_affinity = affinity(number_node, number)
        if text_affinity is Affinity.TEXT and number_affinity is None:
            # The number takes the text column's affinity: it is compared as its text.
            literal = number_node.unnest()
            written: Term = (
                Const(number_text(number.value), STRING)
                if isinstance(literal, exp.Literal) and isinstance(number, Const)
                else cast(number, STRING)
            )
            return cls(written, text) if number_left else cls(text, written)
        if text_affinity is Affinity.TEXT:
            raise UnsupportedError(
                Feature.EXPRESSION,
                f"a TEXT column compared with a numeric column: {a.sql()}, {b.sql()}",
            )
        return by_class(cls, left, right, number_left)

    def operands(self, node: exp.Binary, left: Term, right: Term) -> tuple[Term, Term]:
        """Arithmetic's operands: a condition as the base reads it (§4.3), text as the
        number its shape fixes (§4.5)."""
        left, right = super().operands(node, left, right)
        return _operand(node, left), _operand(node, right)

    def aggregand(self, term: Term, kind: type[Aggregate]) -> Term:
        """A condition summed or averaged as the base reads it (§4.3); a number
        averaged as a `Float` (§4.3), text too; text summed as the number its shape
        fixes (§4.5)."""
        term = super().aggregand(term, kind)
        if kind is Avg:
            text = held_as_text(scalar(term))
            return numeric(term, FLOAT) if text else cast(term, FLOAT)
        if kind is not Sum or not held_as_text(scalar(term)):
            return term
        found = shaped(term, whole=True)
        if found is None:
            raise UnsupportedError(
                Feature.EXPRESSION, f"SUM of text whose number the text decides: {term}"
            )
        return found

    def cast_operand(self, value: Term, target: ScalarSort) -> Term:
        """The base's operand; a real or a decimal cast to an integer truncated toward
        zero first, as SQLite's `CAST` truncates where the IR's rounds (§4.5)."""
        found = super().cast_operand(value, target)
        real = isinstance(found.sort, FloatSort | DecimalSort)
        if isinstance(target, IntSort) and real:
            return Trunc(found, Const(0, INT))
        return found

    def text(self, term: Term) -> Term:
        """A number, a date or a moment read as a string is its text: a date or moment
        is held as its ISO text (§4.1, §4.4)."""
        if isinstance(term.sort, NumericSort | DateSort | TimestampSort):
            return cast(term, STRING)
        return term

    def held_text(self, term: Term) -> Term | None:
        """A string as it is, a date, moment or time as its ISO text (§4.1), which
        arithmetic, `SUM`, `AVG`, a cast and a condition read as a number (§4.5)."""
        return held(term) if held_as_text(scalar(term)) else None


# ---- text read as a number (§4.5) -------------------------------------------------------


def _operand(node: exp.Binary, term: Term) -> Term:
    """An operand of the arithmetic `node`: text as the number its shape fixes."""
    if not held_as_text(scalar(term)):
        return term
    found = shaped(term, whole=False)
    if found is None:
        raise UnsupportedError(
            Feature.EXPRESSION,
            f"arithmetic over text whose number the text decides: {node.sql()}",
        )
    return found


def held(term: Term) -> Term:
    """The text SQLite holds for `term`: a string as it is, a date, moment or time as
    its ISO text (§4.1)."""
    return term if isinstance(term.sort, StringSort) else Cast(term, STRING)


def numeric(term: Term, sort: IntSort | FloatSort) -> Term:
    """The text of `term` read as a number of `sort`: `NumericPrefix`."""
    return NumericPrefix(held(term), sort)


def shaped(term: Term, whole: bool) -> Term | None:
    """The text of `term` read as a number of the sort its shape fixes, by its prefix
    or, `whole`, by its numeric affinity, as `SUM` reads it; None where the text
    decides the sort."""
    text = held(term)
    sort = shape(text, whole)
    return None if sort is None else NumericPrefix(text, sort)


def shape(text: Term, whole: bool) -> IntSort | FloatSort | None:
    """The sort of the number the text `text` spells where its shape fixes it; None
    for any other text. By its prefix, a date's, moment's or time's ISO text, which
    starts with its year or hour, is an integer, as is a `Format` whose format starts
    with fields. By its numeric affinity (`whole`), text that is a numeral throughout,
    but for spaces around it, is that numeral's number and any other the real of its
    prefix: a `Format` of fields only is an integer, any other a real, as is an ISO
    text. A string literal's is its numeral's."""
    match text:
        case Cast(arg=arg) if isinstance(
            arg.sort, DateSort | TimeSort | TimestampSort | TimestampTZSort
        ):
            return FLOAT if whole else INT
        case Format(format=written) if whole:
            return INT if _fields_only(written.strip(_SPACES)) else FLOAT
        case Format(format=written) if _leading_fields(written.lstrip(_SPACES)):
            return INT
        case Const(value=str(value)):
            found = whole_numeral(value) if whole else prefix_numeral(value, False)
            if found is None:
                return FLOAT if whole else INT
            return numeral_class(found)
    return None


def numeral_class(numeral: str) -> IntSort | FloatSort:
    """SQLite's class of the number `numeral` spells: a real with a point or an
    exponent, or past the 64-bit integers; else an integer."""
    if set(numeral) & set(".eE") or not -(2**63) <= int(numeral) < 2**63:
        return FLOAT
    return INT


# SQLite's spaces (`sqlite3Isspace`).
_SPACES = " \t\n\v\f\r"


def _fields_only(written: str) -> bool:
    """Whether the format `written` is fields only: what it writes is digits."""
    return written != "" and _field_run(written) == len(written)


def _leading_fields(written: str) -> bool:
    """Whether the format `written` starts with fields, up to its end or a literal
    character that ends a numeral: what it writes there is an integer."""
    at = _field_run(written)
    return at > 0 and (at == len(written) or written[at] not in "0123456789.eE")


def _field_run(written: str) -> int:
    """The length of the run of field directives that starts the format `written`."""
    at = 0
    while written.startswith("%", at) and written[at + 1 : at + 2] in FIELDS:
        at += 2
    return at


# ---- dates and times as text (§4.1) ---------------------------------------------------

_EPOCH = datetime(1970, 1, 1)
_JULIAN_EPOCH = 2440587.5  # the Julian day of 1970-01-01 00:00


def textual(
    cls: type[Compare3], moment: Term, text: str, moment_left: bool
) -> Term | None:
    """A comparison of a date or moment with a string literal that is not its canonical
    ISO text, as SQLite makes it: of the texts, `CAST(d AS TEXT) op 'literal'`; None
    for a canonical literal, which compares as the value it denotes."""
    if not isinstance(moment.sort, DateSort | TimestampSort) or _canonical(
        text, moment.sort
    ):
        return None
    left, right = Cast(moment, STRING), Const(text, STRING)
    return cls(left, right) if moment_left else cls(right, left)


def _canonical(text: str, sort: DateSort | TimestampSort) -> bool:
    """Whether `text` is the ISO text SQLite holds for the value it denotes, the text
    the dump writes: `'2013-07-12 09:08:18'`, not `'2013-07-12 09:08:18.0'`."""
    value = read(text, sort)
    match value:
        case datetime():
            return value.isoformat(sep=" ") == text
        case date():
            return value.isoformat() == text
    return False


def _julianday(expressions: Expressions, node: exp.Expr) -> Term | None:
    """`JULIANDAY(d)` of one value the date functions read (§4.1, §4.5); None for any
    other call."""
    if not isinstance(node, exp.Anonymous) or len(node.expressions) != 1:
        return None
    moment = expressions.read_moment(node.expressions[0])
    return None if moment is None else julianday(moment)


def _clock_function(
    expressions: Expressions, node: exp.Expr, sort: TimestampSort | TimeSort
) -> Term | None:
    """`DATETIME(d)` and `TIME(d)`: the moment `d` as the date functions read it, to
    the second, or its time; `'now'` without `d` (§4.5). None for any other call: a
    modifier, as `'localtime'`, reads more than its arguments."""
    if not isinstance(node, exp.Anonymous) or len(node.expressions) > 1:
        return None
    moment = expressions.read_moment(node.expressions[0]) if node.expressions else Now()
    if moment is None:
        return None
    whole = DateTrunc(cast(moment, TIMESTAMP), TimeUnit.SECOND)
    return whole if isinstance(sort, TimestampSort) else cast(whole, TIME)


def julianday(moment: Term) -> Term:
    """`JULIANDAY(d)`: the days since noon of 4714 BC, as a `Float`."""
    at = moment if moment.sort == TIMESTAMP else Cast(moment, TIMESTAMP)
    micros = DateDiff(at, Const(_EPOCH, TIMESTAMP), TimeUnit.MICROSECOND)
    days = Div(Cast(micros, FLOAT), Const(86_400_000_000.0, FLOAT))
    return Add(days, Const(_JULIAN_EPOCH, FLOAT))


# ---- comparison affinity (§4.2) ----------------------------------------------------------


class Affinity(Enum):
    TEXT = "text"
    NUMERIC = "numeric"


def affinity(node: exp.Expr, term: Term) -> Affinity | None:
    """The affinity of an operand: a column's or a `CAST`'s by its sort, none for any
    other expression (SQLite, *Datatypes In SQLite* §3)."""
    node = node.unnest()
    if isinstance(node, exp.Column | exp.Cast):
        return Affinity.TEXT if isinstance(term.sort, StringSort) else Affinity.NUMERIC
    return None


def held_as_text(sort: ScalarSort) -> bool:
    """Whether SQLite holds a value of `sort` as text: a string, a date, a time or a
    moment."""
    return isinstance(
        sort, StringSort | DateSort | TimeSort | TimestampSort | TimestampTZSort
    )


def number_text(value: object) -> str:
    """A number as SQLite writes it as text: an integer plainly, a real by `%!.15g`,
    always with a point."""
    if isinstance(value, int):
        return str(value)
    text = format(float(value), ".15g")  # type: ignore[arg-type]
    mantissa, _, exponent = text.partition("e")
    if "." not in mantissa:
        mantissa += ".0"
    if not exponent:
        return mantissa
    sign, digits = exponent[0], exponent[1:].lstrip("0") or "0"
    return f"{mantissa}e{sign}{digits.zfill(2)}"


def by_class(cls: type[Compare3], left: Term, right: Term, number_left: bool) -> Term:
    """A comparison of a number with a text value, whose classes differ: SQLite orders
    every number before every text, so it is a constant, UNKNOWN where an operand is
    NULL."""
    less = number_left  # the left operand is the smaller
    holds = {
        EQ3: False,
        NEQ3: True,
        LT3: less,
        LTE3: less,
        GT3: not less,
        GTE3: not less,
    }[cls]
    unknown = Or3((IsNull(left), IsNull(right)))
    return Case(((unknown, Null(BOOL)),), Const(holds, BOOL))


def numeral(node: exp.Expr, sort: ScalarSort) -> object | None:
    """The number a string literal spells for a numeric `sort`, None when it spells
    none."""
    node = node.unnest()
    if not (isinstance(node, exp.Literal) and node.is_string):
        return None
    found = whole_numeral(node.name)
    return None if found is None else read(found, sort)


# ---- moments held as text, printed (design/coverage.md §3.3) -----------------------------

_TRUNCATED: dict[TimeUnit, tuple[str | None, str]] = {
    TimeUnit.YEAR: ("%Y-01-01", "%Y-01-01 00:00:00"),
    TimeUnit.MONTH: ("%Y-%m-01", "%Y-%m-01 00:00:00"),
    TimeUnit.DAY: ("%Y-%m-%d", "%Y-%m-%d 00:00:00"),
    TimeUnit.HOUR: (None, "%Y-%m-%d %H:00:00"),
    TimeUnit.MINUTE: (None, "%Y-%m-%d %H:%M:00"),
    TimeUnit.SECOND: (None, "%Y-%m-%d %H:%M:%S"),
}
_FIELDS: dict[DatePart, str] = {
    DatePart.YEAR: "%Y",
    DatePart.MONTH: "%m",
    DatePart.DAY: "%d",
    DatePart.HOUR: "%H",
    DatePart.MINUTE: "%M",
    DatePart.SECOND: "%S",
    DatePart.DOY: "%j",
    DatePart.DOW: "%w",
}
_DAY_MS = 86_400_000


def _cast(value: exp.Expr, target: str) -> exp.Expr:
    return exp.Cast(this=value, to=exp.DataType.build(target, dialect="sqlite"))


def _strftime(text: str, *args: exp.Expr) -> exp.Expr:
    """`STRFTIME(text, …)`: the moment SQLite reads from `args`, written by `text`."""
    return exp.Anonymous(
        this="STRFTIME",
        expressions=[exp.Literal.string(text), *(a.copy() for a in args)],
    )


def _moment(*args: exp.Expr) -> exp.Expr:
    """The ISO text the dump holds for the moment SQLite reads from `args`: its
    seconds whole, or with six digits of fraction. SQLite reads milliseconds."""
    whole = exp.Like(
        this=_strftime("%f", *args), expression=exp.Literal.string("%.000")
    )
    fraction = exp.DPipe(
        this=_strftime("%Y-%m-%d %H:%M:%f", *args),
        expression=exp.Literal.string("000"),
    )
    return exp.Case(
        ifs=[exp.If(this=whole, true=_strftime("%Y-%m-%d %H:%M:%S", *args))],
        default=fraction,
    )


def _clock(value: exp.Expr) -> exp.Expr:
    """The ISO text of the time of day of the moment `value`."""
    whole = exp.Like(
        this=_strftime("%f", value), expression=exp.Literal.string("%.000")
    )
    fraction = exp.DPipe(
        this=_strftime("%H:%M:%f", value), expression=exp.Literal.string("000")
    )
    return exp.Case(
        ifs=[exp.If(this=whole, true=_strftime("%H:%M:%S", value))], default=fraction
    )


def _cast_held(value: exp.Expr, source: Sort, target: ScalarSort) -> exp.Expr | None:
    """A cast between the texts SQLite holds for dates, moments and times, and of a
    real to an integer, rounded as the IR's cast rounds; None for any other cast,
    which `CAST` states."""
    if (
        isinstance(source, ScalarSort)
        and held_as_text(source)
        and isinstance(target, StringSort)
    ):
        return value
    match source, target:
        case DateSort(), TimestampSort():
            return _strftime("%Y-%m-%d %H:%M:%S", value)
        case TimestampSort(), DateSort():
            return _strftime("%Y-%m-%d", value)
        case TimestampSort(), TimeSort():
            return _clock(value)
        case StringSort(), DateSort() | TimestampSort() | TimeSort():
            raise Unprobed("Cast", "SQLite reads no text as a date as the IR does")
        case FloatSort() | DecimalSort(), IntSort():
            return _cast(exp.Round(this=value), "INTEGER")
    return None


def _truncated(unit: TimeUnit, sort: Sort) -> str:
    """The format that writes a date or moment truncated to `unit`."""
    formats = _TRUNCATED.get(unit)
    if formats is None or isinstance(sort, TimeSort):
        raise Unprobed("DateTrunc", f"SQLite truncates no {sort!r} to {unit.name}")
    text = formats[0] if isinstance(sort, DateSort) else formats[1]
    if text is None:
        raise Unprobed("DateTrunc", f"a date truncated to {unit.name}")
    return text


def _field(part: DatePart, value: exp.Expr) -> exp.Expr:
    """`part` of the date or moment `value`, an integer."""
    if part is DatePart.QUARTER:
        month = _cast(_strftime("%m", value), "INTEGER")
        shifted = exp.Paren(this=exp.Add(this=month, expression=exp.Literal.number(2)))
        return exp.Div(this=shifted, expression=exp.Literal.number(3), typed=True)
    if part is DatePart.MICROSECOND:
        micros = exp.Mul(
            this=_strftime("%f", value), expression=exp.Literal.number(1_000_000)
        )
        whole = _cast(exp.Round(this=micros), "INTEGER")
        return exp.Mod(this=whole, expression=exp.Literal.number(1_000_000))
    return _cast(_strftime(_FIELDS[part], value), "INTEGER")


def _difference(left: exp.Expr, right: exp.Expr, unit: TimeUnit) -> exp.Expr:
    """Whole `unit`s from `right` to `left`, truncated toward zero, from the
    milliseconds between them, which SQLite reads exactly."""
    days = exp.Sub(
        this=exp.Anonymous(this="JULIANDAY", expressions=[left]),
        expression=exp.Anonymous(this="JULIANDAY", expressions=[right]),
    )
    ms = exp.Mul(this=exp.Paren(this=days), expression=exp.Literal.number(_DAY_MS))
    whole = _cast(exp.Round(this=ms), "INTEGER")
    match unit:
        case TimeUnit.DAY:
            day = exp.Literal.number(_DAY_MS)
            return exp.Div(this=whole, expression=day, typed=True, safe=False)
        case TimeUnit.MICROSECOND:
            return exp.Mul(this=whole, expression=exp.Literal.number(1_000))
    raise Unprobed("DateDiff", f"SQLite counts no {unit.name} as the IR does")
