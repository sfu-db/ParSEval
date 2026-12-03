"""The stages of a SELECT with aggregates or window functions (design/uexpr.md §9): the
FROM/WHERE stage `F`, the groups `G`, and the window functions over their rows; and
the term helpers the query translator shares with them.

Aggregate calls, group columns and window functions are values that hold terms over
the row of a stage; `map_terms` carries them through regrouping, and `build` makes
their term once the stage they read is known.
"""

from __future__ import annotations

import functools
import itertools
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import ClassVar, Protocol, Self

from sqlglot import exp

from parseval.ir.binding import abstract, fresh, instantiate
from parseval.ir.sorts import FLOAT, INT, ScalarSort, TupleSort
from parseval.ir.structure import before, conjunction, disjunction
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    Add,
    Aggregate,
    App,
    Attr,
    Avg,
    Case,
    Cast,
    Const,
    Count,
    Div,
    FVar,
    Indicator,
    IsNull,
    Lam,
    Max,
    Min,
    Mod,
    Mul,
    Not3,
    Null,
    NullSafeEQ,
    Scalar,
    Sigma,
    Squash,
    Sub,
    Sum,
    Term,
    TieBreak,
    Tuple,
    UninterpretedFunc,
)
from parseval.sql import catalog
from parseval.sql.coercion import scalar
from parseval.sql.errors import Feature, UnsupportedError, check_args
from parseval.sql.expressions import (
    Expressions,
    plus,
    product,
    sigma,
)

Move = Callable[[Term], Term]

# ---- term helpers -------------------------------------------------------------------


def same(left: Term, right: Term) -> Term:
    return Indicator(NullSafeEQ(left, right))


def row_sort(terms: Sequence[Term]) -> TupleSort:
    return TupleSort(tuple(scalar(term) for term in terms))


def _move(term: Term, row: FVar, target: Term) -> Term:
    """`term`, over `row`, read at `target` instead."""
    return instantiate(abstract(row, term), target)


# ---- rows of a stage ----------------------------------------------------------------


@dataclass(frozen=True)
class Rows:
    """How a term ranges over the rows `y` of a bag: each row with its multiplicity
    `P(y)`, or each of its copies `c` when positions matter (design/uexpr.md §5.3).
    `‖P(y)‖` generates `y` in the second case (design/normalize.md §4.3)."""

    generator: Term
    within: tuple[Term, ...]
    copy: FVar | None

    def total(self, body: Sequence[Term]) -> Term:
        """`body` over the rows: `P(y) · body`, or `‖P(y)‖ · Σ_c [1 ≤ c ≤ m(y)] · body`."""
        if self.copy is None:
            return product([self.generator, *body])
        copies = sigma([self.copy], product([*self.within, *body]))
        return product([self.generator, copies])


def rows(bag: Lam, row: Term, copies: bool) -> Rows:
    if not copies:
        return Rows(App(bag, row), (), None)
    copy = fresh(INT, "c")
    return Rows(Squash(App(bag, row)), tuple(_within(bag, row, copy)), copy)


def _within(bag: Lam, row: Term, copy: Term) -> list[Term]:
    """`[1 ≤ c] · [c ≤ m(w)]`: `copy` is one of the `m(w)` copies of `row` in `bag`."""
    assert isinstance(row.sort, TupleSort)
    u = fresh(row.sort, "u")
    copies = Count(abstract(u, product([App(bag, u), same(u, row)])))
    return [Indicator(LTE3(Const(1, INT), copy)), Indicator(LTE3(copy, copies))]


# ---- aggregate calls ----------------------------------------------------------------

AGGREGATES: dict[type[exp.Expr], type[Aggregate]] = {
    exp.Count: Count,
    exp.Sum: Sum,
    exp.Avg: Avg,
    exp.Min: Min,
    exp.Max: Max,
}


@dataclass(frozen=True)
class AggregateCall(ABC):
    """An aggregate call over the bag of its `values` (none for COUNT(*)), with a
    FILTER `condition` and DISTINCT. Terms are over the row of the stage it reads."""

    values: tuple[Term, ...]
    condition: Term | None
    distinct: bool

    @property
    @abstractmethod
    def sort(self) -> ScalarSort: ...

    @abstractmethod
    def close(self, bag: Lam) -> Term:
        """The aggregate of `bag`."""

    def map_terms(self, f: Move) -> Self:
        return replace(
            self,
            values=tuple(map(f, self.values)),
            condition=None if self.condition is None else f(self.condition),
        )

    def total(self, y: FVar, rows: Rows, body: Sequence[Term], at_y: Move) -> Term:
        """The aggregate over the rows `y` where `body` holds."""
        if self.condition is not None:
            body = [*body, Indicator(at_y(self.condition))]
        if not self.values:
            return Count(abstract(y, rows.total(body)))
        values = [at_y(value) for value in self.values]
        element = values[0] if len(values) == 1 else Tuple(tuple(values))
        v = fresh(element.sort, "v")
        total: Term = Sigma(abstract(y, rows.total([*body, same(v, element)])))
        return self.close(abstract(v, Squash(total) if self.distinct else total))


