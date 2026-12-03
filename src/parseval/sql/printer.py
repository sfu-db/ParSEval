"""`printer`: IR terms as sqlglot trees that hold their meaning in a dialect
(design/coverage.md §3). A branch's context is its probe, `SELECT EXISTS (…)` (§3.1); a
summand is a `SELECT` whose binders are its tables, derived tables and definitions,
and a U term is read as its truth, its count or its rows, one rule per class each
(§3.2); a scalar is one rule per class, after the dialect's own for a class it means
otherwise (§3.3); a value is a literal, as the dump writes its rows. A class with no
SQL of its meaning in the dialect raises `Unprobed` (§3.4)."""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from fractions import Fraction
from functools import reduce
from itertools import count

from sqlglot import exp
from sqlglot.errors import ErrorLevel
from sqlglot.errors import UnsupportedError as Unwritten

from parseval.ir.binding import dangling, instantiate, rename, shift, substitute
from parseval.ir.eval import Value
from parseval.ir.sorts import DateSort, FnSort, Sort, TupleSort
from parseval.ir.specs import Schema, Table
from parseval.ir.structure import (
    addends,
    binds,
    bound_value,
    column_pairs,
    factors,
    is_bag,
    nary,
    outer_equality,
    shared_row_functions,
    sigmas,
    under_sigmas,
    zero_one,
)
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
    App,
    Attr,
    Avg,
    BVar,
    Case,
    Cast,
    Const,
    Count,
    DateAdd,
    DateDiff,
    DateTrunc,
    Desc,
    Div,
    Exists,
    Extract,
    Format,
    FVar,
    Indicator,
    IsNull,
    Lam,
    Like,
    Limit,
    Max,
    Min,
    Mod,
    Mul,
    Nat,
    Neg,
    Not3,
    Now,
    Null,
    NullSafeEQ,
    NumericPrefix,
    Or3,
    OrderBy,
    ReadMoment,
    Rel,
    Round,
    Scalar,
    Sigma,
    Squash,
    Sub,
    Substr,
    Sum,
    Term,
    TieBreak,
    Trunc,
    TryCast,
    Tuple,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UninterpretedFunc,
    UNot,
)
from parseval.ir.values import written
from parseval.sql.catalog import Builtin
from parseval.sql.datatypes import sql_type
from parseval.sql.dialects import dialect_of
from parseval.sql.errors import Unprobed


class _Row:
    """A row of a base table a summand ranges over (§3.2): its table, alias and
    columns, and the functions of it read so far, each a column of the table's
    `WITH`. One summand's state."""

    def __init__(self, table: Table, alias: str) -> None:
        self.table = table
        self.alias = alias
        self.columns = tuple(
            exp.column(c.name, table=alias, quoted=True) for c in table.columns
        )
        self.functions: dict[Lam, str] = {}

    def read(self, function: Lam) -> exp.Expr:
        """The column that holds `function` of the row."""
        name = self.functions.setdefault(function, f"_f{len(self.functions)}")
        return exp.column(name, table=self.alias, quoted=True)


class _Carried:
    """A row of a join's keyed rows (§3.2), by the columns they carry, those the
    aggregates over the join read; reading another is an error."""

    def __init__(self, columns: dict[int, exp.Expr]) -> None:
        self.columns = columns

    def __getitem__(self, index: int) -> exp.Expr:
        return self.columns[index]


# What a de Bruijn index stands for, innermost first: a row of a base table, a row by
# its columns or by those carried, or a value. None for a binder of a summand not
# bound yet, which nothing reads.
_Entry = _Row | _Carried | tuple[exp.Expr, ...] | exp.Expr | None
_Env = tuple[_Entry, ...]

_COMPARISONS: dict[type[Term], type[exp.Binary]] = {
    EQ3: exp.EQ,
    NEQ3: exp.NEQ,
    LT3: exp.LT,
    LTE3: exp.LTE,
    GT3: exp.GT,
    GTE3: exp.GTE,
}
_ARITHMETIC: dict[type[Term], type[exp.Binary]] = {
    Add: exp.Add,
    Sub: exp.Sub,
    Mul: exp.Mul,
    Mod: exp.Mod,
}
_AGGREGATES: dict[type[Aggregate], type[exp.Func]] = {
    Count: exp.Count,
    Sum: exp.Sum,
    Avg: exp.Avg,
    Min: exp.Min,
    Max: exp.Max,
}
# The trees an operand needs no parentheses around.
_ATOMS = (
    exp.Column,
    exp.Literal,
    exp.Null,
    exp.Boolean,
    exp.Paren,
    exp.Func,
    exp.Subquery,
    exp.Tuple,
    exp.Exists,
)


class Probes:
    """The probes of one query's branches on a database of `schema` (§3.1): the
    closed bags its contexts read written once for all of them (§3.2). One query's
    state."""

    def __init__(self, schema: Schema) -> None:
        self._printer = _Printer(schema)

    def probe(self, condition: Term) -> str:
        """`SELECT EXISTS (…)` in the schema's dialect: whether the closed U term
        `condition`, a branch's context, is positive, with a `WITH` for each closed
        bag it reads. `Unprobed` where a term has no SQL of its meaning there
        (§3.4)."""
        printer = self._printer
        printer.functions = shared_row_functions(condition)
        printer.carried = _carried(condition)
        read: set[str] = set()
        printer.reads.append(read)
        try:
            found = exp.select(printer.truth(condition, (), two_valued=True))
        finally:
            printer.reads.pop()
        main = printer.written(found)
        named = printer.needed(read)
        if not named:
            return main
        bodies = ", ".join(f"{name} AS ({printer.bodies[name]})" for name in named)
        return f"WITH {bodies} {main}"


def sql_literal(value: Value) -> exp.Expr:
    """A value as a SQL literal, as the dump writes it and as a system is asked a
    function's value (design/api.md §6): a decimal written exactly, a date with four
    digits of year, a moment with its zone."""
    match value:
        case Fraction():
            digits = written(value)
            if digits is None:
                return exp.Div(
                    this=exp.Literal.number(value.numerator),
                    expression=exp.Literal.number(value.denominator),
                )
            return exp.Literal.number(digits)
        case datetime() if value.tzinfo is not None:
            text = value.astimezone(UTC).isoformat(sep=" ")
            return exp.cast(exp.Literal.string(text), exp.DataType.Type.TIMESTAMPTZ)
        case datetime():
            pass
        case date():
            # sqlglot writes a date by `strftime`, whose `%Y` does not pad a year
            # before 1000 on every platform: SQLite reads no `'400-03-01'`.
            return exp.DateStrToDate(this=exp.Literal.string(value.isoformat()))
    return exp.convert(value)


@dataclass(frozen=True, slots=True)
class _Summand:
    """A summand read as a `SELECT` (§3.2): its `FROM` items, the factors its binders
    leave to read, and what every index stands for under its binders."""

    tables: tuple[exp.Expr | _Row, ...]
    rest: tuple[Term, ...]
    env: _Env
    # The conditions its bindings add: a keyed bag met at its keys (`_binding`).
    conditions: tuple[exp.Expr, ...] = ()


