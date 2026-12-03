"""The reference evaluator (design/normalize.md §6).

It evaluates a closed query term on a finite database, following design/uexpr.md §5,
relationally over the bounded variables of design/normalize.md §4.3. It is slow and
simple: the oracle for the rules' tests and the core of the counterexample search.
"""

from __future__ import annotations

import calendar
import dataclasses
import math
import operator
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import MAXYEAR, MINYEAR, UTC, date, datetime, time, timedelta, tzinfo
from enum import Enum
from fractions import Fraction
from functools import cmp_to_key
from typing import Any, NoReturn

from parseval.ir.binding import dangling, mentions
from parseval.ir.sorts import (
    INT,
    TIMESTAMP,
    BoolSort,
    DateSort,
    DecimalSort,
    FloatSort,
    IntSort,
    ScalarSort,
    Sort,
    StringSort,
    TimeSort,
    TimestampSort,
    TimestampTZSort,
    TupleSort,
    U,
)
from parseval.ir.structure import binds, bound_value, column_pairs, copy_range
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    NEQ3,
    Add,
    And3,
    App,
    Arithmetic,
    Asc,
    At,
    Attr,
    Avg,
    BVar,
    Case,
    Cast,
    Compare3,
    Const,
    Count,
    DateAdd,
    DateDiff,
    DatePart,
    DateTrunc,
    Desc,
    Div,
    Exists,
    Extract,
    Format,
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
    SortKey,
    Squash,
    Sub,
    Substr,
    Sum,
    Term,
    TieBreak,
    TimeUnit,
    Trunc,
    TryCast,
    Tuple,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UninterpretedFunc,
    UNot,
    ordered,
)
from parseval.ir.terms.base import memo, per_term
from parseval.ir.terms.strings import (
    CURRENT,
    formatted,
    like,
    moment_problem,
    numeric_prefix,
    read_moment,
    substr,
)
from parseval.ir.terms.temporal import MICROSECONDS
from parseval.ir.values import exact_literal, fitted, half_away, read

# A runtime value: None (NULL), bool, int, Fraction, float, str, date, time,
# datetime, or a tuple of values for a row. Dynamic by nature, so `Any`.
Value = Any
Row = tuple[Value, ...]
Bag = dict[Value, int]  # positive multiplicities only
# A multiplicity: a natural; in the symbolic domain, a subclass of the evaluator, also
# a count over conditions (design/generate.md §4.1). Dynamic like a value, so `Any`.
Multiplicity = Any
Database = Mapping[tuple[str, ...], Mapping[Row, int]]  # table path → bag of rows
Interpretation = Callable[[UninterpretedFunc, tuple[Value, ...]], Value]


class _Undefined(Exception):
    """A partial operation fails here: SQL would raise an error (design/uexpr.md §5.4)."""


class ReadsParameter(Exception):
    """A term evaluated without parameters reads one."""


# The prefix of the name of the function a failing partial operation reads, at its
# arguments (design/normalize.md §6).
FAILING = "undefined:"


@dataclass(frozen=True)
class Params:
    """The universally quantified parameters (design/uexpr.md §5.3, §5.4, §5.7, §5.9):
    the tie-breaker τ as a sort key on rows (distinct rows must get distinct keys),
    the statement time `Now()`, the session time zone ζ, and the interpretation of
    the uninterpreted functions and of the partial operations where they fail,
    which are named `undefined:<operator>` (design/normalize.md §6)."""

    tiebreak: Callable[[Row], Any]
    now: datetime
    zone: tzinfo
    functions: Interpretation


Env = tuple[Value, ...]  # values of the enclosing binders, outermost first


@dataclass(frozen=True, slots=True)
class Ties:
    """Where τ decides an outcome (design/normalize.md §6). `cut`: a LIMIT window starts
    or stops inside a group of rows tied on every key that holds two different
    visible rows, or a `TieBreak` compares two different rows, anywhere in the term.
    `order`: the outcome is a list showing two different rows of one such group."""

    cut: bool
    order: bool


def evaluate(term: Term, db: Database, params: Params) -> Bag | tuple[Row, ...]:
    """The outcome of the closed query `term` (design/uexpr.md §6): a bag, or a list of
    rows for an ordered query."""
    return tied_outcome(term, db, params)[0]


def tied_outcome(
    term: Term, db: Database, params: Params
) -> tuple[Bag | tuple[Row, ...], Ties]:
    """The outcome of the closed query `term` (`evaluate`) and where τ decides it
    (design/normalize.md §6)."""
    evaluator = Evaluator(db, params)
    if ordered(term):
        rows, groups = evaluator.ranked(term, ())
        return rows, Ties(evaluator.tied, _mixed(rows, groups))
    return dict(evaluator.bag(term, ())), Ties(evaluator.tied, False)


def evaluate_value(
    term: Term, db: Database, params: Params | None = None, env: Env = ()
) -> Value:
    """The value of a scalar or U term, its dangling `BVar(i)` read as `env[-1 - i]`,
    the values of the binders around it, outermost first; closed when `env` is
    empty. Without `params`, raises `ReadsParameter` if the term reads τ, `Now()`, ζ
    or the interpretation."""
    evaluator = Evaluator(db, params)
    if term.sort == U:
        return evaluator.u(term, env)
    return evaluator.value(term, env)


def bag_of(term: Term, db: Database, params: Params, env: Env = ()) -> Bag:
    """The bag the bag `term` denotes, its dangling `BVar(i)` read as `env[-1 - i]`:
    each row with its multiplicity, an ordered bag's shown rows in any order."""
    return dict(Evaluator(db, params).bag(term, env))


def operation(term: Term, values: tuple[Value, ...], params: Params | None) -> Value:
    """The value of the operator at the root of the scalar `term` from the values of
    its children, as evaluation computes it (`Evaluator.step`): what one operation
    computes, for a caller that evaluates the children itself (design/generate.md §6.5).
    Without `params`, raises `ReadsParameter` if the operator reads τ, ζ or the
    interpretation."""
    return Evaluator({}, params).step(term, values)


def folded(term: Term) -> Term | None:
    """The constant a closed scalar `term` evaluates to; None when evaluating it reads
    a parameter (τ, `Now()`, ζ, an uninterpreted function, or a partial operation
    where it fails), or when no literal of its sort holds the value: an infinite
    float, or a quotient of decimals with infinitely many digits (design/normalize.md
    §3.2)."""
    sort = term.sort
    assert isinstance(sort, ScalarSort)
    try:
        value = evaluate_value(term, {})
    except ReadsParameter:
        return None
    return exact_literal(value, sort)


# The largest finite float, exactly: a value beyond it has no float.
_LARGEST_FLOAT = Fraction(sys.float_info.max)


def _fail(message: str) -> NoReturn:
    raise _Undefined(message)


class Open:
    """The env entry of a variable whose rows are being computed, or not bound yet."""


OPEN = Open()

Levels = tuple[int, ...]  # positions in an env


