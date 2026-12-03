"""Scalar and boolean SQL expressions to IR terms (design/uexpr.md §9), and the term
builders the translators share.

Shared by query translation and DDL CHECK constraints: the caller's `Context`
supplies what an expression refers to besides its own operators.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from parseval.ir.binding import abstract, apply, fresh
from parseval.ir.sorts import (
    BOOL,
    DATE,
    INT,
    STRING,
    TIME,
    TIMESTAMP,
    FnSort,
    NumericSort,
    ScalarSort,
    StringSort,
    TupleSort,
    same_family,
)
from parseval.ir.specs import Function
from parseval.ir.structure import columns, disjunction
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    NEQ3,
    Add,
    Aggregate,
    And3,
    Attr,
    Case,
    Compare3,
    Const,
    DateAdd,
    DateDiff,
    DatePart,
    DateTrunc,
    Div,
    Exists,
    Extract,
    Format,
    FVar,
    Indicator,
    IsNull,
    Like,
    Mod,
    Mul,
    Neg,
    Not3,
    Now,
    Null,
    NullSafeEQ,
    Or3,
    Round,
    Scalar,
    Sigma,
    Sub,
    Term,
    TimeUnit,
    Trunc,
    TryCast,
    Tuple,
    UAdd,
    UMul,
    UninterpretedFunc,
)
from parseval.ir.terms.scalar import Arithmetic
from parseval.ir.terms.strings import format_problem
from parseval.ir.terms.temporal import MICROSECONDS
from parseval.ir.values import read
from parseval.sql.canonical import COMPARISONS, INTERVAL_PART
from parseval.sql.catalog import (
    arguments,
    covered,
    declared_name,
    key,
    settings,
    uninterpreted,
)
from parseval.sql.coercion import (
    cast,
    common,
    common_sort,
    fold,
    scalar,
    unify,
)
from parseval.sql.errors import Feature, QueryError, UnsupportedError

if TYPE_CHECKING:
    from parseval.sql.dialects import Dialect

# ---- term builders ------------------------------------------------------------------
# One term stands for itself, so a builder of one makes no n-ary node; these do not
# flatten or drop units, which is normalization's work.


def product(factors: Sequence[Term]) -> Term:
    """`f₁ · f₂ · …`, or the one factor."""
    return factors[0] if len(factors) == 1 else UMul(tuple(factors))


def plus(terms: Sequence[Term]) -> Term:
    """`t₁ + t₂ + …`, or the one term."""
    return terms[0] if len(terms) == 1 else UAdd(tuple(terms))


def sigma(variables: Sequence[FVar], body: Term) -> Term:
    """`Σ_x₁ Σ_x₂ … body`."""
    for variable in reversed(variables):
        body = Sigma(abstract(variable, body))
    return body


# ---- expressions --------------------------------------------------------------------


class Context:
    """What an expression may refer to besides its own operators: columns,
    subqueries, the aggregates and window functions of its query, and user-defined
    functions. Each place in a statement supports what it allows by overriding these;
    anything else is unsupported (design/uexpr.md §9)."""

    def column(self, node: exp.Column) -> Term:
        raise UnsupportedError(Feature.EXPRESSION, f"column: {node.sql()}")

    def subquery(self, node: exp.Expr) -> Term:
        """The bag of a subquery: a `Lam`, or an `OrderBy`/`Limit` term."""
        raise UnsupportedError(Feature.EXPRESSION, f"subquery: {node.sql()}")

    def first_row(self, node: exp.Expr) -> Term:
        """The bag of a subquery's first row: the subquery under `LIMIT 1`, its
        `ORDER BY` kept (design/dialects.md §2)."""
        raise UnsupportedError(Feature.EXPRESSION, f"subquery: {node.sql()}")

    def aggregate(self, node: exp.Expr) -> Term:
        """An aggregate or GROUPING call of the query."""
        raise UnsupportedError(
            Feature.AGGREGATE,
            f"aggregate outside SELECT, HAVING or ORDER BY: {node.sql()}",
        )

    def window(self, node: exp.Window, expressions: Expressions) -> Term:
        """A window function call of the query; `expressions` translate its parts."""
        raise UnsupportedError(
            Feature.WINDOW, f"window function outside SELECT or ORDER BY: {node.sql()}"
        )

    def functions(self, qualifier: tuple[str, ...], name: str) -> tuple[Function, ...]:
        """The overloads of a user-defined function, given its normalized qualifier
        and its name as written (design/uexpr.md §5.8)."""
        return ()


_COMPARISONS: dict[type[exp.Expr], type[Compare3]] = dict(
    zip(COMPARISONS, (EQ3, NEQ3, LT3, LTE3, GT3, GTE3), strict=True)
)
_ARITHMETIC: dict[type[exp.Expr], type[Arithmetic]] = {
    exp.Add: Add,
    exp.Sub: Sub,
    exp.Mul: Mul,
    exp.Div: Div,
    exp.Mod: Mod,
}

_MICROS = TimeUnit.MICROSECOND
# A unit, by its canonical name (`canonical.unit_name`), as a canonical unit with a
# multiplier (design/uexpr.md §4.7).
_SHIFT_UNITS: dict[str, tuple[TimeUnit, int]] = {
    "YEAR": (TimeUnit.MONTH, 12),
    "QUARTER": (TimeUnit.MONTH, 3),
    "MONTH": (TimeUnit.MONTH, 1),
    "WEEK": (TimeUnit.DAY, 7),
    "DAY": (TimeUnit.DAY, 1),
    **{
        unit.name: (_MICROS, MICROSECONDS[unit])
        for unit in (
            TimeUnit.HOUR,
            TimeUnit.MINUTE,
            TimeUnit.SECOND,
            TimeUnit.MILLISECOND,
            TimeUnit.MICROSECOND,
        )
    },
}
# The date parts whose canonical name is not the field's.
_PARTS = {"DAYOFWEEK": DatePart.DOW, "DAYOFYEAR": DatePart.DOY}
# A date function without a unit counts days, as sqlglot reads one.
_NO_UNIT = "DAY"

# x op ALL (Q) is NOT (x op' ANY (Q)), with op' the negation of op.
_NEGATED: dict[type[Compare3], type[Compare3]] = {
    EQ3: NEQ3,
    NEQ3: EQ3,
    LT3: GTE3,
    GTE3: LT3,
    LTE3: GT3,
    GT3: LTE3,
}


def untyped(node: exp.Expr) -> bool:
    """NULL and string literals take their sort from the context, as PostgreSQL's
    `unknown`-typed literals do."""
    return isinstance(node, exp.Null) or (
        isinstance(node, exp.Literal) and node.is_string
    )


def _unit_name(node: exp.Expr | None) -> str:
    """The canonical name of a unit (`canonical.unit_name`), `_NO_UNIT` for none."""
    if node is None:
        return _NO_UNIT
    if not isinstance(node, exp.Var):
        raise UnsupportedError(Feature.EXPRESSION, f"interval unit {node.sql()}")
    return node.name.upper()


def _known_unit(node: exp.Expr | None) -> str | None:
    """The name of a function's unit, `_NO_UNIT` for none; None for a unit that is
    no name, which the function's entry does not state (design/dialects.md §3.2.1)."""
    if node is not None and not isinstance(node, exp.Var):
        return None
    return _unit_name(node)