class _Printer:
    """The SQL of one query's probes: the schema's tables, its dialect, the aliases
    given so far, and the closed bags written so far. One query's state."""

    def __init__(self, schema: Schema) -> None:
        self.schema = schema
        # The closed bags written so far, each once, by their names, with the text
        # of their rows and the names they read; the names read by each write in
        # progress, innermost last.
        self.names: dict[Hashable, str] = {}
        self.bodies: dict[str, str] = {}
        # The scalars of one row the probe in progress reads at many places, each
        # with its function of the row (`shared_row_functions`); and the columns
        # its aggregates read of each join (`_carried`).
        self.functions: dict[Term, Lam] = {}
        self.carried: dict[Hashable, frozenset[_Read]] = {}
        self._reads: dict[str, frozenset[str]] = {}
        self.reads: list[set[str]] = []
        self.dialect = dialect_of(schema.dialect or None)
        self._aliases = count()
        # The built-ins of the dialect's catalog by the name of their calls' terms,
        # each with the sqlglot class or the name it is called by (§3.3).
        self._builtins = {
            entry.function.name: key
            for key, entry in self.dialect.functions.items()
            if isinstance(entry, Builtin)
        }

    def _alias(self) -> str:
        return f"x{next(self._aliases)}"

    # ---- summands -------------------------------------------------------------------

    def summand(
        self, sorts: Sequence[Sort], found: Sequence[Term], env: _Env
    ) -> _Summand:
        """`Σ_x f₁·…·fₖ` over `sorts`, outermost first, as a `SELECT` (§3.2): each
        binder ranges over what a factor that binds it (`binds`) gives it, a table
        atom first. A binder no factor binds is no SQL."""
        n = len(sorts)
        entries: dict[int, _Entry] = {}
        tables: list[exp.Expr | _Row] = []
        rest = list(_factors(found))
        for f in list(rest):
            match f:
                case Rel(table=name, arg=BVar(index=i)) if i < n and i not in entries:
                    row = _Row(self.schema.table(name), self._alias())
                    tables.append(row)
                    entries[i] = row
                    rest.remove(f)
        conditions: list[exp.Expr] = []
        while len(entries) < n:
            bound = self._binding(rest, sorts, entries, env)
            if bound is None:
                raise Unprobed("Σ", "a binder no factor binds")
            f, i, entry, table, read, met = bound
            entries[i] = entry
            if table is not None:
                tables.append(table)
            conditions += met
            if not read:
                rest.remove(f)
        under = _under(n, entries, env)
        return _Summand(tuple(tables), tuple(rest), under, tuple(conditions))

    def _binding(
        self,
        rest: Sequence[Term],
        sorts: Sequence[Sort],
        entries: dict[int, _Entry],
        env: _Env,
    ) -> tuple[Term, int, _Entry, exp.Expr | None, bool, list[exp.Expr]] | None:
        """A factor of `rest` that binds a binder not bound yet, from those bound, the
        binder, what it stands for, the derived table it ranges over, whether the
        factor is still read, and the conditions the binding adds: a definition its
        value, first, as it needs no table; a bag applied to it the bag's rows; a
        difference, `a ∸ b` or `min(a, b)`, the distinct rows of its side `a` that
        binds it, where it is still read; any other factor `f` the rows of `λx. f`.
        A bag that reads the summand's other binders is no table beside them, which
        SQL reads only by `LATERAL`: read through equalities alone, it is its closed
        keyed bag met at its keys (§3.2); read otherwise, it has no SQL. None when no
        factor binds."""
        n = len(sorts)
        under = _under(n, entries, env)
        free = [
            (f, i)
            for f in rest
            for i in range(n)
            if i not in entries and binds(f, i) and _ready(f, n, entries, i)
        ]
        for f, i in free:
            value = bound_value(f, i)
            if value is not None:
                return f, i, self.entry(value, under), None, False, []
        for f, i in free:
            sort = sorts[n - 1 - i]
            read = False
            match f:
                case App(fn=bag):
                    pass
                case UMonus(left=side) | UMin(left=side) if binds(side, i):
                    bag, read = Lam(sort, Squash(_lifted(side, i))), True
                case UMin(right=side):
                    bag, read = Lam(sort, Squash(_lifted(side, i))), True
                case _:
                    bag = Lam(sort, _lifted(f, i))
            if not any(j < n for j in dangling(bag)):
                source, columns = self._bag_rows(bag, under)
                entry = columns if isinstance(sort, TupleSort) else columns[0]
                return f, i, entry, source, read, []
            keyed = (
                _keyed((sort,), addends(bag.body), value=True)
                if isinstance(bag, Lam)
                else None
            )
            if keyed is None:
                raise Unprobed(
                    "Σ", "a binder a bag binds that reads its join otherwise"
                )
            rows, keys = keyed
            source, columns = self._bag_rows(rows, under)
            held = columns[len(keys) :]
            entry = held if isinstance(sort, TupleSort) else held[0]
            return f, i, entry, source, read, self._met(columns, keys, under)
        return None

    def entry(self, value: Term, env: _Env) -> _Entry:
        """What a binder defined as `value` stands for: a row's columns or a value."""
        if isinstance(value.sort, TupleSort):
            return self.row(value, env)
        return self.scalar(value, env)

    def _select(
        self,
        summand: _Summand,
        projections: Sequence[exp.Expr],
        conditions: Sequence[exp.Expr],
    ) -> exp.Select:
        query = exp.Select(expressions=list(projections))
        # A row's table is fixed once the select is written: the functions of the
        # row it read are then known.
        tables = [self._from(t) for t in summand.tables]
        if tables:
            query = query.from_(tables[0], copy=False)
            for table in tables[1:]:
                query = query.join(table, join_type="CROSS", copy=False)
        if conditions:
            query = query.where(*conditions, copy=False)
        return query

    # ---- U terms: truth, count, rows -------------------------------------------------

    def truth(self, u: Term, env: _Env, two_valued: bool) -> exp.Expr:
        """Whether the U term `u` is positive: a condition TRUE exactly then, never
        UNKNOWN where `two_valued`, as beneath a `NOT` (§3.2)."""
        match u:
            case Indicator(cond=cond):
                found = self.condition(cond, env)
                if two_valued:
                    return exp.Is(this=_paren(found), expression=exp.true())
                return found
            case Squash(arg=arg):
                return self.truth(arg, env, two_valued)
            case UNot(arg=arg):
                return exp.Not(this=_paren(self.truth(arg, env, True)))
            case UMul(args=args):
                return _all([self.truth(a, env, two_valued) for a in args])
            case UMin(left=left, right=right):
                return _all([self.truth(a, env, two_valued) for a in (left, right)])
            case UAdd(args=args):
                return _any([self.truth(a, env, two_valued) for a in args])
            case UMonus(left=left, right=right):
                return exp.GT(
                    this=_paren(self.count(left, env)),
                    expression=_paren(self.count(right, env)),
                )
            case Nat(value=value):
                return exp.true() if value > 0 else exp.false()
            case Sigma(bag=Lam()):
                sorts, body = sigmas(u)
                keyed = _keyed(sorts, addends(body), value=False)
                if keyed is not None:
                    return exp.Exists(this=self._lookup(*keyed, env, _ones))
                return _any(
                    [exp.Exists(this=self.exists(sorts, a, env)) for a in addends(body)]
                )
            case Sigma(bag=bag):
                return exp.Exists(this=self.rows(bag, env))
            case Rel(table=name, arg=arg):
                source, columns = self._table_rows(name)
                return exp.Exists(this=self._members(source, columns, arg, env, _ones))
            case App(fn=Lam() as lam, arg=arg):
                return self.truth(instantiate(lam, arg), env, two_valued)
            case App(fn=bag, arg=arg):
                source, columns = self._bag_rows(bag, env)
                return exp.Exists(this=self._members(source, columns, arg, env, _ones))
        raise TypeError(f"not a U term: {u}")

    def exists(self, sorts: Sequence[Sort], addend: Term, env: _Env) -> exp.Select:
        """`SELECT 1 FROM … WHERE …` of one summand: its bindings that make every
        factor positive."""
        summand = self.summand(sorts, factors(addend), env)
        conditions = [
            *summand.conditions,
            *(self.truth(f, summand.env, False) for f in summand.rest),
        ]
        return self._select(summand, [exp.Literal.number(1)], conditions)

    def count(self, u: Term, env: _Env) -> exp.Expr:
        """The value of the U term `u`, an integer (§3.2)."""
        match u:
            case Nat(value=value):
                return exp.Literal.number(value)
            case Indicator() | Squash() | UNot():
                return _case([(self.truth(u, env, False), _number(1))], _number(0))
            case UMul(args=args):
                return reduce(_times, [self.count(a, env) for a in args])
            case UAdd(args=args):
                return reduce(_plus, [self.count(a, env) for a in args])
            case UMonus(left=left, right=right):
                a, b = self.count(left, env), self.count(right, env)
                more = exp.GT(this=_paren(a), expression=_paren(b))
                less = exp.Sub(this=_paren(a.copy()), expression=_paren(b.copy()))
                return _case([(more, less)], _number(0))
            case UMin(left=left, right=right):
                a, b = self.count(left, env), self.count(right, env)
                fewer = exp.LT(this=_paren(a), expression=_paren(b))
                return _case([(fewer, a.copy())], b.copy())
            case Sigma(bag=Lam()):
                sorts, body = sigmas(u)
                keyed = _keyed(sorts, addends(body), value=False)
                if keyed is not None:
                    return exp.Subquery(this=self._lookup(*keyed, env, _counts))
                counts = [self.counted(sorts, a, env) for a in addends(body)]
                return reduce(_plus, counts) if counts else _number(0)
            case Sigma(bag=bag):
                source, _ = self._bag_rows(bag, env)
                return exp.Subquery(this=exp.select(_counts(())).from_(source))
            case Rel(table=name, arg=arg):
                source, columns = self._table_rows(name)
                found = self._members(source, columns, arg, env, _counts)
                return exp.Subquery(this=found)
            case App(fn=Lam() as lam, arg=arg):
                return self.count(instantiate(lam, arg), env)
            case App(fn=bag, arg=arg):
                source, columns = self._bag_rows(bag, env)
                found = self._members(source, columns, arg, env, _counts)
                return exp.Subquery(this=found)
        raise TypeError(f"not a U term: {u}")

    def counted(self, sorts: Sequence[Sort], addend: Term, env: _Env) -> exp.Expr:
        """`Σ_x f₁·…·fₖ` as a number: its bindings' count, or the sum of the product
        of the factors that are not 0/1 over them."""
        summand = self.summand(sorts, factors(addend), env)
        conditions = [
            *summand.conditions,
            *(self.truth(f, summand.env, False) for f in summand.rest if zero_one(f)),
        ]
        weights = [self.count(f, summand.env) for f in summand.rest if not zero_one(f)]
        if weights:
            total = exp.Sum(this=reduce(_times, weights))
            projection: exp.Expr = exp.Coalesce(this=total, expressions=[_number(0)])
        else:
            projection = _counts(())
        return exp.Subquery(this=self._select(summand, [projection], conditions))

    def rows(self, bag: Term, env: _Env) -> exp.Query:
        """The rows of `bag`, each as often as its multiplicity, its columns `c0`,
        `c1`, … (§3.2): a closed bag's by its name."""
        if dangling(bag):
            return self.written_rows(bag, env)
        return exp.select(exp.Star()).from_(exp.to_table(self._name(bag)))

    def _name(self, bag: Term) -> str:
        """The name of the closed `bag`, its rows written once, at its first read:
        whether it stands at many places of the context or the binding rule builds
        it, a bag read again is read by its name."""
        return self._named(bag, lambda: self.written_rows(bag, ()))

    def _from(self, table: exp.Expr | _Row) -> exp.Expr:
        """A `FROM` item: a base table, or the `WITH` of it with the functions of
        its row read, by its name (§3.2)."""
        if not isinstance(table, _Row):
            return table
        if not table.functions:
            return _table(table.table, table.alias)
        functions = tuple(table.functions.items())
        key = (table.table.name, functions)
        name = self._named(key, lambda: self._computed(table.table, functions))
        return exp.to_table(name).as_(table.alias)

    def _computed(
        self, table: Table, functions: Sequence[tuple[Lam, str]]
    ) -> exp.Query:
        """`SELECT t.*, f AS _f0, … FROM table AS t`: the table's rows, each with the
        `functions` of it, computed once per row."""
        row = _Row(table, self._alias())
        star = exp.Column(this=exp.Star(), table=exp.to_identifier(row.alias))
        computed = [
            exp.alias_(self.scalar(f.body, (row.columns,)), name, quoted=True)
            for f, name in functions
        ]
        return exp.select(star, *computed).from_(_table(table, row.alias))

    def _named(self, key: Hashable, write: Callable[[], exp.Query]) -> str:
        """The name of the closed rows `key` stands for, written once by `write`, at
        their first read; a `WITH` of every probe that reads them."""
        name = self.names.get(key)
        if name is None:
            read: set[str] = set()
            self.reads.append(read)
            try:
                body = self.written(write())
            finally:
                self.reads.pop()
            name = self.names[key] = self._fresh()
            self.bodies[name] = body
            self._reads[name] = frozenset(read)
        if self.reads:
            self.reads[-1].add(name)
        return name

    def _fresh(self) -> str:
        """A name for a `WITH`, `b1`, `b2`, …, none a table's of the schema, which
        the `WITH` would hide in the probe."""
        taken = {t.name[-1].lower() for t in self.schema.tables}
        name = f"b{len(self.names) + 1}"
        while name in taken or name in self.bodies:
            name = f"_{name}"
        return name

    def needed(self, read: set[str]) -> list[str]:
        """The names `read` reads and those they read in turn, each after those it
        reads, as a `WITH` lists them."""
        found: set[str] = set()
        pending = list(read)
        while pending:
            name = pending.pop()
            if name not in found:
                found.add(name)
                pending.extend(self._reads[name])
        return [name for name in self.bodies if name in found]

    def written(self, tree: exp.Expr) -> str:
        """`tree` written in the dialect; `Unprobed` where sqlglot writes a node of it
        in no form the dialect has."""
        try:
            return tree.sql(self.schema.dialect, unsupported_level=ErrorLevel.RAISE)
        except Unwritten as unwritten:
            raise Unprobed(type(tree).__name__, str(unwritten)) from unwritten

    def written_rows(self, bag: Term, env: _Env) -> exp.Query:
        """The rows of `bag`, written out."""
        match bag:
            case Lam(param=param, body=Squash(arg=inner)):
                return self._elements(param, inner, env, distinct=True)
            case Lam(param=param, body=body):
                return self._elements(param, body, env, distinct=False)
            case OrderBy(bag=inner, keys=keys, visible=visible):
                alias = self._alias()
                row = _columns(alias, _width(inner))
                shown = [exp.alias_(row[j].copy(), f"c{j}") for j in range(visible)]
                query = exp.select(*shown).from_(_derived(self.rows(inner, env), alias))
                order: list[exp.Expr] = []
                for key in keys:
                    if not isinstance(key.key, Lam):
                        raise TypeError(f"not a sort key: {key.key}")
                    value = self.scalar(key.key.body, (row, *env))
                    null = exp.Is(this=_paren(value.copy()), expression=exp.Null())
                    first, last = (_number(0), _number(1))
                    places = (first, last) if key.nulls_first else (last, first)
                    order.append(
                        exp.Ordered(this=_case([(null, places[0])], places[1]))
                    )
                    order.append(
                        exp.Ordered(
                            this=value,
                            desc=isinstance(key, Desc),
                            nulls_first=key.nulls_first,
                        )
                    )
                return query.order_by(*order, copy=False)
            case Limit(bag=inner, count=n, offset=k):
                found = self.rows(inner, env)
                # A query limited already is limited again outside it: one LIMIT
                # in place of the other would drop the first.
                limited = isinstance(found, exp.Select) and (
                    found.args.get("limit") or found.args.get("offset")
                )
                if not isinstance(found, exp.Select) or limited:
                    alias = self._alias()
                    width = _width(inner)
                    found = exp.select(
                        *(
                            exp.alias_(c, f"c{j}")
                            for j, c in enumerate(_columns(alias, width))
                        )
                    ).from_(_derived(found, alias))
                found = found.limit(self.scalar(n, env), copy=False)
                if not (isinstance(k, Const) and k.value == 0):
                    found = found.offset(self.scalar(k, env), copy=False)
                return found
        raise TypeError(f"not a bag: {bag}")

    def _elements(
        self, param: Sort, body: Term, env: _Env, distinct: bool
    ) -> exp.Query:
        """The rows of `λt. body`, each summand a `SELECT` of what `t` stands for
        under its binders, joined by `UNION ALL`; or `UNION` where `distinct`, where
        only whether a row is there matters, not how often."""
        selects: list[exp.Select] = []
        for addend in addends(body):
            binders, product = sigmas(addend)
            summand = self.summand((param, *binders), factors(product), env)
            # A distinct row is there where its multiplicity is positive, which any
            # factor's truth states.
            weighted = [f for f in summand.rest if not (distinct or zero_one(f))]
            if weighted:
                raise Unprobed(
                    type(weighted[0]).__name__, "a row whose multiplicity is not 0 or 1"
                )
            element = summand.env[len(binders)]
            items = (
                (element,) if isinstance(element, exp.Expr) else _columns_of(element)
            )
            shown = [exp.alias_(e.copy(), f"c{j}") for j, e in enumerate(items)]
            conditions = [
                *summand.conditions,
                *(self.truth(f, summand.env, False) for f in summand.rest),
            ]
            selects.append(self._select(summand, shown, conditions))
        if not selects:
            width = len(param.columns) if isinstance(param, TupleSort) else 1
            none = [exp.alias_(exp.Null(), f"c{j}") for j in range(width)]
            return exp.select(*none).where(exp.false())
        if len(selects) == 1:
            return selects[0].distinct() if distinct else selects[0]
        found: exp.Query = selects[0]
        for select in selects[1:]:
            found = exp.union(found, select, distinct=distinct, copy=False)
        return found

    def _members(
        self,
        source: exp.Expr,
        columns: tuple[exp.Expr, ...],
        arg: Term,
        env: _Env,
        projection: Callable[[tuple[exp.Expr, ...]], exp.Expr],
    ) -> exp.Select:
        """`projection` of the `columns` over the rows of `source` equal to the row or
        value `arg` by `≡`."""
        items = (
            self.row(arg, env)
            if isinstance(arg.sort, TupleSort)
            else (self.scalar(arg, env),)
        )
        equal = [
            exp.NullSafeEQ(this=column, expression=_paren(item))
            for column, item in zip(columns, items, strict=True)
        ]
        found = exp.select(projection(columns)).from_(source)
        return found.where(*equal, copy=False)

    def _table_rows(
        self, name: tuple[str, ...]
    ) -> tuple[exp.Expr, tuple[exp.Expr, ...]]:
        """The base table `name` as a `FROM` item, and its columns."""
        alias = self._alias()
        table = self.schema.table(name)
        columns = tuple(
            exp.column(c.name, table=alias, quoted=True) for c in table.columns
        )
        return _table(table, alias), columns

    def _bag_rows(self, bag: Term, env: _Env) -> tuple[exp.Expr, tuple[exp.Expr, ...]]:
        """The rows of `bag` as a `FROM` item, a closed bag by its name, and its
        columns."""
        alias = self._alias()
        columns = _columns(alias, _width(bag))
        if dangling(bag):
            return _derived(self.written_rows(bag, env), alias), columns
        return exp.to_table(self._name(bag)).as_(alias), columns

    # ---- scalars -------------------------------------------------------------------

    def row(self, t: Term, env: _Env) -> tuple[exp.Expr, ...]:
        """The columns of the row `t`."""
        match t:
            case BVar(index=index):
                return tuple(c.copy() for c in _columns_of(env[index]))
            case Tuple(items=items):
                return tuple(self.scalar(item, env) for item in items)
        raise TypeError(f"not a row: {t}")

    def condition(self, cond: Term, env: _Env) -> exp.Expr:
        """The condition `cond` where only whether it is TRUE is read, a factor's
        `[φ]`: `≡` as `=` where a side is never NULL, since the two differ only where
        both are, and no less where conditions are joined by `AND` and `OR`, which
        are TRUE alike whether a part is FALSE or UNKNOWN (§3.3). PostgreSQL uses no
        index for `IS NOT DISTINCT FROM`. A condition that is a computed column is
        read as one."""
        if cond in self.functions:
            return self.scalar(cond, env)
        match cond:
            case NullSafeEQ(left=left, right=right) if not isinstance(
                left.sort, TupleSort
            ) and (self.never_null(left, env) or self.never_null(right, env)):
                return exp.EQ(
                    this=self.operand(left, env), expression=self.operand(right, env)
                )
            case And3(args=args):
                return _all([self.condition(a, env) for a in args])
            case Or3(args=args):
                return _any([self.condition(a, env) for a in args])
        return self.scalar(cond, env)

    def never_null(self, t: Term, env: _Env) -> bool:
        """Whether `t` is never NULL by the schema: a constant, or a column declared
        `NOT NULL` of a base table the summand ranges over."""
        match t:
            case Const():
                return True
            case Attr(row=BVar(index=i), index=c):
                entry = env[i]
                return isinstance(entry, _Row) and not entry.table.columns[c].nullable
        return False

    def operand(self, t: Term, env: _Env) -> exp.Expr:
        """`t` as an operand of a comparison: a row as a row value, `(a, b)`."""
        if isinstance(t.sort, TupleSort):
            return exp.Tuple(expressions=list(self.row(t, env)))
        return _paren(self.scalar(t, env))

    def scalar(self, t: Term, env: _Env) -> exp.Expr:
        """The value `t` as a sqlglot tree of its meaning: the dialect's own for a
        class it means otherwise, else the class's rule (§3.3)."""
        function = self.functions.get(t)
        if function is not None:
            (index,) = dangling(t)
            entry = env[index]
            if isinstance(entry, _Row):
                return entry.read(function)
        own = self.dialect.printed(t, lambda s: self.scalar(s, env))
        if own is not None:
            return own
        match t:
            case BVar(index=index):
                found = env[index]
                assert isinstance(found, exp.Expr), f"not a value: {t}"
                return found.copy()
            case Attr(row=BVar(index=i), index=index):
                entry = env[i]
                if isinstance(entry, _Carried):
                    return entry[index].copy()
                return _columns_of(entry)[index].copy()
            case Attr(row=row, index=index):
                return self.row(row, env)[index]
            case Const(value=value):
                return sql_literal(value)
            case Null():
                return exp.Null()
            case EQ3() | NEQ3() | LT3() | LTE3() | GT3() | GTE3():
                return _COMPARISONS[type(t)](
                    this=self.operand(t.left, env),
                    expression=self.operand(t.right, env),
                )
            case And3(args=args):
                return _all([self.scalar(a, env) for a in args])
            case Or3(args=args):
                return _any([self.scalar(a, env) for a in args])
            case Not3(arg=arg):
                return exp.Not(this=_paren(self.scalar(arg, env)))
            case IsNull(arg=arg):
                return exp.Is(this=_paren(self.scalar(arg, env)), expression=exp.Null())
            case NullSafeEQ(left=left, right=right) if isinstance(left.sort, TupleSort):
                pairs = zip(self.row(left, env), self.row(right, env), strict=True)
                return _all(
                    [
                        exp.NullSafeEQ(this=_paren(a), expression=_paren(b))
                        for a, b in pairs
                    ]
                )
            case NullSafeEQ(left=left, right=right):
                return exp.NullSafeEQ(
                    this=self.operand(left, env), expression=self.operand(right, env)
                )
            case Exists(bag=bag):
                return exp.Exists(this=self.rows(bag, env))
            case Like(arg=arg, pattern=pattern, fold=fold):
                operands = {
                    "this": self.operand(arg, env),
                    "expression": self.operand(pattern, env),
                }
                if fold == self.dialect.like_fold:
                    return exp.Like(**operands)
                if fold:
                    return exp.ILike(**operands)
                raise Unprobed("Like", "a LIKE that tells case apart where it folds")
            case Case(branches=branches, default=default):
                return exp.Case(
                    ifs=[
                        exp.If(this=self.scalar(c, env), true=self.scalar(v, env))
                        for c, v in branches
                    ],
                    default=self.scalar(default, env),
                )
            case Scalar(bag=Lam(body=body)) if (one := _one_value(body)) is not None:
                return self.scalar(one, env)
            case Scalar(bag=bag):
                return exp.Subquery(this=self.rows(bag, env))
            case Aggregate(bag=bag):
                return self.aggregate(t, bag, env)
            case UninterpretedFunc():
                return self.call(t, env)
            case Cast(arg=arg, sort=sort):
                return exp.Cast(
                    this=self.scalar(arg, env), to=exp.DataType.build(sql_type(sort))
                )
            case TryCast():
                raise Unprobed("TryCast", "no dialect's cast gives NULL where it fails")
            case Add() | Sub() | Mul() | Mod():
                return _ARITHMETIC[type(t)](
                    this=self.operand(t.left, env),
                    expression=self.operand(t.right, env),
                )
            case Div(left=left, right=right):
                return exp.Div(
                    this=self.operand(left, env),
                    expression=self.operand(right, env),
                    typed=True,
                    safe=False,
                )
            case Neg(arg=arg):
                return exp.Neg(this=self.operand(arg, env))
            case Round(arg=arg, digits=digits):
                return exp.Round(
                    this=self.scalar(arg, env), decimals=self.scalar(digits, env)
                )
            case Trunc(arg=arg, digits=digits):
                return exp.Trunc(
                    this=self.scalar(arg, env), decimals=self.scalar(digits, env)
                )
            case Substr(arg=arg, start=start, length=length):
                return exp.Substring(
                    this=self.scalar(arg, env),
                    start=self.scalar(start, env),
                    length=None if length is None else self.scalar(length, env),
                )
            case Format(arg=arg, format=text):
                return exp.TimeToStr(
                    this=self.scalar(arg, env), format=exp.Literal.string(text)
                )
            case NumericPrefix():
                raise Unprobed(
                    "NumericPrefix", "no text read as a number by its prefix"
                )
            case ReadMoment():
                raise Unprobed("ReadMoment", "no text read as a moment as SQLite does")
            case DateAdd(arg=arg, amount=amount, unit=unit):
                return exp.DateAdd(
                    this=self.scalar(arg, env),
                    expression=self.scalar(amount, env),
                    unit=exp.Var(this=unit.name),
                )
            case DateDiff(left=left, right=right, unit=unit):
                return exp.TimestampDiff(
                    this=self.scalar(left, env),
                    expression=self.scalar(right, env),
                    unit=exp.Var(this=unit.name),
                )
            case DateTrunc(arg=arg, unit=unit):
                found = exp.TimestampTrunc(
                    this=self.scalar(arg, env), unit=exp.Var(this=unit.name)
                )
                if isinstance(t.sort, DateSort):
                    return exp.Cast(this=found, to=exp.DataType.build("DATE"))
                return found
            case Extract(arg=arg, part=part):
                return exp.Extract(
                    this=exp.Var(this=part.name), expression=self.scalar(arg, env)
                )
            case Now():
                return exp.CurrentTimestamp()
            case TieBreak():
                raise Unprobed("TieBreak", "the tie-breaker τ, which no system states")
            case FVar() | Lam() | App():
                raise TypeError(f"not a value of a closed context: {t}")
        raise TypeError(f"the printer has no rule for {type(t).__name__}")

    def aggregate(self, t: Aggregate, bag: Term, env: _Env) -> exp.Expr:
        """`(SELECT AGG(c) FROM rows)`, `COUNT(*)` over rows of tuples: of a bag read
        through equalities alone, over its keyed rows at the keys the row around it
        gives (§3.2); else over its rows."""
        tuples = isinstance(t.element, TupleSort)

        def value(columns: tuple[exp.Expr, ...]) -> exp.Expr:
            if tuples:
                return exp.Count(this=exp.Star())
            return _AGGREGATES[type(t)](this=columns[-1])

        match bag:
            case Lam(param=param, body=body):
                joined = self._over_joins(t, param, body, env)
                if joined is not None:
                    return joined
                found = _keyed((param,), addends(body), value=not tuples)
                if found is not None:
                    return exp.Subquery(this=self._lookup(*found, env, value))
        source, columns = self._bag_rows(bag, env)
        return exp.Subquery(this=exp.select(value(columns)).from_(source))

    def _over_joins(
        self, t: Aggregate, param: Sort, body: Term, env: _Env
    ) -> exp.Expr | None:
        """`AGG` of `λv. Σ_y F(v, y)` over each summand's join keyed once with its
        rows, `λw. Σ_y R(y)·[w ≡ (e(y), y)]`, `R` the factors that do not read the
        element: every aggregate over one join reads one `WITH`, as a `GROUP BY`
        computes all its aggregates over one join. The element's value, its
        definition `[v ≡ s(y)]`, and its other conditions are read at the lookup
        (§3.2). None where a summand is no such join."""
        selects: list[exp.Select] = []
        for addend in addends(body):
            found = self._join_lookup(addend, param, env)
            if found is None:
                return None
            selects.append(found)
        if not selects:
            return None
        tuples = isinstance(param, TupleSort)

        def value(column: exp.Expr) -> exp.Expr:
            if tuples:
                return exp.Count(this=exp.Star())
            return _AGGREGATES[type(t)](this=column)

        if len(selects) == 1:
            (only,) = selects
            projection = only.expressions[0]
            only.set("expressions", [value(projection.this)])
            return exp.Subquery(this=only)
        rows: exp.Query = selects[0]
        for select in selects[1:]:
            rows = exp.union(rows, select, distinct=False, copy=False)
        alias = self._alias()
        found = exp.select(value(exp.column("c0", table=alias)))
        return exp.Subquery(this=found.from_(_derived(rows, alias)))

    def _join_lookup(self, addend: Term, param: Sort, env: _Env) -> exp.Select | None:
        """`SELECT s AS c0 FROM keyed AS g WHERE g.k ≡ o AND …` for one summand
        `Σ_y F(v, y)` of an aggregate's bag: its join keyed by the equalities with
        the row around it, holding the columns the aggregates over it read
        (`_carried`), the element's value `s` and conditions over the keyed rows.
        None where the element has no definition, or the summand reads the row
        around it otherwise."""
        join = _join(addend)
        if join is None:
            return None
        carried = sorted(self.carried.get(join.key, frozenset()) | join.reads)
        m = len(join.binders)
        values = [_column_of(join.binders, k, c) for k, c in carried]
        row = Tuple((*join.inner, *values))
        w = BVar(m, row.sort)
        product = nary(UMul, [*join.rest, Indicator(NullSafeEQ(w, row))])
        keyed = Lam(row.sort, under_sigmas(join.binders, product))
        source, columns = self._bag_rows(keyed, env)
        held: dict[int, dict[int, exp.Expr]] = {}
        scalars: dict[int, exp.Expr] = {}
        for (k, c), column in zip(carried, columns[len(join.inner) :], strict=True):
            if c is None:
                scalars[k] = column
            else:
                held.setdefault(k, {})[c] = column
        entries: list[_Entry] = [
            _Carried(held.get(k, {})) if isinstance(sort, TupleSort) else scalars.get(k)
            for k, sort in enumerate(join.binders)
        ]
        under: _Env = (*reversed(entries), *env)
        where = [
            *self._met(columns, join.keys, env),
            *(self.truth(g, under, False) for g in join.conditions),
        ]
        shown = (
            exp.Literal.number(1)
            if isinstance(param, TupleSort)
            else self.scalar(join.element, under)
        )
        query = exp.select(exp.alias_(shown, "c0")).from_(source)
        return query.where(*where, copy=False)

    def _lookup(
        self,
        keyed: Lam,
        keys: _Keys,
        env: _Env,
        projection: Callable[[tuple[exp.Expr, ...]], exp.Expr],
    ) -> exp.Select:
        """`projection` over the rows of the closed keyed bag `keyed`, written once,
        at the keys the row around it gives (§3.2)."""
        source, columns = self._bag_rows(keyed, env)
        query = exp.select(projection(columns)).from_(source)
        return query.where(*self._met(columns, keys, env), copy=False)

    def _met(
        self, columns: tuple[exp.Expr, ...], keys: _Keys, env: _Env
    ) -> list[exp.Expr]:
        """A keyed bag's rows met at `keys`: its key columns equal to the keys the row
        around it gives, by `=` where the key is `=` or never NULL, else by `≡`
        (§3.3)."""
        return [
            (exp.EQ if strict or self.never_null(o, env) else exp.NullSafeEQ)(
                this=columns[j], expression=self.operand(o, env)
            )
            for j, (o, strict) in enumerate(keys)
        ]

    def call(self, t: UninterpretedFunc, env: _Env) -> exp.Expr:
        """The call `t` read from: a built-in by the sqlglot class its dialect's
        catalog lists it under, any other by its name and settings; over one bag,
        that call over the bag's rows (§3.3)."""
        if any(is_bag(a) for a in t.args):
            if len(t.args) != 1 or t.options:
                raise Unprobed(t.name, "a function of a bag with other arguments")
            alias = self._alias()
            column = exp.column("c0", table=alias)
            found = self._function(t.name, [column], ())
            rows = _derived(self.rows(t.args[0], env), alias)
            return exp.Subquery(this=exp.select(found).from_(rows))
        args = [self.scalar(a, env) for a in t.args]
        return self._function(t.name, args, t.options)

    def _function(
        self, name: str, args: list[exp.Expr], options: Sequence[tuple[str, str]]
    ) -> exp.Expr:
        key = self._builtins.get(name, name)
        if isinstance(key, str):
            known = exp.FUNCTION_BY_NAME.get(key.upper())
            if known is None:
                return exp.Anonymous(this=key, expressions=args)
            key = known
        node: exp.Expr
        if issubclass(key, exp.Func):
            node = key.from_arg_list(args)
        else:
            node = key(this=args[0], expression=args[1])
        for setting, value in options:
            node.set(setting, {"True": True, "False": False}.get(value, value))
        return node