@dataclass(frozen=True)
class Interpreted(AggregateCall):
    """COUNT, SUM, AVG, MIN or MAX: an IR aggregate."""

    kind: type[Aggregate]

    @property
    def sort(self) -> ScalarSort:
        sort = self.kind.result_sort(self.values[0].sort) if self.values else INT
        assert isinstance(sort, ScalarSort)
        return sort

    def close(self, bag: Lam) -> Term:
        return self.kind(bag)


@dataclass(frozen=True)
class Uninterpreted(AggregateCall):
    """Any other aggregate (design/uexpr.md §5.9): a function of its `direct`
    arguments and its bag; an ORDER BY inside the call adds its keys to the values
    and an `("order", …)` option per key."""

    name: str
    direct: tuple[Term, ...]
    options: tuple[tuple[str, str], ...]
    result: ScalarSort

    @property
    def sort(self) -> ScalarSort:
        return self.result

    def map_terms(self, f: Move) -> Self:
        return replace(super().map_terms(f), direct=tuple(map(f, self.direct)))

    def close(self, bag: Lam) -> Term:
        return UninterpretedFunc(
            self.name, (*self.direct, bag), self.result, self.options
        )


def closure(
    start: set[int] | frozenset[int],
    determining: Sequence[Sequence[frozenset[int]]],
    equalities: Sequence[tuple[int, int | None]],
) -> frozenset[int]:
    """The columns, by position, with one value wherever the columns `start` each have
    one: closed under the dependencies that hold in every row, a column equal to one
    of them or to a constant (`equalities`, `(i, None)`), and a column a set of them
    determines (`determining`, for each column its determinants) (design/uexpr.md
    §9)."""
    found = set(start) | {i for i, j in equalities if j is None}
    pairs = [(i, j) for i, j in equalities if j is not None]
    while True:
        more = (
            {j for i, j in pairs if i in found}
            | {i for i, j in pairs if j in found}
            | {i for i, keys in enumerate(determining) if any(k <= found for k in keys)}
        )
        if more <= found:
            return frozenset(found)
        found |= more


def aggregate_call(
    node: exp.Expr, expressions: Expressions, stored: bool = False
) -> AggregateCall:
    """An aggregate call, possibly with FILTER, DISTINCT, an ORDER BY inside, or
    WITHIN GROUP; its terms are translated by `expressions`, its values as the system
    stores them where they are `stored` (design/dialects.md §6.5)."""
    condition = None
    if isinstance(node, exp.Filter):
        condition = expressions.condition(node.expression.this)
        node = node.this
    typed, order_by = node, None
    if isinstance(node, exp.WithinGroup):
        node, order_by = node.this, node.expression
    assert isinstance(node, exp.Func)
    kind = AGGREGATES.get(type(node))
    arguments = [] if kind is not None else catalog.arguments(node)
    if kind is not None:
        value = node.this
    elif order_by is not None or not arguments:
        value = None  # WITHIN GROUP: every argument is direct
    else:
        value = arguments.pop(0)
    if isinstance(value, exp.Order):
        value, order_by = value.this, value
    distinct = isinstance(value, exp.Distinct)
    if isinstance(value, exp.Distinct):
        nodes = list(value.expressions)
    else:
        nodes = [] if value is None or isinstance(value, exp.Star) else [value]
    ordered = list(order_by.expressions) if order_by is not None else []
    value = expressions.stored if stored else expressions.translate
    values = tuple(value(n) for n in [*nodes, *(o.this for o in ordered)])
    if kind is not None:
        if len(values) > 1:
            raise UnsupportedError(Feature.AGGREGATE, node.sql())
        values = tuple(expressions.aggregand(v, kind) for v in values)
        return Interpreted(values, condition, distinct, kind)
    result = catalog.result_sort(typed)
    direct = tuple(expressions.translate(argument) for argument in arguments)
    options = (
        *catalog.options(node),
        *(("order", _direction(o)) for o in ordered),
    )
    return Uninterpreted(
        values, condition, distinct, catalog.name(node), direct, options, result
    )


def _direction(ordered: exp.Ordered) -> str:
    desc = "DESC" if ordered.args.get("desc") else "ASC"
    return f"{desc} NULLS {'FIRST' if ordered.args.get('nulls_first') else 'LAST'}"


# ---- grouping -----------------------------------------------------------------------