def _shift_unit(name: str) -> tuple[TimeUnit, int]:
    if name not in _SHIFT_UNITS:
        raise UnsupportedError(Feature.EXPRESSION, f"interval unit {name}")
    return _SHIFT_UNITS[name]


def _scale(amount: Term, factor: int) -> Term:
    return amount if factor == 1 else fold(Mul(amount, Const(factor, INT)))


def _negate(term: Term) -> Term:
    return fold(Neg(term))


def _number(text: str, sort: ScalarSort) -> Const:
    """A numeral as a constant of `sort`, the dialect's sort of it, read by that
    sort's input function (`values.read`)."""
    value = read(text, sort)
    if value is None:
        raise UnsupportedError(Feature.EXPRESSION, f"numeral {text} beyond {sort!r}")
    return Const(value, sort)


def _flatten(node: exp.Expr, kind: type[exp.Expr]) -> Iterator[exp.Expr]:
    node = node.unnest()
    if isinstance(node, kind):
        yield from _flatten(node.this, kind)
        yield from _flatten(node.expression, kind)
    else:
        yield node


class Expressions:
    """Translates scalar and boolean expressions; its `Context` supplies the columns,
    subqueries, aggregates, window functions and user-defined functions they
    refer to."""

    def __init__(self, context: Context, dialect: Dialect) -> None:
        self.context = context
        self.dialect = dialect

    def translate(self, node: exp.Expr, expected: ScalarSort | None = None) -> Term:
        """Translate `node`. `expected` is the sort an untyped literal takes."""
        return self._dispatch(node, expected)

    @functools.singledispatchmethod
    def _dispatch(self, node: exp.Expr, expected: ScalarSort | None) -> Term:
        """The handler of the most specific class of `node` (`_HANDLERS`): an
        aggregate goes to the query's context, and any other function the IR gives no
        meaning of its own is uninterpreted (design/uexpr.md §5.9)."""
        raise UnsupportedError(
            Feature.EXPRESSION, f"{type(node).__name__}: {node.sql()}"
        )

    def condition(self, node: exp.Expr) -> Term:
        term = self.dialect.condition(self.translate(node, BOOL))
        if term.sort != BOOL:
            # SQLite and MySQL read a value of another type as a truth value.
            raise UnsupportedError(
                Feature.COERCION, f"a condition of {term.sort!r}: {node.sql()}"
            )
        return term

    # ---- operands ----------------------------------------------------------

    def _pair(self, a: exp.Expr, b: exp.Expr) -> tuple[Term, Term]:
        """Translate two operands; an untyped one takes the sort of the other."""
        if isinstance(a, exp.Tuple) and isinstance(b, exp.Tuple):
            if len(a.expressions) != len(b.expressions):
                raise QueryError(f"cannot compare {a.sql()} with {b.sql()}")
            pairs = [self._pair(x, y) for x, y in zip(a.expressions, b.expressions)]
            return Tuple(tuple(x for x, _ in pairs)), Tuple(tuple(y for _, y in pairs))
        if untyped(a) and not untyped(b):
            right = self.translate(b)
            return self.translate(a, scalar(right)), right
        left = self.translate(a)
        return left, self.translate(b, scalar(left) if untyped(b) else None)

    def _compare(self, cls: type[Compare3], a: exp.Expr, b: exp.Expr) -> Term:
        left, right = self._pair(a, b)
        found = self.dialect.compare(cls, a, left, b, right)
        if found is not None:
            return found
        return cls(*unify(left, right))

    def _alternatives(
        self, nodes: list[exp.Expr], expected: ScalarSort | None
    ) -> list[Term]:
        """Translate CASE branches or COALESCE arguments to a common family."""
        typed = {
            i: self.translate(node) for i, node in enumerate(nodes) if not untyped(node)
        }
        target = (
            common_sort([scalar(term) for term in typed.values()])
            if typed
            else expected or STRING
        )
        terms = [
            typed[i] if i in typed else self.translate(node, target)
            for i, node in enumerate(nodes)
        ]
        return common(terms)

    # ---- handlers ----------------------------------------------------------

    def _column_ref(self, node: exp.Column, expected: ScalarSort | None) -> Term:
        return self.context.column(node)

    def _paren(self, node: exp.Paren, expected: ScalarSort | None) -> Term:
        return self.translate(node.this, expected)

    def _literal(self, node: exp.Literal, expected: ScalarSort | None) -> Term:
        if not node.is_string:
            return _number(node.name, self.dialect.numeral_sort(node.name))
        if expected is None or isinstance(expected, StringSort):
            return Const(node.name, STRING)
        return self.dialect.literal(node.name, expected)

    def _boolean(self, node: exp.Boolean, expected: ScalarSort | None) -> Term:
        return Const(bool(node.this), BOOL)

    def _null(self, node: exp.Null, expected: ScalarSort | None) -> Term:
        return Null(expected or STRING)

    def _tuple(self, node: exp.Tuple, expected: ScalarSort | None) -> Term:
        return Tuple(tuple(self.translate(item) for item in node.expressions))

    def _comparison(self, node: exp.Binary, expected: ScalarSort | None) -> Term:
        cls = _COMPARISONS[type(node)]
        quantified = node.expression
        if isinstance(quantified, exp.Any):
            return self._any(cls, node.this, quantified.this)
        if isinstance(quantified, exp.All):
            return Not3(self._any(_NEGATED[cls], node.this, quantified.this))
        return self._compare(cls, node.this, quantified)

    def _any(self, cls: type[Compare3], left: exp.Expr, query: exp.Expr) -> Term:
        """`left op ANY (query)`: TRUE if some comparison is TRUE, UNKNOWN if none is
        TRUE but some is UNKNOWN, else FALSE (design/uexpr.md §5.5)."""
        bag = self.context.subquery(query)
        assert isinstance(bag.sort, FnSort) and isinstance(bag.sort.param, TupleSort)
        row = fresh(bag.sort.param, "u")
        # A row of several columns is compared as the tuple of its columns, so that
        # each column is cast to the family of its partner.
        element: Term = (
            Attr(row, 0) if len(bag.sort.param.columns) == 1 else Tuple(columns(row))
        )
        expected = (
            element.sort
            if isinstance(element.sort, ScalarSort) and untyped(left)
            else None
        )
        comparison = cls(*unify(self.translate(left, expected), element))
        member = apply(bag, row)

        def some(test: Term) -> Term:
            return Exists(abstract(row, product([member, Indicator(test)])))

        unknown = Case(((some(IsNull(comparison)), Null(BOOL)),), Const(False, BOOL))
        return Or3((some(comparison), unknown))

    def _exists(self, node: exp.Exists, expected: ScalarSort | None) -> Term:
        return Exists(self.context.subquery(node.this))

    def _aggregate(self, node: exp.Expr, expected: ScalarSort | None) -> Term:
        return self.dialect.aggregated(node, self.context.aggregate(node))

    def _window(self, node: exp.Window, expected: ScalarSort | None) -> Term:
        return self.dialect.aggregated(node, self.context.window(node, self))

    def _scalar_subquery(self, node: exp.Subquery, expected: ScalarSort | None) -> Term:
        """A scalar subquery; where the dialect yields its first row, as SQLite,
        `Scalar` of that row, never a failing one (design/dialects.md §2, design/uexpr.md
        §5.4). One of more columns is no query in any dialect."""
        width = len(node.this.selects)
        if width != 1:
            raise QueryError(f"a scalar subquery of {width} columns: {node.sql()}")
        if self.dialect.scalar_first_row:
            return Scalar(self.context.first_row(node.this))
        return Scalar(self.context.subquery(node.this))

    def _connector(self, node: exp.Connector, expected: ScalarSort | None) -> Term:
        args = tuple(self.condition(part) for part in _flatten(node, type(node)))
        return And3(args) if isinstance(node, exp.And) else Or3(args)

    def _not(self, node: exp.Not, expected: ScalarSort | None) -> Term:
        return Not3(self.condition(node.this))

    def _is(self, node: exp.Is, expected: ScalarSort | None) -> Term:
        target = node.expression
        if isinstance(target, exp.Null):
            result: Term = IsNull(self.translate(node.this))
        elif isinstance(target, exp.Boolean):
            result = NullSafeEQ(
                self.condition(node.this), Const(bool(target.this), BOOL)
            )
        else:
            raise UnsupportedError(Feature.EXPRESSION, f"IS {target.sql()}")
        return Not3(result) if node.args.get("negate") else result

    def _null_safe(self, node: exp.Binary, expected: ScalarSort | None) -> Term:
        result = NullSafeEQ(*unify(*self._pair(node.this, node.expression)))
        return Not3(result) if isinstance(node, exp.NullSafeNEQ) else result

    def _between(self, node: exp.Between, expected: ScalarSort | None) -> Term:
        low = self._compare(GTE3, node.this, node.args["low"])
        high = self._compare(LTE3, node.this, node.args["high"])
        return And3((low, high))

    def _in(self, node: exp.In, expected: ScalarSort | None) -> Term:
        query = node.args.get("query")
        if query is not None:
            return self._any(EQ3, node.this, query)
        if node.args.get("unnest") or node.args.get("field"):
            raise UnsupportedError(Feature.EXPRESSION, f"IN: {node.sql()}")
        return disjunction(
            [self._compare(EQ3, node.this, item) for item in node.expressions]
        )

    def _arithmetic(self, node: exp.Binary, expected: ScalarSort | None) -> Term:
        a, b = node.this, node.expression
        if isinstance(node, (exp.Add, exp.Sub)):
            negate = isinstance(node, exp.Sub)
            if isinstance(b, exp.Interval):
                return self._shift(self.translate(a, TIMESTAMP), b, negate)
            if isinstance(a, exp.Interval) and not negate:
                return self._shift(self.translate(b, TIMESTAMP), a, False)
        left, right = self.dialect.operands(node, *self._pair(a, b))
        if (
            left.sort == DATE
            and right.sort == INT
            and isinstance(node, (exp.Add, exp.Sub))
        ):
            amount = _negate(right) if isinstance(node, exp.Sub) else right
            return DateAdd(left, amount, TimeUnit.DAY)
        if left.sort == INT and right.sort == DATE and isinstance(node, exp.Add):
            return DateAdd(right, left, TimeUnit.DAY)
        if left.sort == DATE and right.sort == DATE and isinstance(node, exp.Sub):
            return DateDiff(left, right, TimeUnit.DAY)
        return self.dialect.arithmetic(
            node, _ARITHMETIC[type(node)](*unify(left, right))
        )

    def stored(self, node: exp.Expr, expected: ScalarSort | None = None) -> Term:
        """`node`'s value as the system stores it in a table it materializes
        (design/dialects.md §6.5)."""
        return self.dialect.stored(node, self.translate(node, expected))

    def aggregand(self, term: Term, kind: type[Aggregate]) -> Term:
        """The value an aggregate of `kind` reads, as the dialect reads it
        (design/dialects.md §4.3)."""
        return self.dialect.aggregand(term, kind)

    def _neg(self, node: exp.Neg, expected: ScalarSort | None) -> Term:
        return _negate(self.translate(node.this))

    def _case(self, node: exp.Case, expected: ScalarSort | None) -> Term:
        operand = node.this
        branches = node.args["ifs"]
        conditions = [
            self.condition(branch.this)
            if operand is None
            else self._compare(EQ3, operand, branch.this)
            for branch in branches
        ]
        default = node.args.get("default")
        values = self._alternatives(
            [branch.args["true"] for branch in branches]
            + ([default] if default else []),
            expected,
        )
        otherwise = values.pop() if default else Null(scalar(values[0]))
        return Case(tuple(zip(conditions, values)), otherwise)

    def conditional(self, node: exp.If, expected: ScalarSort | None) -> Term:
        otherwise = node.args.get("false")
        values = self._alternatives(
            [node.args["true"]] + ([otherwise] if otherwise else []), expected
        )
        default = values[1] if otherwise else Null(scalar(values[0]))
        return Case(((self.condition(node.this), values[0]),), default)

    def coalesce(self, node: exp.Coalesce, expected: ScalarSort | None) -> Term:
        values = self._alternatives([node.this, *node.expressions], expected)
        if len(values) == 1:
            return values[0]
        return Case(
            tuple((Not3(IsNull(value)), value) for value in values[:-1]), values[-1]
        )

    def nullif(self, node: exp.Nullif, expected: ScalarSort | None) -> Term:
        left, right = unify(*self._pair(node.this, node.expression))
        return Case(((EQ3(left, right), Null(scalar(left))),), left)

    def _cast(self, node: exp.Cast, expected: ScalarSort | None) -> Term:
        target = self.dialect.cast_target(node.to)
        if isinstance(node, exp.TryCast):
            # Not read by the input function of `target`, whose failure is an error:
            # a string literal stays a string, whose failed TRY_CAST is NULL.
            return cast(self.translate(node.this), target, TryCast)
        value = self.dialect.cast_operand(self.translate(node.this, target), target)
        return cast(value, target)

    def rounding(
        self, node: exp.Round | exp.Trunc, expected: ScalarSort | None
    ) -> Term:
        digits_node = node.args.get("decimals")
        digits = (
            self.dialect.integer(self.translate(digits_node, INT), digits_node)
            if digits_node is not None
            else Const(0, INT)
        )
        cls = Round if isinstance(node, exp.Round) else Trunc
        return cls(self.translate(node.this), digits)

    def _function(self, node: exp.Expr, expected: ScalarSort | None) -> Term:
        """A function call (design/dialects.md §3): a volatile one unsupported; one an
        entry of the dialect's catalog covers, a rewrite's terms or a built-in's call;
        else a function of the schema (`_declared`)."""
        if isinstance(node, self.dialect.volatile):
            raise UnsupportedError(Feature.VOLATILE_FUNCTION, node.sql())
        entry = self.dialect.functions.get(key(node))
        found = None if entry is None else covered(self, entry, node, expected)
        if found is not None:
            return found
        return self._declared(node, ())

    def _dot(self, node: exp.Dot, expected: ScalarSort | None) -> Term:
        """A schema-qualified call `s.f(…)`: a function of the schema (`_declared`)."""
        call = node.expression
        if not isinstance(call, exp.Func):
            raise UnsupportedError(Feature.EXPRESSION, node.sql())
        qualifier = tuple(part.name for part in node.this.find_all(exp.Identifier))
        return self._declared(call, qualifier)

    def _declared(self, node: exp.Expr, qualifier: tuple[str, ...]) -> Term:
        """The call `node` of the one function the schema declares by its name
        (`declared_name`) that its arguments match (`called`), an `UninterpretedFunc`
        named for it (design/uexpr.md §5.8, design/dialects.md §3.2.1, §3.4); a call
        with settings no declaration reads is none. Else a function sqlglot knows,
        unqualified, is uninterpreted (§3.3); any other is unsupported, since
        sqlglot gives it no sort."""
        overloads = (
            ()
            if settings(node)
            else self.context.functions(qualifier, declared_name(node))
        )
        found = self.called(arguments(node), overloads, False)
        if found is not None:
            function, args = found
            return UninterpretedFunc(".".join(function.name), args, function.result)
        if qualifier or isinstance(node, exp.Anonymous):
            raise UnsupportedError(Feature.UNKNOWN_FUNCTION, node.sql())
        return uninterpreted(self, node)

    def called(
        self, nodes: Sequence[exp.Expr], functions: Sequence[Function], implicit: bool
    ) -> tuple[Function, tuple[Term, ...]] | None:
        """The one function among `functions` whose signature the arguments `nodes`
        match, with them read at its parameters' sorts (`parameter`), cast there when
        the call casts `implicit`ly; None when none or several match (design/dialects.md
        §3.2.1)."""
        found: list[tuple[Function, tuple[Term, ...]]] = []
        for function in functions:
            if len(function.params) != len(nodes):
                continue
            args = [
                self.parameter(node, sort, implicit)
                for node, sort in zip(nodes, function.params, strict=True)
            ]
            if all(arg is not None for arg in args):
                found.append((function, tuple(a for a in args if a is not None)))
        return found[0] if len(found) == 1 else None

    # ---- temporal ----------------------------------------------------------

    def _shift(self, arg: Term, interval: exp.Interval, negate: bool) -> Term:
        for amount, unit in self._interval(interval):
            arg = self._date_add(arg, amount, unit, negate)
        return arg

    def _interval(self, node: exp.Interval) -> list[tuple[Term, str]]:
        unit = node.args.get("unit")
        if unit is not None:
            return [(self.translate(node.this, INT), _unit_name(unit))]
        text = node.this
        if not (isinstance(text, exp.Literal) and text.is_string):
            raise UnsupportedError(Feature.EXPRESSION, f"interval {node.sql()}")
        parts = INTERVAL_PART.findall(text.name)
        if not parts or INTERVAL_PART.sub("", text.name):
            raise UnsupportedError(Feature.EXPRESSION, f"interval {node.sql()}")
        return [(Const(int(amount), INT), name.upper()) for amount, name in parts]

    def _date_add(self, arg: Term, amount: Term, unit_name: str, negate: bool) -> Term:
        unit, factor = _shift_unit(unit_name)
        if arg.sort == DATE and unit is _MICROS:
            arg = cast(arg, TIMESTAMP)
        amount = _scale(amount, factor)
        return DateAdd(arg, _negate(amount) if negate else amount, unit)

    def date_add_function(
        self, node: exp.Func, expected: ScalarSort | None
    ) -> Term | None:
        negate = isinstance(node, (exp.DateSub, exp.TimestampSub, exp.DatetimeSub))
        amount_node = node.expression
        if isinstance(amount_node, exp.Interval):
            return self._shift(
                self.translate(node.this, TIMESTAMP), amount_node, negate
            )
        unit = _known_unit(node.args.get("unit"))
        if unit is None or unit not in _SHIFT_UNITS:
            return None
        arg = self.translate(node.this, TIMESTAMP)
        return self._date_add(arg, self.translate(amount_node, INT), unit, negate)

    def date_diff(self, node: exp.Func, expected: ScalarSort | None) -> Term | None:
        name = _known_unit(node.args.get("unit"))
        if name is None or name not in _SHIFT_UNITS:
            return None
        left, right = unify(*self._pair(node.this, node.expression))
        unit, factor = _shift_unit(name)
        if unit is _MICROS and left.sort == DATE:
            left, right = cast(left, TIMESTAMP), cast(right, TIMESTAMP)
        if node.args.get("date_part_boundary"):
            # The unit boundaries crossed: the elapsed units between the values
            # truncated to the unit (design/uexpr.md §5.7).
            left, right = (
                DateTrunc(left, TimeUnit[name]),
                DateTrunc(right, TimeUnit[name]),
            )
        diff = DateDiff(left, right, unit)
        return diff if factor == 1 else Div(diff, Const(factor, INT))

    def time_str_to_time(
        self, node: exp.TimeStrToTime, expected: ScalarSort | None
    ) -> Term:
        return cast(self.translate(node.this, TIMESTAMP), TIMESTAMP)

    def date_trunc(self, node: exp.Func, expected: ScalarSort | None) -> Term | None:
        name = _known_unit(node.args.get("unit"))
        if name is None or name not in TimeUnit.__members__:
            return None
        moment = self.read_moment(node.this)
        return None if moment is None else DateTrunc(moment, TimeUnit[name])

    def extract(self, node: exp.Extract, expected: ScalarSort | None) -> Term | None:
        name = node.this.name.upper()
        part = _PARTS.get(name) or DatePart.__members__.get(name)
        if part is None:
            return None
        moment = self.read_moment(node.expression)
        return None if moment is None else Extract(moment, part)

    def read_moment(self, node: exp.Expr) -> Term | None:
        """A date or moment a date function reads, as the dialect reads it
        (design/dialects.md §4.1, §4.5); None for a value it reads as no moment."""
        if isinstance(node, exp.TsOrDsToTimestamp | exp.TsOrDsToDate):
            node = node.this
        literal = node.unnest()
        if isinstance(literal, exp.Literal) and literal.is_string:
            return self.dialect.moment(Const(literal.name, STRING))
        return self.dialect.moment(self.translate(node, TIMESTAMP))

    def ts_or_ds(self, node: exp.Expr, expected: ScalarSort | None) -> Term | None:
        return self.read_moment(node)

    def time_to_str(
        self, node: exp.TimeToStr, expected: ScalarSort | None
    ) -> Term | None:
        """`strftime(format, d)`: `Format` of a constant format whose directives
        `Format` has, of a date or moment (design/uexpr.md §5.10)."""
        text = node.args.get("format")
        if not (isinstance(text, exp.Literal) and text.is_string):
            return None
        if format_problem(text.name) is not None:
            return None
        moment = self.read_moment(node.this)
        return None if moment is None else Format(moment, text.name)

    def _like(self, node: exp.Binary, expected: ScalarSort | None) -> Term:
        """`LIKE` and `ILIKE`; a dialect's `LIKE` may ignore the case of ASCII letters
        (design/dialects.md §4.4)."""
        arg, pattern = self.text_operand(node.this), self.text_operand(node.expression)
        found = Like(
            arg, pattern, isinstance(node, exp.ILike) or self.dialect.like_fold
        )
        return Not3(found) if node.args.get("negate") else found

    def _escape(self, node: exp.Escape, expected: ScalarSort | None) -> Term:
        raise UnsupportedError(Feature.EXPRESSION, f"LIKE … ESCAPE: {node.sql()}")

    def text_operand(self, node: exp.Expr) -> Term:
        """A string operand, as the dialect reads it (design/dialects.md §4.4)."""
        return self.dialect.text(self.translate(node, STRING))

    def parameter(
        self, node: exp.Expr, sort: ScalarSort, implicit: bool
    ) -> Term | None:
        """An argument at its parameter's `sort` (design/dialects.md §3.2.1): an untyped
        literal taking it, a string as the dialect reads a string operand; cast to
        `sort` when the call casts `implicit`ly; None when it is of another family."""
        if isinstance(sort, StringSort):
            term = self.text_operand(node)
        else:
            term = self.translate(node, sort)
        if implicit and not same_family(term.sort, sort):
            assert isinstance(term.sort, ScalarSort)
            term = cast(term, sort)
        return term if same_family(term.sort, sort) else None

    def absolute(self, node: exp.Abs, expected: ScalarSort | None) -> Term | None:
        """`ABS(x)`: `CASE WHEN x < 0 THEN -x ELSE x END` of a number (design/dialects.md
        §3.1)."""
        x = self.translate(node.this, expected)
        sort = x.sort
        if not isinstance(sort, NumericSort):
            return None
        zero = read("0", sort)
        assert zero is not None
        return Case(((LT3(x, Const(zero, sort)), _negate(x)),), x)

    def date(
        self, node: exp.Date | exp.TsOrDsToDate, expected: ScalarSort | None
    ) -> Term | None:
        """`DATE(d)`: the date of the moment `d`, as a date function reads it
        (design/dialects.md §3.1); None with modifiers, a zone or a format, or over
        another value (§3.2.1)."""
        if any(node.args.get(k) for k in ("expressions", "zone", "format")):
            return None
        found = self.read_moment(node.this)
        return None if found is None else cast(found, DATE)

    def current(self, node: exp.Func, expected: ScalarSort | None) -> Term:
        if isinstance(node, exp.CurrentTimestamp):
            return Now()
        return cast(Now(), DATE if isinstance(node, exp.CurrentDate) else TIME)