# ---- helpers ---------------------------------------------------------------------


def _one_value(body: Term) -> Term | None:
    """`v` where the body of a bag `λt. body` is `[t ≡ (v)]`, one row holding `v`
    and nothing else: a scalar subquery of it is `v`, read outside the `λ`. MySQL
    8.0 answers a conjunction of two subqueries written `(SELECT (…) AS c0)` wrongly
    (design/coverage.md §7)."""
    value = bound_value(body, 0)
    match value:
        case Tuple(items=(item,)) if 0 not in dangling(item):
            return shift(item, -1)
    return None


def _factors(found: Sequence[Term]) -> Iterator[Term]:
    """The factors of a product, nested products flattened and a `λ` applied to a
    row β-reduced, `1` left out."""
    for f in found:
        match f:
            case UMul(args=args):
                yield from _factors(args)
            case App(fn=Lam() as lam, arg=arg):
                yield from _factors(factors(instantiate(lam, arg)))
            case Nat(value=1):
                pass
            case _:
                yield f


_Keys = tuple[tuple[Term, bool], ...]


def _keyed(
    params: Sequence[Sort], terms: Sequence[Term], value: bool
) -> tuple[Lam, _Keys] | None:
    """The sum of `Σ_x t` over `params`, outermost first, for each `t` of `terms`,
    read through equalities alone, `Σ_x Σ_y [e(x, y) ≡ o]·R(x, y)` with `R` and `e`
    reading no row around it, as its closed keyed bag `λw. Σ_x Σ_y R·[w ≡ e]`, each
    row also holding the outermost binder where `value`, an aggregate's element;
    and the keys `o`, with whether each meets by `=`: the sum read once for all its
    keys (§3.2; design/generate.md §4.3). The equalities may stand in a squash, as the
    run reads a squash flattened (design/generate.md §4.2): the key is then stated
    in it. None for any other sum."""
    keys: _Keys | None = None
    keyed: list[Term] = []
    sorts: set[Sort] = set()
    for t in terms:
        own, product = sigmas(t)
        binders = (*params, *own)
        element = params[0] if value else None
        found = _keyed_product(binders, factors(product), element)
        if found is None:
            return None
        rewritten, outer, sort = found
        if keys is None:
            keys = outer
        elif keys != outer:
            return None
        sorts.add(sort)
        keyed.append(rewritten)
    if keys is None or len(sorts) != 1:
        return None
    return Lam(sorts.pop(), nary(UAdd, keyed)), keys