def grouping_sets(
    group: exp.Group | None, key_index: Callable[[exp.Expr], int]
) -> list[frozenset[int]]:
    """The grouping sets of GROUP BY, as sets of key indices: the cross product of
    its items, where a plain key is one set, ROLLUP(a, b) the sets (a, b), (a), (),
    CUBE every subset, and GROUPING SETS its list. Without GROUP BY there is one,
    empty set."""
    if group is None:
        return [frozenset()]
    # ROLLUP, CUBE and GROUPING SETS are items; WITH ROLLUP, GROUP BY ALL and
    # GROUP BY DISTINCT are not read.
    check_args(group, ("expressions",))
    factors: list[list[frozenset[int]]] = []
    for item in group.expressions:
        if isinstance(item, (exp.Rollup, exp.Cube)):
            keys = [key_index(key) for key in item.expressions]
            sizes = range(len(keys), -1, -1)
            factors.append(
                [frozenset(keys[:n]) for n in sizes]
                if isinstance(item, exp.Rollup)
                else [
                    frozenset(c) for n in sizes for c in itertools.combinations(keys, n)
                ]
            )
        elif isinstance(item, exp.GroupingSets):
            factors.append(
                [
                    frozenset(
                        key_index(key)
                        for key in (s.expressions if isinstance(s, exp.Tuple) else [s])
                    )
                    for s in item.expressions
                ]
            )
        else:
            factors.append([frozenset({key_index(item)})])
    return [frozenset().union(*sets) for sets in itertools.product(*factors)]


class GroupColumn(Protocol):
    """A column of the group row that is no key: its value per grouping set."""

    @property
    def sort(self) -> ScalarSort: ...

    def build(self, groups: Groups, keys: frozenset[int]) -> Term: ...


@dataclass(frozen=True)
class AggregateColumn:
    """An aggregate over the rows `y` of `F` in the group of `x`:
    `Agg(λv. Σ_y F(y) · [kᵢ(y) ≡ kᵢ(x)]… · [v ≡ e(y)])`, one factor per key of the
    grouping set."""

    call: AggregateCall

    @property
    def sort(self) -> ScalarSort:
        return self.call.sort

    def build(self, groups: Groups, keys: frozenset[int]) -> Term:
        y = fresh(groups.row.sort, "y")

        def at_y(term: Term) -> Term:
            return _move(term, groups.row, y)

        body = [same(at_y(groups.keys[i]), groups.keys[i]) for i in sorted(keys)]
        return self.call.total(y, rows(groups.stage, y, False), body, at_y)


@dataclass(frozen=True)
class GroupingBits:
    """`GROUPING(…)`: per grouping set, a bit for each argument, 1 when it is not
    grouped, the first argument the most significant."""

    indices: tuple[int, ...]

    @property
    def sort(self) -> ScalarSort:
        return INT

    def build(self, groups: Groups, keys: frozenset[int]) -> Term:
        bits = [index not in keys for index in self.indices]
        return Const(sum(bit << i for i, bit in enumerate(reversed(bits))), INT)