_Handler = Callable[[Expressions, Any, "ScalarSort | None"], Term]
_HANDLERS: dict[type[exp.Expr], _Handler] = {
    exp.Column: Expressions._column_ref,
    exp.Paren: Expressions._paren,
    exp.Literal: Expressions._literal,
    exp.Boolean: Expressions._boolean,
    exp.Null: Expressions._null,
    exp.Tuple: Expressions._tuple,
    **dict.fromkeys(_COMPARISONS, Expressions._comparison),
    exp.And: Expressions._connector,
    exp.Or: Expressions._connector,
    exp.Not: Expressions._not,
    exp.Is: Expressions._is,
    exp.NullSafeEQ: Expressions._null_safe,
    exp.NullSafeNEQ: Expressions._null_safe,
    exp.Between: Expressions._between,
    exp.In: Expressions._in,
    exp.Exists: Expressions._exists,
    exp.Subquery: Expressions._scalar_subquery,
    **dict.fromkeys(
        (exp.Filter, exp.Grouping, exp.WithinGroup),
        Expressions._aggregate,
    ),
    exp.Window: Expressions._window,
    **dict.fromkeys(_ARITHMETIC, Expressions._arithmetic),
    exp.Neg: Expressions._neg,
    exp.Case: Expressions._case,
    exp.Cast: Expressions._cast,
    exp.TryCast: Expressions._cast,
    exp.Dot: Expressions._dot,
    exp.AggFunc: Expressions._aggregate,
    # Every other function, and `||`, which sqlglot models as an operator: the
    # dialect's catalog (design/dialects.md §3).
    exp.Func: Expressions._function,
    exp.DPipe: Expressions._function,
    **dict.fromkeys((exp.Like, exp.ILike), Expressions._like),
    exp.Escape: Expressions._escape,
}  # fmt: skip

_dispatch: functools.singledispatchmethod[Term] = vars(Expressions)["_dispatch"]
for _class, _handler in _HANDLERS.items():
    _dispatch.register(_class, _handler)