def _keyed_product(
    binders: Sequence[Sort], found: Sequence[Term], element: Sort | None
) -> tuple[Term, _Keys, Sort] | None:
    """`Σ_x f₁·…·fₖ` over `binders`, the factors `found`, with `[w ≡ (e, …)]` in
    place of its equalities with the row around it, and the keys; None where it
    reads that row otherwise. Equalities in a squash `‖Σ_y g‖` are keyed in it,
    the squash about the whole sum: `Σ_v f(v)·‖Σ_y g‖` is `‖Σ_v Σ_y f·g‖` where
    `v`, an aggregate's element, is the one binder and the key row holds it, and
    every other factor is 0 or 1."""
    width = len(binders)
    split = _split(found, width)
    if split is not None and split[1]:
        inner, outer, rest = split
        row = _key_row(inner, width - 1, element)
        w = BVar(width, row.sort)
        product = nary(UMul, [*rest, Indicator(NullSafeEQ(w, row))])
        return under_sigmas(binders, product), outer, row.sort
    reading = [g for g in found if any(i >= width for i in dangling(g))]
    others = [g for g in found if g not in reading]
    if (
        element is None
        or width != 1
        or len(reading) != 1
        or not all(zero_one(g) for g in others)
    ):
        return None
    match reading[0]:
        case Squash(arg=arg):
            own, product = sigmas(arg)
        case _:
            return None
    inside = width + len(own)
    split = _split(factors(product), inside)
    if split is None or not split[1]:
        return None
    inner, outer, rest = split
    row = _key_row(inner, inside - 1, element)
    w = BVar(inside, row.sort)
    lifted = [shift(g, len(own)) for g in others]
    product = nary(UMul, [*lifted, *rest, Indicator(NullSafeEQ(w, row))])
    return Squash(under_sigmas((*binders, *own), product)), outer, row.sort