@dataclass
class Groups:
    """The grouping of one SELECT (design/uexpr.md §9). `stage` is its FROM/WHERE stage
    `F = λx. …`; expressions are first translated over the row `x`, then `regroup`
    rewrites them over the group row `g = (keys, other columns, group columns)`.
    A group column stands as a placeholder until then; calls with equal translated
    specs share one. An other column is one that keys of every grouping set
    determine, so no branch NULLs it and no group splits by it: for each column of
    `x`, `determining` holds the keys of its FROM item, as positions of `x`, a primary
    key (PostgreSQL uses only those), or the empty key of an item of at most one
    row; a column every row has equal to a grouped one, or to a constant
    (`equalities`), is grouped too. Any other column is a bare column, unsupported
    (design/uexpr.md §9)."""

    stage: Lam
    row: FVar
    plain: Expressions
    sources: set[str]
    determining: tuple[tuple[frozenset[int], ...], ...]
    equalities: tuple[tuple[int, int | None], ...]
    within: tuple[tuple[int, int], ...]
    keys: list[Term] = field(default_factory=list)
    sets: list[frozenset[int]] = field(default_factory=list)
    columns: dict[FVar, GroupColumn] = field(default_factory=dict)

    def key_index(self, node: exp.Expr) -> int:
        term = self.plain.translate(node)
        if term not in self.keys:
            self.keys.append(term)
        return self.keys.index(term)

    def aggregate(self, node: exp.Expr) -> Term:
        """The placeholder of an aggregate or GROUPING call."""
        column: GroupColumn
        if isinstance(node, exp.Grouping):
            indices = tuple(
                self.keys.index(self.plain.translate(arg)) for arg in node.expressions
            )
            column = GroupingBits(indices)
        else:
            names = [column.table for column in node.find_all(exp.Column)]
            if names and not any(name in self.sources for name in names):
                raise UnsupportedError(
                    Feature.AGGREGATE,
                    f"aggregate over an outer query's columns: {node.sql()}",
                )
            column = AggregateColumn(aggregate_call(node, self.plain))
        for placeholder, known in self.columns.items():
            if known == column:
                return placeholder
        placeholder = fresh(column.sort, "a")
        self.columns[placeholder] = column
        return placeholder

    def _determined(self, term: Term) -> bool:
        """Whether the column `term` of `x` has one value in each group of every
        grouping set (`_grouped`)."""
        if not (isinstance(term, Attr) and term.row == self.row):
            return False
        return all(term.index in self._grouped(s) for s in self.sets)

    def _column(self, key: Term) -> int | None:
        """The column of `x` a grouping key equals in every row: the column itself,
        or the one `COALESCE(a, b)` reads where `b` equals `a` wherever `b` is not
        NULL, as a USING column of an inner or outer join is (design/uexpr.md §9)."""
        match key:
            case Attr(row=row, index=index) if row == self.row:
                return index
            case Case(
                branches=((Not3(arg=IsNull(arg=Attr() as a)), Attr() as same_a),),
                default=Attr() as b,
            ) if a == same_a:
                i, j = self._column(a), self._column(b)
                if i is None or j is None:
                    return None
                if self._under(j, i):
                    return i
                if self._under(i, j):
                    return j
        return None

    def _under(self, b: int, a: int) -> bool:
        """Whether column `b` equals column `a` wherever `b` is not NULL: `(b, a)` is
        `within`, or every row has them equal (`closure` of the equalities)."""
        pairs = [(i, j) for i, j in self.equalities if j is not None]
        return (b, a) in self.within or a in closure({b}, (), pairs)

    def _grouped(self, keys: frozenset[int]) -> frozenset[int]:
        """The columns of `x` with one value in each group of the grouping set `keys`:
        the closure of the columns it groups by under the dependencies that hold in
        every row, a column equal to one of them or to a constant, and a column a set
        of them determines, by a key (`determining`)."""
        start = {
            found
            for found in (self._column(self.keys[i]) for i in keys)
            if found is not None
        }
        return closure(start, self.determining, self.equalities)

    def _shared(self, term: Term) -> Term:
        """The value of the column `term` every row of the stage shares, the group of
        the empty grouping set: `Scalar` of its distinct values, NULL without rows
        (design/uexpr.md §9)."""
        t = fresh(TupleSort((scalar(term),)), "t")
        rows = product([App(self.stage, self.row), same(t, Tuple((term,)))])
        return Scalar(abstract(t, Squash(sigma([self.row], rows))))

    def regroup(self, outputs: Outputs) -> tuple[FVar, Lam, Outputs]:
        """The group row `g`, the groups `G = λg. G_S₁(g) + …` (one branch per grouping
        set), and `outputs` over `g`: a subterm equal to a key becomes the key's
        column, a placeholder its column, and any other column of `x` a column of its
        own."""
        others: list[Term] = []
        used: list[FVar] = []

        def leaf(term: Term) -> bool:
            return (
                (isinstance(term, FVar) and term in self.columns)
                or term in self.keys
                or (isinstance(term, Attr) and term.row == self.row)
            )

        def collect(term: Term) -> Term:
            if isinstance(term, FVar) and term in self.columns:
                if term not in used:
                    used.append(term)
            elif term not in self.keys and term not in others:
                others.append(term)
            return term

        outputs.map_terms(functools.partial(_rewrite, leaf=leaf, replace=collect))
        bare = [other for other in others if not self._determined(other)]
        if bare:
            raise UnsupportedError(
                Feature.AGGREGATE,
                f"a column neither grouped nor aggregated, with no key: {bare[0]}",
            )

        def items(keys: frozenset[int]) -> list[Term]:
            values = [
                key if i in keys else Null(scalar(key))
                for i, key in enumerate(self.keys)
            ]
            built = [self.columns[p].build(self, keys) for p in used]
            shared = others if keys else [self._shared(other) for other in others]
            return [*values, *shared, *built]

        sorts = (
            *(scalar(key) for key in self.keys),
            *(scalar(other) for other in others),
            *(self.columns[p].sort for p in used),
        )
        g = fresh(TupleSort(sorts), "g")
        branches: list[Term] = []
        for keys in self.sets:
            binding = same(g, Tuple(tuple(items(keys))))
            if keys:
                bound = product([App(self.stage, self.row), binding])
                binding = Squash(sigma([self.row], bound))
            branches.append(binding)
        groups = abstract(g, plus(branches))

        def column_of(term: Term) -> Term:
            if isinstance(term, FVar) and term in self.columns:
                return Attr(g, len(self.keys) + len(others) + used.index(term))
            if term in self.keys:
                return Attr(g, self.keys.index(term))
            return Attr(g, len(self.keys) + others.index(term))

        rewrite = functools.partial(_rewrite, leaf=leaf, replace=column_of)
        return g, groups, outputs.map_terms(rewrite)


