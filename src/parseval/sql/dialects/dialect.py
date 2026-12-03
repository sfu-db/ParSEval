"""`dialect`: what a SQL dialect decides at translation (design/dialects.md §2): the
base `Dialect`, PostgreSQL's meaning (§5), whose methods a dialect overrides where its
system reads SQL otherwise. parseval's dialects are one fixed table
(`parseval.sql.dialects.dialect_of`); what sqlglot's dialect states, the translator
reads from sqlglot."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, ClassVar

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect as SqlglotDialect
from sqlglot.dialects.dialect import DialectType

from parseval.ir.sorts import (
    BOOL,
    DECIMAL,
    FLOAT,
    INT,
    STRING,
    TIMESTAMP,
    BoolSort,
    DateSort,
    DecimalSort,
    FloatSort,
    IntSort,
    NumericSort,
    ScalarSort,
    TimestampSort,
    TimestampTZSort,
)
from parseval.ir.specs import BuiltinFunction, Function
from parseval.ir.terms import (
    EQ3,
    NEQ3,
    Arithmetic,
    Avg,
    Case,
    Compare3,
    Const,
    Div,
    Mod,
    Not3,
    Now,
    Null,
    NumericPrefix,
    Sum,
    Term,
)
from parseval.ir.values import read
from parseval.solver.interface import Kind, Solver
from parseval.sql.catalog import Builtin, Entry, Key, Rewrite, Translation
from parseval.sql.coercion import cast, unify
from parseval.sql.datatypes import sort_of
from parseval.sql.errors import Feature, UnsupportedError
from parseval.sql.expressions import Expressions

if TYPE_CHECKING:
    from sqlglot.schema import MappingSchema
    from sqlglot.typing import ExprMetadataType

    from parseval.ir.terms import Aggregate

_INTEGER = re.compile(r"\d+")
_FRACTION = re.compile(r"(\d*)\.(\d*)")

# The functions the IR states, by sqlglot's class, as the translator states them
# (§3.1): each dialect's catalog takes those it has.
REWRITES: dict[type[exp.Expr], Translation] = {
    exp.If: Expressions.conditional,
    exp.Coalesce: Expressions.coalesce,
    exp.Nullif: Expressions.nullif,
    exp.Round: Expressions.rounding,
    exp.Trunc: Expressions.rounding,
    exp.TimeToStr: Expressions.time_to_str,
    exp.TsOrDsToTimestamp: Expressions.ts_or_ds,
    **dict.fromkeys(
        (
            exp.DateAdd,
            exp.DateSub,
            exp.TsOrDsAdd,
            exp.TimestampAdd,
            exp.TimestampSub,
            exp.DatetimeAdd,
            exp.DatetimeSub,
        ),
        Expressions.date_add_function,
    ),
    **dict.fromkeys(
        (exp.DateDiff, exp.TimestampDiff, exp.DatetimeDiff), Expressions.date_diff
    ),
    exp.TimeStrToTime: Expressions.time_str_to_time,
    **dict.fromkeys(
        (exp.DateTrunc, exp.TimestampTrunc, exp.DatetimeTrunc), Expressions.date_trunc
    ),
    exp.Extract: Expressions.extract,
    exp.Abs: Expressions.absolute,
    exp.Date: Expressions.date,
    exp.TsOrDsToDate: Expressions.date,
    **dict.fromkeys(
        (exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentTime), Expressions.current
    ),
}


# ---- the common built-ins (§3.2, §5) ---------------------------------------------------


def _concat(a: str, b: str) -> str:
    return a + b


def _concat_encoded(solver: Solver[Any], a: Any, b: Any) -> Any:
    return solver.concat([a, b])


def _length(s: str) -> int:
    return len(s)


def _length_encoded(solver: Solver[Any], s: Any) -> Any:
    return solver.length(s)


def _strpos(s: str, t: str) -> int:
    """The 1-based position of the first `t` in `s`, `0` when there is none; `1` for
    an empty `t`."""
    return s.find(t) + 1


def _strpos_encoded(solver: Solver[Any], s: Any, t: Any) -> Any:
    return solver.add(solver.index_of(s, t), solver.literal(1, Kind.INT))


# The concatenation of two strings (§5).
CONCAT = BuiltinFunction(
    Function(("concat",), (STRING, STRING), STRING), _concat, _concat_encoded
)

# The built-ins every dialect read so far means alike, named for their meaning: `||`,
# the number of characters, and the position of a substring (§5).
BUILTINS: dict[Key, Entry] = {
    exp.DPipe: Builtin(CONCAT, casting="safe"),
    exp.Length: Builtin(
        BuiltinFunction(Function(("length",), (STRING,), INT), _length, _length_encoded)
    ),
    exp.StrPosition: Builtin(
        BuiltinFunction(
            Function(("strpos",), (STRING, STRING), INT), _strpos, _strpos_encoded
        )
    ),
}


def substring(meaning: Callable[[Term, Term, Term | None], Term]) -> Translation:
    """The translation of `SUBSTRING(s FROM start [FOR n])`, `SUBSTR(s, start [, n])`
    and `MID`: `meaning` of the string operand, the start and the count, which a
    dialect gives by its positions (§4.4, §5, §6.8)."""

    def translate(
        expressions: Expressions, node: exp.Substring, expected: ScalarSort | None
    ) -> Term:
        length = node.args.get("length")
        return meaning(
            expressions.text_operand(node.this),
            expressions.translate(node.args["start"], INT),
            None if length is None else expressions.translate(length, INT),
        )

    return translate


def reads(cls: type[exp.Expr]) -> frozenset[str]:
    """The settings of a call of `cls` its rewrite reads (§3.2.1): whether a
    difference of dates counts the unit boundaries crossed, and whether its result
    is a big integer, which an integer of no width does not tell apart."""
    if issubclass(cls, exp.DateDiff | exp.TimestampDiff | exp.DatetimeDiff):
        return frozenset({"date_part_boundary", "big_int"})
    return frozenset()


class Dialect:
    """PostgreSQL's reading of SQL, and the methods a dialect overrides: each the one
    place a rule of design/dialects.md is applied. Stateless: one instance per sqlglot
    dialect read."""

    # The sqlglot dialect class a subclass reads; its key in the table of dialects.
    reads: ClassVar[type[SqlglotDialect] | None] = None
    # Whether `LIKE` ignores the case of ASCII letters (§4.4).
    like_fold: ClassVar[bool] = False
    # Whether Booleans are integers: a condition read as a number is `1` or `0`, a
    # number read as a condition `n <> 0` (§2, §4.3).
    numeric_booleans: ClassVar[bool] = False
    # Whether a foreign key may reference any columns, not only a key (§2, §6.6).
    keyless_references: ClassVar[bool] = False
    # Whether HAVING in a query that neither groups nor aggregates filters its rows,
    # as MySQL's does, rather than making them one group (§6.6).
    having_filters: ClassVar[bool] = False
    # Whether `/` of exact numbers divides exactly, as MySQL's does, rather than
    # dividing integers as integers (§2, §6.5).
    exact_division: ClassVar[bool] = False
    # Whether a scalar subquery over several rows yields its first row, as SQLite's
    # does, rather than failing (§2; design/uexpr.md §5.4).
    scalar_first_row: ClassVar[bool] = False
    # Whether a value of another sort where an integer is required, as `ROUND`'s
    # digits, is read as the dialect's `CAST(… AS INTEGER)` reads it, as SQLite's and
    # MySQL's are, rather than rejected (§3).
    integer_arguments_cast: ClassVar[bool] = False
    # The functions it gives a meaning (§3.1, §3.2, §5); every other is
    # uninterpreted.
    functions: ClassVar[Mapping[Key, Entry]] = {
        **{cls: Rewrite(translate, reads(cls)) for cls, translate in REWRITES.items()},
        **BUILTINS,
    }
    # How sqlglot types its expressions, where the dialect types them otherwise than
    # sqlglot's dialect; None for sqlglot's own.
    expression_metadata: ClassVar[ExprMetadataType | None] = None
    # The built-ins that are no function of their arguments (§3; `uexpr.md` §5.9).
    volatile: ClassVar[tuple[type[exp.Func], ...]] = (exp.Rand, exp.Randn, exp.Uuid)

    def __init__(self, sqlglot: DialectType) -> None:
        # Whether division by zero is NULL, as sqlglot's dialect states (§2).
        self.safe_division: bool = SqlglotDialect.get_or_raise(sqlglot).SAFE_DIVISION

    @property
    def builtins(self) -> tuple[BuiltinFunction, ...]:
        """The meanings of its built-ins, once each, which the schema it reads holds
        (§3.2)."""
        found = (e.function for e in self.functions.values() if isinstance(e, Builtin))
        return tuple(dict.fromkeys(found))

    def printed(
        self, term: Term, operand: Callable[[Term], exp.Expr]
    ) -> exp.Expr | None:
        """The dialect's own SQL for `term`, of a class whose meaning the printer's
        rule does not state in it, its operands printed by `operand`; None where the
        rule holds (design/coverage.md §3.3)."""
        return None

    def resolve(self, statement: exp.Expr, schema: MappingSchema) -> exp.Expr:
        """`statement` with the names the dialect reads otherwise than sqlglot's
        `qualify` resolved, before it qualifies them: as it is."""
        return statement

    def numeral_sort(self, text: str) -> ScalarSort:
        """The sort of a numeral (design/uexpr.md §9): `Int` for digits, `Decimal(p, s)`
        with the precision and scale it is written with for a decimal fraction, `Float`
        for one with an exponent."""
        if _INTEGER.fullmatch(text):
            return INT
        fraction = _FRACTION.fullmatch(text)
        if fraction is None:
            return FLOAT
        whole, digits = fraction.group(1).lstrip("0"), fraction.group(2)
        return DecimalSort(max(len(whole) + len(digits), 1), len(digits))

    def literal(self, text: str, expected: ScalarSort) -> Term:
        """An untyped string literal where a value of `expected`, not a string, is
        expected: text where a condition is and Booleans are integers, which has no
        Boolean to read it as (§2); else read by the sort's input function, not cast
        from a string; one it does not read, or whose value depends on the session's
        zone, is a cast."""
        if self.numeric_booleans and isinstance(expected, BoolSort):
            return Const(text, STRING)
        value = read(text, expected)
        if value is None:
            return cast(Const(text, STRING), expected)
        return Const(value, expected)

    def moment(self, term: Term) -> Term | None:
        """The moment a date function reads from `term`: a date or moment as it is, a
        string literal `'now'` the statement's moment and any other read as a
        timestamp; None for any other value."""
        match term:
            case Const(value=str(text)) if text.strip().lower() == "now":
                return Now()
            case Const(value=str(text)):
                return self.literal(text, TIMESTAMP)
        if isinstance(term.sort, DateSort | TimestampSort | TimestampTZSort):
            return term
        return None

    def condition(self, term: Term) -> Term:
        """`term` read as a condition: text the dialect holds as the double it spells,
        `NumericPrefix(s, Float) <> 0` (§4.5, §6.2); a number `n <> 0` where Booleans
        are integers (§2); else as it is."""
        text = self.held_text(term)
        if text is not None:
            return as_condition(NumericPrefix(text, FLOAT))
        if self.numeric_booleans and isinstance(term.sort, NumericSort):
            return as_condition(term)
        return term

    def compare(
        self, cls: type[Compare3], a: exp.Expr, left: Term, b: exp.Expr, right: Term
    ) -> Term | None:
        """The comparison `cls` of `left` and `right`, translated from `a` and `b`,
        where the dialect decides it: a condition compared with a number as `1` or
        `0` where Booleans are integers (§2); None where the IR's own does."""
        if not self.numeric_booleans:
            return None
        if left.sort == BOOL and isinstance(right.sort, NumericSort):
            return cls(*unify(as_number(left), right))
        if right.sort == BOOL and isinstance(left.sort, NumericSort):
            return cls(*unify(left, as_number(right)))
        return None

    def operands(self, node: exp.Binary, left: Term, right: Term) -> tuple[Term, Term]:
        """The operands of the arithmetic `node`: a condition as `1` or `0` where
        Booleans are integers; of a `/` where it divides exactly, exact numbers as
        `Decimal` (§2); else as they are."""
        left, right = self._numeric(left), self._numeric(right)
        if (
            self.exact_division
            and isinstance(node, exp.Div)
            and _exact(left)
            and _exact(right)
        ):
            return cast(left, DECIMAL), cast(right, DECIMAL)
        return left, right

    def arithmetic(self, node: exp.Binary, term: Arithmetic) -> Term:
        """The arithmetic `term`, translated from `node`: a division or a modulo by
        zero NULL where the dialect makes it so (`SAFE_DIVISION`, §2), `CASE WHEN b =
        0 THEN NULL ELSE a / b END`; else as it is, a partial operation (`uexpr.md`
        §5.4)."""
        match term:
            case Div(right=right) | Mod(right=right) if self.safe_division:
                sort, result = right.sort, term.sort
                assert isinstance(sort, ScalarSort) and isinstance(result, ScalarSort)
                zero = read("0", sort)
                assert zero is not None
                return Case(((EQ3(right, Const(zero, sort)), Null(result)),), term)
        return term

    def aggregand(self, term: Term, kind: type[Aggregate]) -> Term:
        """The value an aggregate of `kind` reads: a condition summed or averaged as
        `1` or `0` where Booleans are integers (§2); else as it is."""
        return self._numeric(term) if kind in (Sum, Avg) else term

    def aggregated(self, node: exp.Expr, term: Term) -> Term:
        """The value of the aggregate or window call `node`, whose result is `term`:
        as it is."""
        return term

    def materializes(self, node: exp.Expr) -> bool:
        """Whether the system stores the rows of the derived table or CTE `node`
        before the query reading it does: never, here."""
        return False

    def stored(self, node: exp.Expr, term: Term) -> Term:
        """The value `term` of the output column `node` as the system stores it, in
        the outcome or in a table it materializes: as it is."""
        return term

    def cast_target(self, to: exp.DataType) -> ScalarSort:
        """The sort a `CAST` to `to` gives: the type's sort, as a column of it has."""
        return sort_of(to)

    def cast_operand(self, value: Term, target: ScalarSort) -> Term:
        """The operand of a cast to a number `target`: a condition as `1` or `0` where
        Booleans are integers (§2); text the dialect holds as its longest prefix that
        is an integer or a double, `NumericPrefix` at the target, and unsupported for
        a decimal target (§4.5, §6.3). Else as it is."""
        if not isinstance(target, NumericSort):
            return value
        value = self._numeric(value)
        text = self.held_text(value)
        if text is None:
            return value
        if not isinstance(target, IntSort | FloatSort):
            raise UnsupportedError(
                Feature.EXPRESSION, f"a cast to {target!r} of text: {value}"
            )
        return NumericPrefix(text, target)

    def integer(self, term: Term, node: exp.Expr) -> Term:
        """`term`, the argument `node`, where an integer is required: as it is where it
        is one; else read as the dialect's `CAST(… AS INTEGER)` reads it where
        `integer_arguments_cast`, and unsupported elsewhere (§3)."""
        if term.sort == INT:
            return term
        if not self.integer_arguments_cast:
            raise UnsupportedError(
                Feature.COERCION, f"an integer argument of {term.sort!r}: {node.sql()}"
            )
        return cast(self.cast_operand(term, INT), INT)

    def _numeric(self, term: Term) -> Term:
        """`term` where a number is read: a condition as `1` or `0` where Booleans are
        integers (§2); else as it is."""
        if self.numeric_booleans and term.sort == BOOL:
            return as_number(term)
        return term

    def text(self, term: Term) -> Term:
        """A string operand: as it is."""
        return term

    def held_text(self, term: Term) -> Term | None:
        """The text the dialect holds `term` as, which it reads as a number where one
        is expected (§4.5, §6.3); None for a value it holds otherwise, here every
        value."""
        return None


def _exact(term: Term) -> bool:
    """Whether `term` is an exact number: an integer or a decimal."""
    return isinstance(term.sort, IntSort | DecimalSort)


# ---- Booleans as integers (§2, §4.3) ---------------------------------------------------


def as_number(cond: Term) -> Term:
    """A condition read as a number: `1`, `0` or NULL."""
    return Case(((cond, Const(1, INT)), (Not3(cond), Const(0, INT))), Null(INT))


def as_condition(number: Term) -> Term:
    """A number read as a condition: TRUE where it is not `0`."""
    sort = number.sort
    assert isinstance(sort, NumericSort)
    zero = read("0", sort)
    assert zero is not None
    return NEQ3(number, Const(zero, sort))