def _split(
    found: Sequence[Term], width: int
) -> tuple[list[Term], _Keys, list[Term]] | None:
    """The equalities of `found` with the row around `width` binders, as the inner
    sides, the keys and the rest; None where the rest reads that row otherwise."""
    inner: list[Term] = []
    outer: list[tuple[Term, bool]] = []
    rest: list[Term] = []
    for g in found:
        equal = outer_equality(g, width)
        if equal is None:
            rest.append(g)
            continue
        e, o, strict = equal
        for a, b in _scalar_pairs(e, o):
            inner.append(a)
            outer.append((b, strict))
    if any(i >= width for g in rest for i in dangling(g)):
        return None
    return inner, tuple(outer), rest


def _key_row(inner: Sequence[Term], index: int, element: Sort | None) -> Tuple:
    """`(e, …)`, with the outermost binder, at `index`, where it is an element, a
    row by its columns."""
    values: list[Term] = []
    if element is not None:
        variable = BVar(index, element)
        if isinstance(element, TupleSort):
            values = [Attr(variable, j) for j in range(len(element.columns))]
        else:
            values = [variable]
    return Tuple((*inner, *values))


# A column a join's aggregates read: its binder's position, outermost first, and its
# column, None for a binder that is a value.
_Read = tuple[int, int | None]