def _rewrite(term: Term, leaf: Callable[[Term], bool], replace: Move) -> Term:
    """`term` with each outermost subterm that is a `leaf` replaced."""
    memo: dict[int, Term] = {}

    def go(term: Term) -> Term:
        done = memo.get(id(term))
        if done is None:
            if leaf(term):
                done = replace(term)
            else:
                done = term.rebuild(tuple(go(child) for child in term.children))
            memo[id(term)] = done
        return done

    return go(term)


# ---- the terms a staged SELECT computes -----------------------------------------


@dataclass(frozen=True)
class Outputs:
    """The SELECT list (with hidden ORDER BY columns), the HAVING conditions and the
    window function calls of a staged SELECT, over the row of the stage they read."""

    wide: tuple[Term, ...]
    conditions: tuple[Term, ...]
    windows: tuple[Window, ...]

    def map_terms(self, f: Move) -> Outputs:
        return Outputs(
            tuple(map(f, self.wide)),
            tuple(map(f, self.conditions)),
            tuple(window.map_terms(f) for window in self.windows),
        )

    @property
    def positional(self) -> bool:
        return any(window.positional for window in self.windows)

    def evaluate(self, bag: Lam, row: FVar, copy: FVar | None) -> Outputs:
        """The outputs with each window function built at the current row `row` of
        `bag` (at copy `copy`) in place of its placeholder."""
        outputs = self
        for window in self.windows:
            built = window.build(_Partition(window, bag, row, copy))
            outputs = Outputs(
                tuple(_move(t, window.placeholder, built) for t in outputs.wide),
                tuple(_move(t, window.placeholder, built) for t in outputs.conditions),
                outputs.windows,
            )
        return outputs


# ---- windows ------------------------------------------------------------------------


@dataclass(frozen=True)
class Bound:
    """A frame bound or a LAG/LEAD shift: `amount` positions before (`preceding`) or
    after the current row; no amount is UNBOUNDED."""

    amount: Term | None
    preceding: bool

    def at(self, position: Term) -> Term:
        assert self.amount is not None
        return (Sub if self.preceding else Add)(position, self.amount)

    def map_terms(self, f: Move) -> Bound:
        return replace(self, amount=None if self.amount is None else f(self.amount))


CURRENT_ROW = Bound(Const(0, INT), False)


@dataclass(frozen=True)
class Frame:
    """A window frame: ROWS (positions) or RANGE (peers), from `start` to `end`. The
    default is RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW."""

    rows: bool = False
    start: Bound = Bound(None, True)
    end: Bound = CURRENT_ROW


def frame(spec: exp.Expr | None, expressions: Expressions) -> Frame:
    """A frame clause: ROWS with any bounds, or RANGE from UNBOUNDED PRECEDING to
    CURRENT ROW or UNBOUNDED FOLLOWING; other frames are unsupported."""
    if spec is None:
        return Frame()

    def bound(key: str, default: str) -> Bound:
        value = spec.args.get(key) or default
        preceding = spec.text(f"{key}_side").upper() == "PRECEDING"
        if isinstance(value, exp.Expr):
            return Bound(expressions.translate(value, INT), preceding)
        if value.upper() == "UNBOUNDED":
            return Bound(None, preceding)
        return CURRENT_ROW

    kind = spec.text("kind").upper()
    result = Frame(
        kind == "ROWS", bound("start", "CURRENT ROW"), bound("end", "CURRENT ROW")
    )
    supported = kind == "ROWS" or (
        kind == "RANGE"
        and result.start == Bound(None, True)
        and result.end in (CURRENT_ROW, Bound(None, False))
    )
    if spec.args.get("exclude") or not supported:
        raise UnsupportedError(Feature.WINDOW, f"window frame: {spec.sql()}")
    return result


@dataclass(frozen=True)
class Over:
    """The window of a call: partition, ORDER BY keys and their (desc, nulls_first)."""

    partition: tuple[Term, ...]
    keys: tuple[Term, ...]
    order: tuple[tuple[bool, bool], ...]

    def map_terms(self, f: Move) -> Over:
        return replace(
            self, partition=tuple(map(f, self.partition)), keys=tuple(map(f, self.keys))
        )


@dataclass(frozen=True)
class Window(ABC):
    """A window function call (design/uexpr.md §9): a scalar term over the current row
    `w` of the window input `P`. Its terms are over the row of `F`, regrouped over
    the group row like any expression; `placeholder` stands for it until `build`,
    and calls equal but for it are the same."""

    placeholder: FVar = field(compare=False)
    over: Over
    # The sort of a window function without arguments.
    RESULT: ClassVar[ScalarSort] = INT

    @property
    def positional(self) -> bool:
        """Whether copies of one row get different values (design/uexpr.md §5.3)."""
        return True

    def map_terms(self, f: Move) -> Self:
        return replace(self, over=self.over.map_terms(f))

    @abstractmethod
    def build(self, at: _Partition) -> Term: ...