def _mixed(rows: Sequence[Row], groups: Sequence[int]) -> bool:
    """Whether some group of tied rows holds two different rows."""
    return len(set(zip(groups, rows))) > len(set(groups))


def _cuts(rows: tuple[Row, ...], groups: tuple[int, ...], at: int) -> bool:
    """Whether a window boundary before position `at` cuts a group of tied rows
    holding two different rows: under another τ, another of them is on each side."""
    if not 0 < at < len(rows) or groups[at - 1] != groups[at]:
        return False
    group = groups[at]
    return len({row for row, g in zip(rows, groups) if g == group}) > 1


class Evaluator:
    """Relational evaluation (design/normalize.md §6): `rows` computes the rows of a U
    term over the variables it binds; `u` and `value` evaluate at one point; `near`
    gives a product's assignments with one factor allowed to fail, for the run that
    measures coverage (design/generate.md §4). Its bags, rows and indexes serve every
    term evaluated on one database. It is the concrete domain; `generate`'s symbolic
    domain is a subclass that overrides where its values differ (design/generate.md
    §4.1)."""

    def __init__(self, db: Database, params: Params | None) -> None:
        self.db = db
        self._params = params
        self._bags: dict[tuple[Term, Env], dict[Value, Multiplicity]] = {}
        self._rows: dict[tuple[Term, Env, Levels], dict[Row, Multiplicity]] = {}
        self._exists: dict[tuple[Term, Env, Levels], bool] = {}
        self._indexes: dict[
            tuple[tuple[str, ...], tuple[int, ...]],
            dict[Row, list[tuple[Row, Multiplicity]]],
        ] = {}
        # Whether τ decided a LIMIT window or a `TieBreak` (`Ties.cut`).
        self.tied = False

    @property
    def params(self) -> Params:
        if self._params is None:
            raise ReadsParameter
        return self._params

    def _undefined(self, term: Term, env: Env, part: str = "") -> Value:
        """The value of a partial operation where it fails: the interpretation's
        value of `undefined:<operator>` at its arguments, with its sort and its
        settings as options (design/uexpr.md §5.4)."""
        values = tuple(self._argument(arg, env) for arg in term.children)
        return self._undefined_at(term, values, part)

    def _undefined_at(
        self, term: Term, values: tuple[Value, ...], part: str = ""
    ) -> Value:
        """`_undefined` at the values of `term`'s arguments."""
        args = term.children
        sort = INT if part else term.sort
        assert isinstance(sort, ScalarSort)
        # A setting named `sort` (`Cast`'s) is the sort itself.
        options = tuple({"sort": repr(sort), **dict(_settings(term))}.items())
        name = f"{FAILING}{type(term).__name__}{part}"
        return self.params.functions(
            UninterpretedFunc(name, args, sort, options), values
        )

    def key(self, term: Term, env: Env) -> tuple[Term, Env]:
        """A cache key: the term and the values of the variables it reads."""
        values = tuple(env[-1 - i] for i in _read_indices(term))
        assert OPEN not in values, "the term reads a variable that is not bound"
        return term, values

    # ---- bags ----

    def bag(self, term: Term, env: Env) -> dict[Value, Multiplicity]:
        """The bag `term` denotes in `env`. Shared: callers must not change it."""
        key = self.key(term, env)
        found = self._bags.get(key)
        if found is None:
            found = self._bag(term, env)
            self._bags[key] = found
        return found

    def _bag(self, term: Term, env: Env) -> dict[Value, Multiplicity]:
        match term:
            case Lam(body=body):
                rows = self.rows(body, (*env, OPEN), (len(env),))
                return {row[0]: count for row, count in rows.items()}
            case OrderBy(bag=inner, visible=visible):
                result: dict[Value, Multiplicity] = {}
                for row, count in self.bag(inner, env).items():
                    shown = row[:visible]
                    result[shown] = result.get(shown, 0) + count
                return result
            case Limit():
                result = {}
                for row in self.ranked(term, env)[0]:
                    result[row] = result.get(row, 0) + 1
                return result
        raise TypeError(f"not a bag: {term}")

    def ranked(self, term: Term, env: Env) -> tuple[tuple[Row, ...], tuple[int, ...]]:
        """The rows of an ordered bag, in order, projected to the visible columns, and
        for each the index of its group of rows tied on every key."""
        match term:
            case OrderBy(bag=inner, keys=keys, visible=visible):
                rows, groups = self.sorted_rows(inner, keys, env)
                return tuple(row[:visible] for row in rows), groups
            case Limit(bag=inner, count=count, offset=offset):
                n, skip = self.value(count, env), self.value(offset, env)
                if n is not None and n < 0:
                    n = max(0, self._undefined(term, env, ".count"))
                if skip is not None and skip < 0:
                    skip = max(0, self._undefined(term, env, ".offset"))
                start = skip or 0
                assert isinstance(start, int)
                if isinstance(inner, OrderBy):
                    rows, groups = self.ranked(inner, env)
                else:
                    rows, groups = self.sorted_rows(inner, (), env)
                stop = None if n is None else start + n
                if _cuts(rows, groups, start) or (
                    stop is not None and _cuts(rows, groups, stop)
                ):
                    self.tied = True
                return rows[start:stop], groups[start:stop]
        raise TypeError(f"not ordered: {term}")

    def sorted_rows(
        self, bag: Term, keys: tuple[SortKey, ...], env: Env
    ) -> tuple[tuple[Row, ...], tuple[int, ...]]:
        """The rows of `bag`, one per copy, sorted by `keys` and then by τ, and for
        each the index of its group of rows tied on every key."""
        rows: list[Row] = []
        for row, count in self.bag(bag, env).items():
            assert isinstance(row, tuple)
            rows.extend([row] * count)
        values = {row: tuple(self._key(k, row, env) for k in keys) for row in rows}

        def by_keys(a: Row, b: Row) -> int:
            for key, x, y in zip(keys, values[a], values[b]):
                if x is None or y is None:
                    if x is None and y is None:
                        continue
                    first = x is None
                    return -1 if first == key.nulls_first else 1
                if x != y:
                    match key:
                        case Asc():
                            return -1 if x < y else 1
                        case Desc():
                            return 1 if x < y else -1
            return 0

        def compare(a: Row, b: Row) -> int:
            found = by_keys(a, b)
            if found:
                return found
            ka, kb = self.params.tiebreak(a), self.params.tiebreak(b)
            return -1 if ka < kb else 1 if kb < ka else 0

        ranked = sorted(rows, key=cmp_to_key(compare))
        groups: list[int] = []
        for i, row in enumerate(ranked):
            tied = i > 0 and by_keys(ranked[i - 1], row) == 0
            groups.append(groups[-1] if tied else len(groups))
        return tuple(ranked), tuple(groups)

    def _key(self, key: SortKey, row: Row, env: Env) -> Value:
        assert isinstance(key.key, Lam)
        return self.value(key.key.body, (*env, row))

    # ---- rows of U terms (design/normalize.md §4.1, §6) ----

    def rows(self, term: Term, env: Env, wanted: Levels) -> dict[Row, Multiplicity]:
        """The rows of the U term `term` over the variables at `wanted`, which it binds
        and which are open in `env`: each assignment where `term` is positive, with
        its value."""
        if not wanted:
            count = self.u(term, env)
            return {(): count} if count else {}
        key = (*self.key(term, closed(env, wanted)), wanted)
        found = self._rows.get(key)
        if found is None:
            found = self._compute_rows(term, env, wanted)
            self._rows[key] = found
        return found

    def _compute_rows(
        self, term: Term, env: Env, wanted: Levels
    ) -> dict[Row, Multiplicity]:
        match term:
            case Nat(value=0):
                return {}  # 0 generates nothing (design/normalize.md §4.3)
            case UAdd(args=args):
                total: dict[Row, Multiplicity] = {}
                for arg in args:
                    for row, count in self.rows(arg, env, wanted).items():
                        total[row] = total.get(row, 0) + count
                return total
            case Squash(arg=arg):
                return {row: 1 for row in self.rows(arg, env, wanted)}
            case UMonus(left=left, right=right):
                return self._pointwise(
                    self.rows(left, env, wanted), env, wanted, right, _minus
                )
            case UMin(left=left, right=right):
                first, second = (
                    (left, right)
                    if self._binds_all(left, env, wanted)
                    else (right, left)
                )
                return self._pointwise(
                    self.rows(first, env, wanted), env, wanted, second, min
                )
            case Sigma(bag=Lam(body=body)):
                inner = self.rows(body, (*env, OPEN), (*wanted, len(env)))
                projected: dict[Row, Multiplicity] = {}
                for row, count in inner.items():
                    projected[row[:-1]] = projected.get(row[:-1], 0) + count
                return projected
            case UMul():
                return self._product_rows(term, env, wanted)
        if len(wanted) == 1:
            index = _index(env, wanted[0])
            match term:
                case Rel(table=table):
                    return {(row,): count for row, count in self.db[table].items()}
                case App(fn=fn):
                    return {(row,): count for row, count in self.bag(fn, env).items()}
                case Indicator():
                    value = bound_value(term, index)
                    if value is not None:
                        return {(self.value(value, env),): 1}
        raise ValueError(f"{term} does not bind the variables at {wanted}")

    def _pointwise(
        self,
        rows: dict[Row, Multiplicity],
        env: Env,
        wanted: Levels,
        other: Term,
        combine: Callable[[Multiplicity, Multiplicity], Multiplicity],
    ) -> dict[Row, Multiplicity]:
        """`rows` combined with `other` evaluated at each of them."""
        result = {}
        for row, count in rows.items():
            value = combine(count, self.u(other, _bound(env, wanted, row)))
            if value:
                result[row] = value
        return result

    def _binds_all(self, term: Term, env: Env, wanted: Levels) -> bool:
        return all(binds(term, _index(env, level)) for level in wanted)

    def _product_rows(
        self, product: UMul, env: Env, wanted: Levels
    ) -> dict[Row, Multiplicity]:
        """The rows of a product over the variables at `wanted` (design/normalize.md
        §6): every assignment the join gives, with its value."""
        return {
            tuple(a[v] for v in wanted): count
            for a, count in self._assignments(product, env, wanted)
        }

    def _assignments(
        self, product: UMul, env: Env, wanted: Levels
    ) -> Iterator[tuple[dict[int, Value], Multiplicity]]:
        """The assignments of the variables at `wanted` where the product of `args`
        is positive, with its value, one at a time (design/normalize.md §6): a join of
        the factors that bind the variables, each reading only variables already
        bound, with every other factor applied as soon as the variables it reads are
        bound. The join runs depth first, so a caller that needs one assignment stops
        it there."""
        if Nat(0) in product.args:
            return
        plan = _plan(product, len(env), wanted, frozenset())
        yield from self._run(plan, 0, {}, 1, env)

    def _run(
        self,
        plan: tuple[Stage, ...],
        k: int,
        assignment: dict[int, Value],
        count: Multiplicity,
        env: Env,
    ) -> Iterator[tuple[dict[int, Value], Multiplicity]]:
        """The assignments extending `assignment` from stage `k` of `plan` on."""
        stage = plan[k]
        here = assigned(env, assignment)
        for f in stage.ready:
            count *= self.u(f, here)
            if not count:
                return
        if stage.binder is None:
            yield assignment, count
            return
        for row, n in self._bound_rows(stage.binder, stage.bound, here):
            extended = {**assignment, **dict(zip(stage.bound, row))}
            yield from self._run(plan, k + 1, extended, count * n, env)

    def _bound_rows(
        self, binder: Binder, bound: Levels, here: Env
    ) -> Iterable[tuple[Row, Multiplicity]]:
        """The values a stage's binder gives its variables at `bound`, with their
        multiplicities."""
        match binder:
            case _Bound(value=s):
                return [((self.value(s, here),), 1)]
            case _Range(low=low, high=high):
                return [((v,), 1) for v in self._range(low, high, here)]
            case Generated(factor=f, probe=probe):
                if probe is None:
                    return self.rows(f, here, bound).items()
                key = tuple(self.value(o, here) for o in probe.others)
                if any(v is None and s for v, s in zip(key, probe.strict)):
                    return []
                return self._indexed(probe.table, probe.columns).get(key, [])

    def near(
        self, product: Term, env: Env, binders: int, tolerated: frozenset[Term]
    ) -> Iterator[tuple[Env, Term | None]]:
        """Each assignment of the `binders` variables `product` binds past `env`
        where every factor of `product` is positive but at most one of `tolerated`,
        as the env it makes, with that factor, None where none fails
        (design/generate.md §4.2). A join along the product's plan in which a tolerated
        factor filters without pruning, and never probes, so the rows it would
        remove are reached."""
        args = product.args if isinstance(product, UMul) else (product,)
        if Nat(0) in args:
            return
        width = len(env) + binders
        wanted = tuple(range(len(env), width))
        plan = _plan(product, width, wanted, tolerated)
        yield from self._near(plan, 0, {}, (*env, *[OPEN] * binders), None)

    def _near(
        self,
        plan: tuple[Stage, ...],
        k: int,
        assignment: dict[int, Value],
        env: Env,
        failing: Term | None,
    ) -> Iterator[tuple[Env, Term | None]]:
        """The assignments of `near` extending `assignment` from stage `k` on, with
        the tolerated factor failing so far."""
        stage = plan[k]
        here = assigned(env, assignment)
        for g, owner in zip(stage.ready, stage.owners):
            if self.u(g, here):
                continue
            if owner is None or (failing is not None and failing is not owner):
                return
            failing = owner
        if stage.binder is None:
            yield here, failing
            return
        for row, _ in self._bound_rows(stage.binder, stage.bound, here):
            extended = {**assignment, **dict(zip(stage.bound, row))}
            yield from self._near(plan, k + 1, extended, env, failing)

    def _indexed(
        self, table: tuple[str, ...], columns: tuple[int, ...]
    ) -> dict[Row, list[tuple[Row, Multiplicity]]]:
        """The rows of `table` by their values in `columns`, each as the one-variable
        row a generator gives, built once per evaluation."""
        key = (table, columns)
        found = self._indexes.get(key)
        if found is None:
            found = {}
            for row, count in self.db[table].items():
                values = tuple(row[c] for c in columns)
                found.setdefault(values, []).append(((row,), count))
            self._indexes[key] = found
        return found

    def _range(self, low: Term, high: Term, here: Env) -> list[Value]:
        lo, hi = self.value(low, here), self.value(high, here)
        return [] if lo is None or hi is None else list(range(lo, hi + 1))

    # ---- existence ----

    def exists(self, term: Term, env: Env, wanted: Levels = ()) -> bool:
        """Whether the U term `term` is positive at some assignment of the variables at
        `wanted`: the join stops at the first one it finds (design/normalize.md §6)."""
        key = (*self.key(term, closed(env, wanted)), wanted)
        found = self._exists.get(key)
        if found is None:
            found = self._compute_exists(term, env, wanted)
            self._exists[key] = found
        return found

    def _compute_exists(self, term: Term, env: Env, wanted: Levels) -> bool:
        match term:
            case Sigma(bag=Lam(body=body)):
                return self.exists(body, (*env, OPEN), (*wanted, len(env)))
            case UMul(args=args):
                return next(self._assignments(term, env, wanted), None) is not None
            case UAdd(args=args):
                return any(self.exists(arg, env, wanted) for arg in args)
            case Squash(arg=arg):
                return self.exists(arg, env, wanted)
        if not wanted:
            return self.u(term, env) > 0
        return bool(self.rows(term, env, wanted))

    # ---- multiplicities ----

    def u(self, term: Term, env: Env) -> Multiplicity:
        """The value of the U term `term` at the point `env`."""
        match term:
            case Nat(value=value):
                return value
            case UAdd(args=args):
                return sum(self.u(arg, env) for arg in args)
            case UMul():
                return self._product_rows(term, env, ()).get((), 0)
            case Sigma(bag=Lam(body=body)):
                return sum(self.rows(body, (*env, OPEN), (len(env),)).values())
            case Sigma(bag=bag):
                return sum(self.bag(bag, env).values())
            case Squash(arg=arg):
                return 1 if self.exists(arg, env) else 0
            case UNot(arg=arg):
                return 0 if self.exists(arg, env) else 1
            case UMin(left=left, right=right):
                a, b = self.u(left, env), self.u(right, env)
                return min(a, b)
            case UMonus(left=left, right=right):
                return _minus(self.u(left, env), self.u(right, env))
            case Indicator(cond=cond):
                return 1 if self.value(cond, env) is True else 0
            case Rel(table=table, arg=arg):
                return self.db[table].get(self.value(arg, env), 0)
            case App(fn=Lam(body=body), arg=arg):
                return self.u(body, (*env, self.value(arg, env)))
            case App(fn=fn, arg=arg):
                return self.bag(fn, env).get(self.value(arg, env), 0)
        raise TypeError(f"not a U term: {term}")

    # ---- values ----

    def value(self, term: Term, env: Env) -> Value:
        match term:
            case BVar(index=index):
                value = env[-1 - index]
                assert value is not OPEN, "the term reads a variable that is not bound"
                return value
            case Const(value=value):
                return value
            case Null():
                return None
            case UninterpretedFunc(args=args) if not all(
                isinstance(arg.sort, ScalarSort) for arg in args
            ):
                values = tuple(self._argument(arg, env) for arg in args)
                return self.params.functions(term, values)
            case Case(branches=branches, default=default):
                for cond, value in branches:
                    if self.value(cond, env) is True:
                        return self.value(value, env)
                return self.value(default, env)
            case (
                Scalar(bag=bag)
                | Exists(bag=bag)
                | Count(bag=bag)
                | Sum(bag=bag)
                | Avg(bag=bag)
                | Min(bag=bag)
                | Max(bag=bag)
            ):
                return self.from_bag(term, self.bag(bag, env))
            case Now():
                return self.params.now
        return self.step(term, tuple(self.value(c, env) for c in term.children))

    def from_bag(self, term: Term, bag: Bag) -> Value:
        """The value of a scalar subquery, an EXISTS or an aggregate from the bag it
        reads."""
        match term:
            case Scalar():
                total = sum(bag.values())
                if total == 0:
                    return None
                if total > 1:
                    return self._undefined_at(
                        term, (tuple(sorted(bag.items(), key=repr)),)
                    )
                (row,) = bag
                assert isinstance(row, tuple)
                return row[0]
            case Exists():
                return bool(bag)
            case Count():
                return sum(c for v, c in bag.items() if v is not None)
            case Sum() | Avg() | Min() | Max():
                return _aggregate(term, bag)
        raise TypeError(f"not a term over a bag: {term}")

    def step(self, term: Term, values: tuple[Value, ...]) -> Value:
        """The value of the operator at the root of `term` from the values of its
        children, in `children` order: the one step of scalar evaluation that reads no
        variable, bag or lazily evaluated branch, which `operation` exposes."""
        match term:
            case Tuple():
                return values
            case Attr(index=index):
                (found,) = values
                assert isinstance(found, tuple)
                return found[index]
            case UninterpretedFunc():
                return self.params.functions(term, values)
            case At():
                (key,) = values
                return term.held(key)
            case Cast(arg=arg, sort=sort) | TryCast(arg=arg, sort=sort):
                try:
                    return self._cast(values[0], arg.sort, sort)
                except _Undefined:
                    # A failed CAST has no defined value (design/uexpr.md §5.4);
                    # a failed TRY_CAST is NULL.
                    return (
                        self._undefined_at(term, values)
                        if isinstance(term, Cast)
                        else None
                    )
            case Arithmetic():
                a, b = values
                try:
                    return _arithmetic(term, a, b)
                except _Undefined:
                    return self._undefined_at(term, values)
            case Neg():
                (a,) = values
                return None if a is None else -a
            case Round() | Trunc():
                a, d = values
                if a is None or d is None:
                    return None
                assert isinstance(d, int)
                return _round(a, d, isinstance(term, Round))
            case Compare3():
                a, b = values
                return compare(type(term), a, b)
            case And3():
                return _and3(values)
            case Or3():
                return _or3(values)
            case Not3():
                (a,) = values
                return None if a is None else not a
            case IsNull():
                (a,) = values
                return a is None
            case NullSafeEQ():
                a, b = values
                return _same(a, b)
            case TieBreak():
                a, b = values
                assert isinstance(a, tuple) and isinstance(b, tuple)
                if a == b:
                    return False
                self.tied = True
                return self.params.tiebreak(a) < self.params.tiebreak(b)
            case DateAdd(arg=arg, unit=unit):
                a, n = values
                if a is None or n is None:
                    return None
                assert isinstance(n, int)
                try:
                    return self._date_add(a, n, unit, arg.sort)
                except _Undefined:
                    return self._undefined_at(term, values)
            case DateDiff(left=left, unit=unit):
                a, b = values
                if a is None or b is None:
                    return None
                return self._date_diff(a, b, unit, left.sort)
            case DateTrunc(arg=arg, unit=unit):
                (a,) = values
                return None if a is None else self._date_trunc(a, unit, arg.sort)
            case Extract(arg=arg, part=part):
                (a,) = values
                return None if a is None else self._extract(a, part, arg.sort)
            case Like(fold=fold):
                a, p = values
                if a is None or p is None:
                    return None
                assert isinstance(a, str) and isinstance(p, str)
                return like(a, p, fold)
            case Substr(length=given):
                a, start, *rest = values
                length = rest[0] if given is not None else None
                if a is None or start is None or (given is not None and length is None):
                    return None
                assert isinstance(a, str) and isinstance(start, int)
                assert length is None or isinstance(length, int)
                return substr(a, start, length)
            case Format(format=text):
                (a,) = values
                if a is None:
                    return None
                assert isinstance(a, date)
                return formatted(a, text)
            case NumericPrefix(sort=sort):
                (a,) = values
                if a is None:
                    return None
                assert isinstance(a, str)
                number = numeric_prefix(a, isinstance(sort, IntSort))
                if isinstance(number, float) and math.isinf(number):
                    return self._undefined_at(term, values)
                return number
            case ReadMoment():
                (a,) = values
                if a is None:
                    return None
                assert isinstance(a, str)
                if a.lower() in CURRENT:
                    # The statement's moment, as `Now()` read as a `Timestamp`.
                    return self.params.now.astimezone(self.params.zone).replace(
                        tzinfo=None
                    )
                if moment_problem(a) is not None:
                    return self._undefined_at(term, values)
                return read_moment(a)
        raise TypeError(f"not a value: {term}")

    def _argument(self, arg: Term, env: Env) -> Value:
        """A function argument: a value, or a bag as its sorted (row, count) pairs."""
        if isinstance(arg.sort, ScalarSort):
            return self.value(arg, env)
        return tuple(sorted(self.bag(arg, env).items(), key=repr))

    # ---- casts (design/uexpr.md §5.6) ----

    def _cast(self, value: Value, source: Sort, target: Sort) -> Value:
        if value is None:
            return None
        assert isinstance(target, ScalarSort)
        converted = self._convert(value, source, target)
        found = None if converted is None else fitted(converted, target)
        if found is None:
            _fail(f"cannot cast {value!r} to {target!r}")
        return found

    def _convert(self, value: Value, source: Sort, target: ScalarSort) -> Value:
        """`value` of `source` as a value of `target`, before its limits; None where
        the cast is undefined."""
        if isinstance(value, str):
            return self._read(value, target)
        match target:
            case StringSort():
                return _text(value)
            case IntSort():
                return (
                    int(value)
                    if isinstance(value, bool)
                    else half_away(Fraction(value))
                )
            case DecimalSort():
                return Fraction(value)
            case FloatSort():
                exact = Fraction(value)
                return float(exact) if abs(exact) <= _LARGEST_FLOAT else None
            case BoolSort():
                return value != 0
            case DateSort():
                if isinstance(source, TimestampTZSort):
                    assert isinstance(value, datetime)
                    return value.astimezone(self.params.zone).date()
                assert isinstance(value, date)
                return value.date() if isinstance(value, datetime) else value
            case TimeSort():
                if isinstance(source, TimestampTZSort):
                    assert isinstance(value, datetime)
                    return (
                        value.astimezone(self.params.zone).time().replace(tzinfo=None)
                    )
                return value.time() if isinstance(value, datetime) else value
            case TimestampSort():
                if isinstance(source, TimestampTZSort):
                    assert isinstance(value, datetime)
                    return value.astimezone(self.params.zone).replace(tzinfo=None)
                if isinstance(value, datetime):
                    return value
                assert isinstance(value, date)
                return datetime.combine(value, time())
            case TimestampTZSort():
                assert isinstance(value, datetime)
                if isinstance(source, TimestampTZSort):
                    return value
                return value.replace(tzinfo=self.params.zone).astimezone(UTC)
        raise TypeError(f"cannot cast to {target!r}")

    def _read(self, text: str, target: ScalarSort) -> Value:
        """`text` as a value of `target` (`values.read`); a `TimestampTZ` written
        without an offset is in the session's zone."""
        found = read(text, target)
        if found is None and isinstance(target, TimestampTZSort):
            local = read(text, TIMESTAMP)
            if isinstance(local, datetime):
                return local.replace(tzinfo=self.params.zone).astimezone(UTC)
        return found

    # ---- temporal (design/uexpr.md §5.7) ----

    def _local(self, value: Value, sort: Sort) -> Value:
        """A `TimestampTZ` as wall-clock time in ζ; other values as they are."""
        if isinstance(sort, TimestampTZSort):
            assert isinstance(value, datetime)
            return value.astimezone(self.params.zone).replace(tzinfo=None)
        return value

    def _instant(self, local: datetime, sort: Sort) -> Value:
        if isinstance(sort, TimestampTZSort):
            return local.replace(tzinfo=self.params.zone).astimezone(UTC)
        return local

    def _date_add(self, value: Value, n: int, unit: TimeUnit, sort: Sort) -> Value:
        if isinstance(sort, TimeSort):
            # A time of day wraps around midnight.
            assert isinstance(value, time)
            return _time_of((_micros(value) + n) % _DAY_MICROS)
        if unit is TimeUnit.MICROSECOND:
            assert isinstance(value, datetime)
            moved: date | None = _shifted(value, timedelta(microseconds=n))
        else:
            local = self._local(value, sort)
            assert isinstance(local, date)
            if unit is TimeUnit.DAY:
                moved = _shifted(local, timedelta(days=n))
            else:
                moved = _add_months(local, n)
            if moved is not None and not isinstance(sort, DateSort):
                assert isinstance(moved, datetime)
                return self._instant(moved, sort)
        if moved is None:
            _fail("date out of range")
        return moved

    def _date_diff(self, left: Value, right: Value, unit: TimeUnit, sort: Sort) -> int:
        if isinstance(sort, TimeSort):
            assert isinstance(left, time) and isinstance(right, time)
            return _micros(left) - _micros(right)
        if unit is TimeUnit.MONTH:
            a, b = self._local(left, sort), self._local(right, sort)
            assert isinstance(a, date) and isinstance(b, date)
            return _months_between(a, b)
        if isinstance(sort, DateSort):
            assert isinstance(left, date) and isinstance(right, date)
            # A `Date` difference is in MONTH, above, or DAY (`_CANONICAL`).
            return (left - right).days
        assert isinstance(left, datetime) and isinstance(right, datetime)
        elapsed = left - right
        micros = elapsed // timedelta(microseconds=1)
        if unit is TimeUnit.MICROSECOND:
            return micros
        return math.trunc(Fraction(micros, _DAY_MICROS))

    def _date_trunc(self, value: Value, unit: TimeUnit, sort: Sort) -> Value:
        if isinstance(sort, TimeSort):
            # A time of day is truncated to a unit of fixed length (`_TRUNC_UNITS`).
            assert isinstance(value, time)
            length = MICROSECONDS[unit]
            return _time_of(_micros(value) // length * length)
        local = self._local(value, sort)
        if isinstance(sort, DateSort):
            assert isinstance(local, date)
            return _trunc_datetime(datetime.combine(local, time()), unit).date()
        assert isinstance(local, datetime)
        return self._instant(_trunc_datetime(local, unit), sort)

    def _extract(self, value: Value, part: DatePart, sort: Sort) -> int:
        local = self._local(value, sort)
        match part:
            case DatePart.YEAR:
                return local.year
            case DatePart.QUARTER:
                return (local.month - 1) // 3 + 1
            case DatePart.MONTH:
                return local.month
            case DatePart.DAY:
                return local.day
            case DatePart.DOW:
                return (local.weekday() + 1) % 7
            case DatePart.DOY:
                return local.timetuple().tm_yday
            case DatePart.HOUR:
                return local.hour
            case DatePart.MINUTE:
                return local.minute
            case DatePart.SECOND:
                return local.second
            case DatePart.MICROSECOND:
                return local.microsecond
        raise TypeError(part)


def _settings(term: Term) -> Iterator[tuple[str, str]]:
    """The fields of `term` that are not subterms, as options: what selects its
    operation besides its arguments, such as `DateAdd`'s unit."""
    for field in dataclasses.fields(term):  # type: ignore[arg-type]
        value = getattr(term, field.name)
        match value:
            case Term() | tuple():
                pass  # subterms, the arguments
            case Enum():
                yield field.name, value.name
            case Sort():
                yield field.name, repr(value)
            case _:
                raise TypeError(f"no option for {field.name} = {value!r}")


@per_term
def _read_indices(term: Term) -> tuple[int, ...]:
    """The de Bruijn indices of the variables `term` reads, in order (`dangling`)."""
    return tuple(sorted(dangling(term)))


def _minus(a: int, b: int) -> int:
    return max(0, a - b)


# ---- join plans ----


@dataclass(frozen=True, slots=True)
class _Bound:
    """A variable bound to one value: `[x ≡ s]`."""

    value: Term


@dataclass(frozen=True, slots=True)
class _Range:
    """A copy index bound to a range: `[lo ≤ c]·[c ≤ hi]`."""

    low: Term
    high: Term


@dataclass(frozen=True, slots=True)
class Probe:
    """An index lookup of a table atom's rows by `columns`, at the values of `others`,
    a known member of each column's value class; a column whose class holds a `=`
    finds nothing at NULL, any other the rows holding NULL (design/normalize.md §6)."""

    table: tuple[str, ...]
    columns: tuple[int, ...]
    others: tuple[Term, ...]
    strict: tuple[bool, ...]


@dataclass(frozen=True, slots=True)
class Generated:
    """Variables bound to the rows a factor of `product` generates, probed when it
    can be."""

    factor: Term
    probe: Probe | None
    product: Term


Binder = _Bound | _Range | Generated


@dataclass(frozen=True, slots=True)
class Stage:
    """One stage of a join's plan: the conjuncts applied there, each with its owner,
    the tolerated factor it is a conjunct of or None for one that prunes, then the
    binder of the variables `bound`; the last stage binds nothing."""

    ready: tuple[Term, ...]
    owners: tuple[Term | None, ...]
    binder: Binder | None
    bound: tuple[int, ...]


def _plan(
    product: Term, width: int, wanted: Levels, tolerated: frozenset[Term]
) -> tuple[Stage, ...]:
    """The join's plan for `product` whose variables at `wanted` are unbound, in an
    env of `width`: at each stage the conjuncts that read no unbound variable, then
    the factor that binds some. The conjuncts of a `tolerated` factor, which `near`
    lets fail, are kept out of every binder and probe. It depends on which variables
    are bound, not on their values nor on a database, so it is kept on the term
    (design/normalize.md §6)."""
    return memo(
        product,
        (_plan, width, wanted, tolerated),
        lambda: _stages(product, width, wanted, tolerated),
    )


def _stages(
    product: Term, width: int, wanted: Levels, tolerated: frozenset[Term]
) -> tuple[Stage, ...]:
    args = product.args if isinstance(product, UMul) else (product,)
    owned = [(g, f if f in tolerated else None) for f in args for g in conjuncts(f)]
    stages: list[Stage] = []
    pending = list(range(len(owned)))
    unbound = frozenset(wanted)
    while True:
        ready = [i for i in pending if not _reads(owned[i][0], width, unbound)]
        pending = [i for i in pending if i not in ready]
        applied = tuple(owned[i][0] for i in ready)
        owners = tuple(owned[i][1] for i in ready)
        if not unbound:
            stages.append(Stage(applied, owners, None, ()))
            break
        joined = frozenset(wanted) - unbound
        firm: list[Term] = []
        for g, owner in (owned[i] for i in pending):
            support = g if owner is None else _support(g)
            if support is not None:
                firm.append(support)
        binder, used, bound = _binder(firm, width, unbound, joined, product)
        stages.append(Stage(applied, owners, binder, bound))
        pending = [i for i in pending if all(owned[i][0] is not u for u in used)]
        unbound -= set(bound)
    return tuple(stages)


def _support(factor: Term) -> Term | None:
    """A factor that binds the variables a tolerated `factor` binds, positive wherever
    it is: `a + b` for `a ∸ b` and `min(a, b)`, so the values where the difference is
    0 are reached too. None for any other tolerated factor, which neither binds nor
    probes."""
    match factor:
        case UMonus(left=left, right=right) | UMin(left=left, right=right):
            return UAdd((left, right))
    return None


def conjuncts(factor: Term) -> tuple[Term, ...]:
    """`[φ ∧ ψ]` as `[φ]·[ψ]`, equal under Kleene's tables: each conjunct a factor of
    its own, which filters once its variables are bound and may probe
    (design/normalize.md §6)."""
    match factor:
        case Indicator(cond=And3(args=args)):
            return tuple(g for a in args for g in conjuncts(Indicator(a)))
    return (factor,)


def _reads(term: Term, width: int, levels: frozenset[int]) -> bool:
    """Whether `term`, in an env of `width`, reads a variable at `levels`."""
    return any(mentions(term, width - 1 - v) for v in levels)


def _binder(
    pending: list[Term],
    width: int,
    unbound: frozenset[int],
    joined: frozenset[int],
    product: Term,
) -> tuple[Binder, list[Term], tuple[int, ...]]:
    """One factor that binds unbound variables and reads no other unbound one: a
    binding `[x ≡ s]` or a copy range first, which give one value or a range, then a
    generator, one that a pending equality ties to variables the join has bound
    (`joined`) first, then to an outer row, then to a constant (`_tie`), so the join
    looks its rows up along its equalities instead of taking a product
    (design/normalize.md §6). Returns the binder, the factors used, and the variables
    bound."""
    for v in sorted(unbound):
        index = width - 1 - v
        others = unbound - {v}
        for f in pending:
            s = bound_value(f, index)
            if s is not None and not _reads(s, width, others):
                return _Bound(s), [f], (v,)
        found = copy_range(pending, index)
        if found is not None:
            low, high, used = found
            if not (_reads(low, width, others) or _reads(high, width, others)):
                return _Range(low, high), list(used), (v,)
    generators: list[tuple[Generated, tuple[int, ...]]] = []
    for f in pending:
        match f:
            case Indicator() | UNot():
                continue  # conditions bind one variable at a time, above
        gives = tuple(sorted(v for v in unbound if binds(f, width - 1 - v)))
        if gives and not _reads(f, width, unbound - set(gives)):
            probe = _probe(f, gives, pending, width, unbound, joined)
            generators.append((Generated(f, probe, product), gives))
    if generators:
        generated, gives = min(
            generators, key=lambda g: _tie(g[0].probe, width, joined)
        )
        return generated, [generated.factor], gives
    raise ValueError(f"no factor of {product} binds the variables at {sorted(unbound)}")


def _probe(
    generator: Term,
    gives: tuple[int, ...],
    pending: list[Term],
    width: int,
    unbound: frozenset[int],
    joined: frozenset[int],
) -> Probe | None:
    """The index lookup of a table atom `R(x)` by every column of `x` whose value class
    is known: a class of the terms the pending equalities equate, row equalities
    column by column, holding a term that reads no unbound variable, the one most tied
    to the join taken as the column's value (`_tied`); None when no column is known
    (design/normalize.md §6). The equalities still filter the rows found."""
    match generator, gives:
        case Rel(table=table, arg=BVar() as x), (_,):
            pass
        case _:
            return None
    classes = _classes(pending)
    columns: list[int] = []
    others: list[Term] = []
    strict: list[bool] = []
    assert isinstance(x.sort, TupleSort)
    for c in range(len(x.sort.columns)):
        cell = Attr(x, c)
        found = classes.get(cell)
        if found is None:
            continue
        members, has_strict = found
        known = [m for m in members if m is not cell and not _reads(m, width, unbound)]
        if known:
            columns.append(c)
            others.append(min(known, key=lambda m: _tied(m, width, joined)))
            strict.append(has_strict)
    if not columns:
        return None
    return Probe(table, tuple(columns), tuple(others), tuple(strict))


def _classes(factors: Sequence[Term]) -> dict[Term, tuple[tuple[Term, ...], bool]]:
    """The value classes of the equalities among `factors`, `[a ≡ b]` and `[a = b]`, a
    row equality's columns pair by pair, closed under transitivity: each term with
    its class's members, in the order first seen, and whether the class holds a `=`,
    under which a NULL in the class makes the product `0` (design/normalize.md §6)."""
    parent: dict[Term, Term] = {}
    strict: set[Term] = set()

    def find(t: Term) -> Term:
        parent.setdefault(t, t)
        while parent[t] is not t:
            parent[t] = parent[parent[t]]
            t = parent[t]
        return t

    edges: list[tuple[Term, Term, bool]] = []
    for g in factors:
        match g:
            case (
                Indicator(cond=EQ3(left=left, right=right) as cond)
                | Indicator(cond=NullSafeEQ(left=left, right=right) as cond)
            ):
                for a, b in column_pairs(left, right):
                    edges.append((a, b, isinstance(cond, EQ3)))
    for a, b, _ in edges:
        ra, rb = find(a), find(b)
        if ra is not rb:
            parent[ra] = rb
    for a, _, is_strict in edges:
        if is_strict:
            strict.add(find(a))
    members: dict[Term, list[Term]] = {}
    for t in parent:
        members.setdefault(find(t), []).append(t)
    return {t: (tuple(members[find(t)]), find(t) in strict) for t in parent}


def _tie(probe: Probe | None, width: int, joined: frozenset[int]) -> tuple[int, int]:
    """How a generator's rows are tied to the join so far: by the most tied of its
    looked-up values (`_tied`), `3` not looked up; then by more columns looked up
    (design/normalize.md §6)."""
    if probe is None:
        return 3, 0
    return min(_tied(o, width, joined) for o in probe.others), -len(probe.columns)


def _tied(term: Term, width: int, joined: frozenset[int]) -> int:
    """How a looked-up value is tied to the join: `0` read from the variables at
    `joined`, which the join has bound; `1` from an outer row, which finds the rows of
    that row alone; `2` a constant, which finds the same rows for every outer row."""
    if _reads(term, width, joined):
        return 0
    return 1 if dangling(term) else 2


def _index(env: Env, level: int) -> int:
    """The de Bruijn index, at the end of `env`, of the variable at `level`."""
    return len(env) - 1 - level


def assigned(env: Env, assignment: dict[int, Value]) -> Env:
    """`env` with the variables of `assignment` bound."""
    if not assignment:
        return env
    values = list(env)
    for level, value in assignment.items():
        values[level] = value
    return tuple(values)


def _bound(env: Env, wanted: Levels, row: Row) -> Env:
    return assigned(env, dict(zip(wanted, row)))


def closed(env: Env, wanted: Levels) -> Env:
    """`env` with the variables being computed marked as values, for cache keys."""
    values = list(env)
    for level in wanted:
        values[level] = ("open", level)
    return tuple(values)


# ---- scalar operations ----


def _arithmetic(term: Term, a: Value, b: Value) -> Value:
    if a is None or b is None:
        return None
    match term:
        case Add():
            return a + b
        case Sub():
            return a - b
        case Mul():
            return a * b
    if b == 0:
        _fail("division by zero")
    match term, term.sort:
        case Div(), FloatSort():
            return a / b
        case Mod(), FloatSort():
            return math.fmod(a, b)
        case Div(), IntSort():
            return math.trunc(Fraction(a) / Fraction(b))
        case Div(), _:
            return Fraction(a) / Fraction(b)
        case Mod(), _:
            return a - b * math.trunc(Fraction(a) / Fraction(b))
    raise TypeError(f"not arithmetic: {term}")


def _round(value: Value, digits: int, away: bool) -> Value:
    scale = Fraction(10) ** digits
    exact = Fraction(value) * scale
    whole = half_away(exact) if away else math.trunc(exact)
    result = Fraction(whole) / scale
    if isinstance(value, float):
        return float(result)
    if isinstance(value, int) and not isinstance(value, bool):
        return int(result)
    return result


_COMPARE = {
    EQ3: operator.eq,
    NEQ3: operator.ne,
    LT3: operator.lt,
    LTE3: operator.le,
    GT3: operator.gt,
    GTE3: operator.ge,
}


def compare(kind: type[Compare3], a: Value, b: Value) -> Value:
    """SQL comparison: UNKNOWN on NULL; row values left to right, stopping at the
    first pair that is not equal (design/uexpr.md §4.3)."""
    op = _COMPARE[kind]
    if isinstance(a, tuple) and isinstance(b, tuple):
        if kind in (EQ3, NEQ3):
            equal = _and3([compare(EQ3, x, y) for x, y in zip(a, b)])
            return equal if kind is EQ3 or equal is None else not equal
        for x, y in zip(a, b):
            if x is None or y is None:
                return None
            if x != y:
                return op(x, y)
        return op(0, 0)
    if a is None or b is None:
        return None
    return op(a, b)


def _and3(truths: Sequence[Value]) -> Value:
    """Kleene AND (design/uexpr.md §5.1): FALSE if any of `truths` is, else UNKNOWN
    (None) if any is, else TRUE."""
    if False in truths:
        return False
    return None if None in truths else True


def _or3(truths: Sequence[Value]) -> Value:
    """Kleene OR (design/uexpr.md §5.1): TRUE if any of `truths` is, else UNKNOWN
    (None) if any is, else FALSE."""
    if True in truths:
        return True
    return None if None in truths else False


def _same(a: Value, b: Value) -> bool:
    """`IS NOT DISTINCT FROM`, componentwise on rows."""
    if isinstance(a, tuple) and isinstance(b, tuple):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if a is None or b is None:
        return a is None and b is None
    return a == b


def _aggregate(term: Term, bag: Bag) -> Value:
    values = [(v, c) for v, c in bag.items() if v is not None]
    if not values:
        return None
    match term:
        case Min():
            return min(v for v, _ in values)
        case Max():
            return max(v for v, _ in values)
        case Sum():
            total = _total(values)
            return int(total) if isinstance(values[0][0], int) else total
        case Avg():
            return _total(values) / sum(c for _, c in values)
    raise TypeError(f"not an aggregate: {term}")


def _total(values: list[tuple[Value, int]]) -> Value:
    """The sum of the non-NULL `values`, each times its count, exactly; over floats
    rounded to the nearest double, ±∞ past the largest, as IEEE 754 rounds (and as
    `math.fsum` does where it does not raise on an overflow along the way). A sum
    with an infinite float is IEEE 754's."""
    if isinstance(values[0][0], float):
        if not all(math.isfinite(v) for v, _ in values):
            return sum(v * c for v, c in values)
        return _double(sum((Fraction(v) * c for v, c in values), Fraction(0)))
    return sum((Fraction(v) * c for v, c in values), Fraction(0))


# Half a unit past the largest double: an exact value from here up rounds to ∞.
_OVERFLOW = Fraction(2**1024 - 2**970)


def _double(exact: Fraction) -> float:
    """The double nearest `exact`, ±∞ past the largest."""
    if abs(exact) >= _OVERFLOW:
        return math.inf if exact > 0 else -math.inf
    return float(exact)


def _text(value: Value) -> str:
    """The canonical text of a value: injective, not any dialect's format."""
    match value:
        case str():
            return value
        case bool():
            return "true" if value else "false"
        case Fraction():
            return (
                f"{value.numerator}/{value.denominator}"
                if value.denominator != 1
                else str(value.numerator)
            )
        case datetime():
            return value.isoformat(sep=" ")
        case date() | time():
            return value.isoformat()
        case int() | float():
            return repr(value)
    raise TypeError(f"not a value: {value!r}")


_DAY_MICROS = MICROSECONDS[TimeUnit.DAY]


def _micros(value: time) -> int:
    """The microseconds from midnight to the time of day `value`."""
    return (
        value.hour * MICROSECONDS[TimeUnit.HOUR]
        + value.minute * MICROSECONDS[TimeUnit.MINUTE]
        + value.second * MICROSECONDS[TimeUnit.SECOND]
        + value.microsecond
    )


def _add_months(value: date, n: int) -> date | None:
    """`value` `n` months later, its day clamped to the month's last; None beyond
    the years Python's dates hold."""
    months = value.year * 12 + value.month - 1 + n
    year, month = divmod(months, 12)
    if not MINYEAR <= year <= MAXYEAR:
        return None
    day = min(value.day, calendar.monthrange(year, month + 1)[1])
    return value.replace(year=year, month=month + 1, day=day)


def _shifted(value: date, delta: timedelta) -> date | None:
    """`value + delta`, or None beyond the dates Python's dates hold."""
    if isinstance(value, datetime):
        naive = value.replace(tzinfo=None)
        fits = datetime.min - naive <= delta <= datetime.max - naive
    else:
        fits = date.min - value <= delta <= date.max - value
    return value + delta if fits else None


def _time_of(micros: int) -> time:
    """The time of day `micros` microseconds after midnight."""
    hour, rest = divmod(micros, MICROSECONDS[TimeUnit.HOUR])
    minute, rest = divmod(rest, MICROSECONDS[TimeUnit.MINUTE])
    second, micro = divmod(rest, MICROSECONDS[TimeUnit.SECOND])
    return time(hour, minute, second, micro)


def _months_between(left: date, right: date) -> int:
    """Whole months from `right` to `left`, truncated toward zero."""
    months = (left.year - right.year) * 12 + left.month - right.month

    def rest(value: date) -> tuple[int, ...]:
        if isinstance(value, datetime):
            return (
                value.day,
                value.hour,
                value.minute,
                value.second,
                value.microsecond,
            )
        return (value.day,)

    if months > 0 and rest(left) < rest(right):
        months -= 1
    elif months < 0 and rest(left) > rest(right):
        months += 1
    return months


def _trunc_datetime(value: datetime, unit: TimeUnit) -> datetime:
    match unit:
        case TimeUnit.YEAR:
            return datetime(value.year, 1, 1)
        case TimeUnit.QUARTER:
            return datetime(value.year, (value.month - 1) // 3 * 3 + 1, 1)
        case TimeUnit.MONTH:
            return datetime(value.year, value.month, 1)
        case TimeUnit.WEEK:
            day = datetime(value.year, value.month, value.day)
            return day - timedelta(days=day.weekday())
        case TimeUnit.DAY:
            return datetime(value.year, value.month, value.day)
        case TimeUnit.HOUR:
            return value.replace(minute=0, second=0, microsecond=0)
        case TimeUnit.MINUTE:
            return value.replace(second=0, microsecond=0)
        case TimeUnit.SECOND:
            return value.replace(microsecond=0)
        case TimeUnit.MILLISECOND:
            length = MICROSECONDS[TimeUnit.MILLISECOND]
            return value.replace(microsecond=value.microsecond // length * length)
        case TimeUnit.MICROSECOND:
            return value