@dataclass(frozen=True, slots=True)
class _Join:
    """One summand `Σ_y F(v, y)` of an aggregate's bag, taken apart (§3.2): its
    binders, the factors that do not read the element `v` but for its equalities
    with the row around it, their inner sides and keys; the element's value and
    other conditions, `v` replaced by it; and the columns those read. Its `key`
    names the join whatever the element."""

    binders: tuple[Sort, ...]
    rest: tuple[Term, ...]
    inner: tuple[Term, ...]
    keys: _Keys
    element: Term
    conditions: tuple[Term, ...]
    reads: frozenset[_Read]

    @property
    def key(self) -> Hashable:
        return (self.binders, self.rest, self.inner, self.keys)


def _join(addend: Term) -> _Join | None:
    """`addend`, a summand of an aggregate's bag `λv. …`, taken apart; None where
    the element has no definition, or the summand reads the row around it but by
    equalities."""
    binders, product = sigmas(addend)
    m = len(binders)
    found = factors(product)
    own = [g for g in found if m in dangling(g)]
    values = [v for g in own if (v := bound_value(g, m)) is not None]
    if m == 0 or not values or any(i >= m for i in dangling(values[0])):
        return None
    element = values[0]
    conditions = [substitute(g, m, element) for g in own if bound_value(g, m) is None]
    if not all(zero_one(g) for g in conditions) or any(
        i >= m for g in conditions for i in dangling(g)
    ):
        return None
    split = _split([g for g in found if m not in dangling(g)], m + 1)
    if split is None or not split[1]:
        return None
    inner, keys, rest = split
    reads = _reads([element, *conditions], binders)
    return _Join(
        tuple(binders),
        tuple(rest),
        tuple(inner),
        keys,
        element,
        tuple(conditions),
        reads,
    )