@dataclass(frozen=True)
class AggregateWindow(Window):
    """An aggregate over the rows of its frame."""

    call: AggregateCall
    frame: Frame

    @property
    def positional(self) -> bool:
        return self.frame.rows

    def map_terms(self, f: Move) -> Self:
        return replace(super().map_terms(f), call=self.call.map_terms(f))

    def build(self, at: _Partition) -> Term:
        copy = at.rows.copy
        there = None if copy is None else at.position(at.y, copy)
        body = [*at.partition(at.y, at.row), *at.frame(self.frame, at.y, there)]
        return self.call.total(at.y, at.rows, body, at.at_y)


@dataclass(frozen=True)
class RankWindow(Window):
    """`RANK()`: one more than the rows before by the keys."""

    @property
    def positional(self) -> bool:
        return False

    def build(self, at: _Partition) -> Term:
        return at.rank()


@dataclass(frozen=True)
class DenseRankWindow(Window):
    """`DENSE_RANK()`: one more than the distinct key values before; without ORDER BY
    all rows are peers, one group, so it is 1."""

    @property
    def positional(self) -> bool:
        return False

    def build(self, at: _Partition) -> Term:
        if not self.over.keys:
            return Const(1, INT)
        u = fresh(row_sort(self.over.keys), "u")
        values = Tuple(tuple(at.at_y(k) for k in self.over.keys))
        ahead, _ = at.ordering(at.y, at.row)
        earlier = at.rows.total(
            [*at.partition(at.y, at.row), Indicator(ahead), same(u, values)]
        )
        count = Count(abstract(u, Squash(Sigma(abstract(at.y, earlier)))))
        return Add(count, Const(1, INT))


@dataclass(frozen=True)
class PercentRankWindow(Window):
    """`PERCENT_RANK()`: `(RANK() − 1) / (N − 1)`, 0 when `N = 1`."""

    RESULT: ClassVar[ScalarSort] = FLOAT

    @property
    def positional(self) -> bool:
        return False

    def build(self, at: _Partition) -> Term:
        n, one = at.size(), Const(1, INT)
        ratio = Div(Cast(Sub(at.rank(), one), FLOAT), Cast(Sub(n, one), FLOAT))
        return Case(((EQ3(n, one), Const(0.0, FLOAT)),), ratio)


@dataclass(frozen=True)
class CumeDistWindow(Window):
    """`CUME_DIST()`: the rows up to the last peer, over `N`."""

    RESULT: ClassVar[ScalarSort] = FLOAT

    @property
    def positional(self) -> bool:
        return False

    def build(self, at: _Partition) -> Term:
        ahead, peers = at.ordering(at.y, at.row)
        up_to = at.count(disjunction([ahead, conjunction(peers)]))
        return Div(Cast(up_to, FLOAT), Cast(at.size(), FLOAT))


@dataclass(frozen=True)
class RowNumberWindow(Window):
    """`ROW_NUMBER()`: the position of the current copy."""

    def build(self, at: _Partition) -> Term:
        return at.here


@dataclass(frozen=True)
class NtileWindow(Window):
    """`NTILE(n)`: the bucket of the current position among `N` rows split into `n`
    buckets whose sizes differ by at most one, the larger first."""

    buckets: Term

    def map_terms(self, f: Move) -> Self:
        return replace(super().map_terms(f), buckets=f(self.buckets))

    def build(self, at: _Partition) -> Term:
        one, here, total = Const(1, INT), at.here, at.size()
        q, r = Div(total, self.buckets), Mod(total, self.buckets)
        big = Mul(r, Add(q, one))
        first = Add(Div(Sub(here, one), Add(q, one)), one)
        rest = Div(Sub(Sub(here, big), one), q)
        return Case(((LTE3(here, big), first),), Add(Add(r, rest), one))


@dataclass(frozen=True)
class OffsetWindow(Window):
    """`LAG(e, n)` / `LEAD(e, n)`: the `e` of the copy `shift` positions away in the
    partition, NULL when there is none (design/uexpr.md §5.4)."""

    argument: Term
    shift: Bound

    def map_terms(self, f: Move) -> Self:
        return replace(
            super().map_terms(f),
            argument=f(self.argument),
            shift=self.shift.map_terms(f),
        )

    def build(self, at: _Partition) -> Term:
        assert at.rows.copy is not None
        there = at.position(at.y, at.rows.copy)
        target = Indicator(EQ3(there, self.shift.at(at.here)))
        u = fresh(TupleSort((scalar(self.argument),)), "u")
        value = same(u, Tuple((at.at_y(self.argument),)))
        body = at.rows.total([*at.partition(at.y, at.row), target, value])
        return Scalar(abstract(u, Sigma(abstract(at.y, body))))