def _reads(terms: Sequence[Term], binders: Sequence[Sort]) -> frozenset[_Read]:
    """The columns of the summand's `binders` that `terms`, read in its body, read:
    a row's column by its position, a row read whole by all of them."""
    m = len(binders)
    found: set[_Read] = set()

    def walk(t: Term, depth: int) -> None:
        match t:
            case Attr(row=BVar(index=i), index=c) if depth <= i < depth + m:
                found.add((m - 1 - (i - depth), c))
                return
            case BVar(index=i) if depth <= i < depth + m:
                k = m - 1 - (i - depth)
                sort = binders[k]
                if isinstance(sort, TupleSort):
                    found.update((k, c) for c in range(len(sort.columns)))
                else:
                    found.add((k, None))
                return
            case Lam(body=body):
                walk(body, depth + 1)
                return
        for child in t.children:
            walk(child, depth)

    for t in terms:
        walk(t, 0)
    return frozenset(found)


def _carried(condition: Term) -> dict[Hashable, frozenset[_Read]]:
    """The columns the aggregates of `condition` read of each join their bags read
    through equalities, by the join's key: what its keyed rows carry, so one keyed
    bag serves every aggregate over the join (§3.2)."""
    found: dict[Hashable, set[_Read]] = {}
    seen: set[Term] = set()
    pending = [condition]
    while pending:
        t = pending.pop()
        if t in seen:
            continue
        seen.add(t)
        pending.extend(t.children)
        match t:
            case Aggregate(bag=Lam(body=body)):
                for addend in addends(body):
                    join = _join(addend)
                    if join is not None:
                        found.setdefault(join.key, set()).update(join.reads)
    return {key: frozenset(reads) for key, reads in found.items()}