@dataclass(frozen=True)
class FrameValueWindow(Window):
    """`FIRST_VALUE(e)`, `NTH_VALUE(e, n)` and `LAST_VALUE(e)`: the `e` of the copy of
    the frame with `n − 1` frame copies before it, or none after it (`last`)."""

    argument: Term
    nth: Term
    last: bool
    frame: Frame

    def map_terms(self, f: Move) -> Self:
        return replace(super().map_terms(f), argument=f(self.argument), nth=f(self.nth))

    def build(self, at: _Partition) -> Term:
        assert at.rows.copy is not None
        there = at.position(at.y, at.rows.copy)
        z = fresh(at.row.sort, "z")
        others = rows(at.bag, z, True)
        assert others.copy is not None
        elsewhere = at.position(z, others.copy)
        test = (GT3 if self.last else LT3)(elsewhere, there)
        beside = [
            *at.partition(z, at.row),
            *at.frame(self.frame, z, elsewhere),
            Indicator(test),
        ]
        around = Count(abstract(z, others.total(beside)))
        u = fresh(TupleSort((scalar(self.argument),)), "u")
        body = [
            *at.partition(at.y, at.row),
            *at.frame(self.frame, at.y, there),
            Indicator(EQ3(around, Sub(self.nth, Const(1, INT)))),
            same(u, Tuple((at.at_y(self.argument),))),
        ]
        return Scalar(abstract(u, Sigma(abstract(at.y, at.rows.total(body)))))


@dataclass(frozen=True)
class UninterpretedWindow(Window):
    """Any other window function (design/uexpr.md §5.9): a function of the bag of
    `(arguments, position)` over the partition's copies, and the current position."""

    name: str
    args: tuple[Term, ...]
    options: tuple[tuple[str, str], ...]
    result: ScalarSort

    def map_terms(self, f: Move) -> Self:
        return replace(super().map_terms(f), args=tuple(map(f, self.args)))

    def build(self, at: _Partition) -> Term:
        assert at.rows.copy is not None
        there = at.position(at.y, at.rows.copy)
        element = Tuple((*map(at.at_y, self.args), there))
        v = fresh(element.sort, "v")
        body = at.rows.total([*at.partition(at.y, at.row), same(v, element)])
        bag = abstract(v, Sigma(abstract(at.y, body)))
        return UninterpretedFunc(self.name, (bag, at.here), self.result, self.options)


@dataclass(frozen=True)
class _Partition:
    """A window function's partition, seen from the current row `row` of `bag` (at
    copy `copy` when positions matter): the rows `y` it ranges over, and the tests and
    counts the window functions are built from (design/uexpr.md §5.3)."""

    window: Window
    bag: Lam
    row: FVar
    copy: FVar | None
    y: FVar = field(init=False)
    rows: Rows = field(init=False)

    def __post_init__(self) -> None:
        y = fresh(self.row.sort, "y")
        object.__setattr__(self, "y", y)
        object.__setattr__(self, "rows", rows(self.bag, y, self.window.positional))

    def at_y(self, term: Term) -> Term:
        return _move(term, self.row, self.y)

    def partition(self, a: Term, b: Term) -> list[Term]:
        """`[p(a) ≡ p(b)]`: the rows `a` and `b` are in one partition."""
        over = self.window.over
        return [
            same(_move(p, self.row, a), _move(p, self.row, b)) for p in over.partition
        ]

    def ordering(self, a: Term, b: Term) -> tuple[Term, list[Term]]:
        """`a ≺_k b`, and the key equalities whose conjunction is `a ~_k b` (peers)."""
        over = self.window.over
        keys = [
            (_move(k, self.row, a), _move(k, self.row, b), *o)
            for k, o in zip(over.keys, over.order)
        ]
        return before(keys), [NullSafeEQ(x, y) for x, y, _, _ in keys]

    def count(self, test: Term) -> Term:
        """The rows of the partition where `test` holds."""
        return Count(
            abstract(
                self.y,
                self.rows.total([*self.partition(self.y, self.row), Indicator(test)]),
            )
        )

    def size(self) -> Term:
        """`N`, the rows of the partition."""
        return Count(
            abstract(self.y, self.rows.total(self.partition(self.y, self.row)))
        )

    def rank(self) -> Term:
        ahead, _ = self.ordering(self.y, self.row)
        return Add(self.count(ahead), Const(1, INT))

    def position(self, target: Term, copy: Term) -> Term:
        """`pos(target, copy)`: the position of copy `copy` of `target` in its
        partition, ordered by the keys, then by τ."""
        z = fresh(self.row.sort, "z")
        ahead, peers = self.ordering(z, target)
        earlier = disjunction([ahead, conjunction([*peers, TieBreak(z, target)])])
        partition = self.partition(z, target)
        count = Count(
            abstract(z, product([App(self.bag, z), *partition, Indicator(earlier)]))
        )
        return Add(count, copy)

    @functools.cached_property
    def here(self) -> Term:
        """`pos(w, c)`, the position of the current copy."""
        assert self.copy is not None
        return self.position(self.row, self.copy)

    def frame(self, frame: Frame, target: Term, position: Term | None) -> list[Term]:
        """The frame as a test on a row `target` of the partition at `position`."""
        if frame.rows:
            assert position is not None
            tests: list[Term] = []
            if frame.start.amount is not None:
                tests.append(Indicator(GTE3(position, frame.start.at(self.here))))
            if frame.end.amount is not None:
                tests.append(Indicator(LTE3(position, frame.end.at(self.here))))
            return tests
        if frame.end == CURRENT_ROW and self.window.over.keys:
            ahead, peers = self.ordering(target, self.row)
            return [Indicator(disjunction([ahead, conjunction(peers)]))]
        return []


# The window function families, by the sqlglot class of the call under OVER; the
# most specific class wins, so any other aggregate is an aggregate over its frame,
# and any other function is uninterpreted.
@functools.singledispatch
def _family(
    function: exp.Expr, node: exp.Window, expressions: Expressions, over: Over
) -> Window:
    sort = catalog.result_sort(function)
    assert isinstance(function, exp.Func)
    args = tuple(expressions.stored(a) for a in catalog.arguments(function))
    return UninterpretedWindow(
        fresh(sort, "w"),
        over,
        catalog.name(function),
        args,
        catalog.options(function),
        sort,
    )


@_family.register
def _(
    function: exp.AggFunc, node: exp.Window, expressions: Expressions, over: Over
) -> Window:
    call = aggregate_call(node.this, expressions, stored=True)
    spec = frame(node.args.get("spec"), expressions)
    return AggregateWindow(fresh(call.sort, "w"), over, call, spec)


def _plain(kind: type[Window]) -> Callable[..., Window]:
    def make(
        function: exp.Expr, node: exp.Window, expressions: Expressions, over: Over
    ) -> Window:
        return kind(fresh(kind.RESULT, "w"), over)

    return make


for _class, _kind in (
    (exp.Rank, RankWindow),
    (exp.DenseRank, DenseRankWindow),
    (exp.PercentRank, PercentRankWindow),
    (exp.CumeDist, CumeDistWindow),
    (exp.RowNumber, RowNumberWindow),
):
    _family.register(_class, _plain(_kind))


@_family.register
def _(
    function: exp.Ntile, node: exp.Window, expressions: Expressions, over: Over
) -> Window:
    return NtileWindow(fresh(INT, "w"), over, expressions.translate(function.this, INT))


@_family.register(exp.Lag)
@_family.register(exp.Lead)
def _(
    function: exp.Lag | exp.Lead, node: exp.Window, expressions: Expressions, over: Over
) -> Window:
    if function.args.get("default") is not None:
        raise UnsupportedError(Feature.WINDOW, f"default: {function.sql()}")
    argument = expressions.stored(function.this)
    offset = function.args.get("offset")
    amount = Const(1, INT) if offset is None else expressions.translate(offset, INT)
    shift = Bound(amount, isinstance(function, exp.Lag))
    return OffsetWindow(fresh(scalar(argument), "w"), over, argument, shift)


@_family.register(exp.FirstValue)
@_family.register(exp.LastValue)
@_family.register(exp.NthValue)
def _(
    function: exp.FirstValue | exp.LastValue | exp.NthValue,
    node: exp.Window,
    expressions: Expressions,
    over: Over,
) -> Window:
    argument = expressions.stored(function.this)
    offset = function.args.get("offset")
    nth = Const(1, INT) if offset is None else expressions.translate(offset, INT)
    spec = frame(node.args.get("spec"), expressions)
    last = isinstance(function, exp.LastValue)
    return FrameValueWindow(
        fresh(scalar(argument), "w"), over, argument, nth, last, spec
    )


@dataclass
class Windows:
    """The window functions of one SELECT."""

    calls: list[Window] = field(default_factory=list)

    def window(self, node: exp.Window, expressions: Expressions) -> Term:
        """The placeholder of a window function call."""
        if node.args.get("alias"):
            raise UnsupportedError(Feature.WINDOW, f"named window: {node.sql()}")
        function = node.this.this if isinstance(node.this, exp.Filter) else node.this
        order = node.args.get("order")
        ordering = list(order.expressions) if order is not None else []
        over = Over(
            tuple(expressions.stored(p) for p in node.args.get("partition_by") or []),
            tuple(expressions.stored(o.this) for o in ordering),
            tuple(
                (bool(o.args.get("desc")), bool(o.args.get("nulls_first")))
                for o in ordering
            ),
        )
        window = _family(function, node, expressions, over)
        if isinstance(node.this, exp.Filter) and not isinstance(
            window, AggregateWindow
        ):
            # Only an aggregate reads FILTER (`aggregate_call`), as in PostgreSQL.
            raise UnsupportedError(
                Feature.WINDOW, f"FILTER on a non-aggregate: {node.sql()}"
            )
        for known in self.calls:
            if known == window:
                return known.placeholder
        self.calls.append(window)
        return window.placeholder