def _column_of(binders: Sequence[Sort], k: int, c: int | None) -> Term:
    """The column `c` of the summand's binder at position `k`, or the binder."""
    variable = BVar(len(binders) - 1 - k, binders[k])
    return variable if c is None else Attr(variable, c)


def _scalar_pairs(e: Term, o: Term) -> list[tuple[Term, Term]]:
    """The scalars `e` and `o` hold at one position, a row by its columns."""
    found: list[tuple[Term, Term]] = []
    for a, b in column_pairs(e, o):
        sort = a.sort
        if isinstance(sort, TupleSort):
            found.extend((Attr(a, j), Attr(b, j)) for j in range(len(sort.columns)))
        else:
            found.append((a, b))
    return found


def _lifted(term: Term, binder: int) -> Term:
    """`term` read under a new `λ` binding the summand's `binder`: the body of
    `λx. term`."""
    return rename(term, {j: 0 if j == binder else j + 1 for j in dangling(term)})


def _columns_of(entry: _Entry) -> tuple[exp.Expr, ...]:
    """The columns of the row `entry` stands for."""
    match entry:
        case _Row():
            return entry.columns
        case tuple():
            return entry
    raise TypeError(f"not a row: {entry}")


def _under(n: int, entries: dict[int, _Entry], env: _Env) -> _Env:
    """`env` under `n` binders, those of `entries` bound."""
    return (*(entries.get(i) for i in range(n)), *env)


def _ready(term: Term, n: int, entries: dict[int, _Entry], binder: int) -> bool:
    """Whether every binder of the summand that `term` reads is bound, but `binder`."""
    return all(i >= n or i in entries or i == binder for i in dangling(term))


def _width(bag: Term) -> int:
    sort = bag.sort
    assert isinstance(sort, FnSort)
    return len(sort.param.columns) if isinstance(sort.param, TupleSort) else 1


def _columns(alias: str, width: int) -> tuple[exp.Expr, ...]:
    return tuple(exp.column(f"c{j}", table=alias) for j in range(width))


def _table(table: Table, alias: str) -> exp.Table:
    """The base table `table` as a `FROM` item, every name quoted: a table may be
    called `order`."""
    *qualifiers, name = table.name
    catalog, db = ([None, None] + qualifiers)[-2:]
    return exp.table_(name, db=db, catalog=catalog, quoted=True, alias=alias)


def _derived(query: exp.Query, alias: str) -> exp.Subquery:
    return exp.Subquery(this=query, alias=exp.TableAlias(this=exp.to_identifier(alias)))


def _ones(_: tuple[exp.Expr, ...]) -> exp.Expr:
    return exp.Literal.number(1)


def _counts(_: tuple[exp.Expr, ...]) -> exp.Expr:
    return exp.Count(this=exp.Star())


def _number(value: int) -> exp.Expr:
    return exp.Literal.number(value)


def _paren(e: exp.Expr) -> exp.Expr:
    """`e`, parenthesized unless it is an atom: sqlglot writes a tree as it is. An
    operator is none, `AND` and `OR` among them, which sqlglot counts as functions."""
    operator = isinstance(e, exp.Binary | exp.Unary | exp.Between | exp.In)
    if isinstance(e, exp.Paren) or (isinstance(e, _ATOMS) and not operator):
        return e
    return exp.Paren(this=e)


def _all(parts: list[exp.Expr]) -> exp.Expr:
    """`a AND b AND …`, one flat chain, an `OR` among the parts parenthesized: only
    `OR` binds more loosely than `AND`, and a chain is read without recursion."""
    if not parts:
        return exp.true()
    wrapped = [exp.Paren(this=p) if isinstance(p, exp.Or) else p for p in parts]
    return reduce(lambda a, b: exp.And(this=a, expression=b), wrapped)


def _any(parts: list[exp.Expr]) -> exp.Expr:
    """`a OR b OR …`, one flat chain: `OR` binds the most loosely."""
    if not parts:
        return exp.false()
    return reduce(lambda a, b: exp.Or(this=a, expression=b), parts)


def _case(whens: list[tuple[exp.Expr, exp.Expr]], default: exp.Expr) -> exp.Expr:
    return exp.Case(ifs=[exp.If(this=c, true=v) for c, v in whens], default=default)


def _times(a: exp.Expr, b: exp.Expr) -> exp.Expr:
    """`a * b`, a product of products one flat chain: `*` associates to the left."""
    left = a if isinstance(a, exp.Mul) else _paren(a)
    return exp.Mul(this=left, expression=_paren(b))


def _plus(a: exp.Expr, b: exp.Expr) -> exp.Expr:
    """`a + b`, a sum of sums one flat chain: `+` associates to the left."""
    left = a if isinstance(a, exp.Add) else _paren(a)
    return exp.Add(this=left, expression=_paren(b))
