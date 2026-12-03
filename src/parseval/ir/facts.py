"""Facts that establish the conditions of rewrite rules (design/normalize.md §5).

Conditions are established by **analyses**, computed bottom-up from a term alone
and cached per term, so every step is context-free.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from parseval.ir.binding import dangling, mentions, shift
from parseval.ir.sorts import (
    DecimalSort,
    Sort,
    StringSort,
    TupleSort,
)
from parseval.ir.specs import Schema, Table
from parseval.ir.structure import (
    addends,
    binders_apart,
    bound_value,
    classes,
    columns,
    equalities,
    equation,
    factors,
    nary,
    rest_apart,
    sigmas,
)
from parseval.ir.terms import (
    And3,
    App,
    Arithmetic,
    Attr,
    BVar,
    Case,
    Cast,
    Compare3,
    Const,
    Count,
    DateAdd,
    DateDiff,
    DateTrunc,
    Extract,
    Format,
    Indicator,
    IsNull,
    Lam,
    Like,
    Limit,
    Nat,
    Neg,
    Not3,
    Now,
    Null,
    NumericPrefix,
    Or3,
    OrderBy,
    Predicate,
    Rel,
    Rounding,
    Sigma,
    Squash,
    Substr,
    Term,
    Tuple,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UNot,
    value_problem,
)

# ---- conditions --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NotNull:
    """The scalar `term` is never NULL; a condition, never UNKNOWN. `given` are
    factors known positive: what they show is taken as never NULL."""

    term: Term
    given: tuple[Term, ...] = ()


@dataclass(frozen=True, slots=True)
class AtMostOne:
    """The U term `term` is at most 1 everywhere."""

    term: Term


@dataclass(frozen=True, slots=True)
class Rows:
    """The bag `term` has at most `count` rows in total."""

    term: Term
    count: int


@dataclass(frozen=True, slots=True)
class Fits:
    """Every value `term` can take is a value of `sort` (design/normalize.md §4.2)."""

    term: Term
    sort: Sort


Condition = NotNull | AtMostOne | Rows | Fits


def map_condition(condition: Condition, fn: Callable[[Term], Term]) -> Condition:
    """`condition` with `fn` applied to its term."""
    match condition:
        case Rows(term=term, count=count):
            return Rows(fn(term), count)
        case Fits(term=term, sort=sort):
            return Fits(fn(term), sort)
        case NotNull(term=term, given=given):
            return NotNull(fn(term), tuple(fn(g) for g in given))
        case AtMostOne(term=term):
            return AtMostOne(fn(term))


# ---- analyses ----------------------------------------------------------------------

INFINITY = math.inf
Bounds = tuple[int, float]  # (low, high); high may be ∞

# Operators never NULL when none of their scalar parts is.
_STRICT = (
    Arithmetic,
    Neg,
    Rounding,
    Compare3,
    And3,
    Or3,
    Not3,
    Cast,
    DateAdd,
    DateDiff,
    DateTrunc,
    Extract,
    Like,
    Substr,
    Format,
    NumericPrefix,
)


@dataclass
class Facts:
    """What is known everywhere: the schema's constraints. Analyses are computed
    bottom-up from a term and its children, and cached."""

    schema: Schema
    _cache: dict[tuple[str, Term], object] = field(default_factory=dict, repr=False)
    _shown_by: dict[frozenset[Term], dict[Term, frozenset[Term]]] = field(
        default_factory=dict, repr=False
    )

    def _cached(self, name: str, term: Term, compute: Callable[[], object]) -> object:
        key = (name, term)
        if key not in self._cache:
            self._cache[key] = compute()
        return self._cache[key]

    # -- NULL --

    def shows(self, factor: Term) -> tuple[Term, ...]:
        """The scalars never NULL where the U term `factor` is positive, in order:
        the NOT NULL columns of `R(x)`, the operands of a comparison that is TRUE, `e`
        under `[¬IsNull(e)]`, and what each of the latter reads through operators NULL
        whenever an operand is (design/normalize.md §5)."""
        return self._cached(
            "shows", factor, lambda: tuple(dict.fromkeys(_shown(factor, self)))
        )  # type: ignore[return-value]

    def shown(self, product: Term) -> frozenset[Term]:
        """The scalars never NULL where the U term `product` is positive
        (`shown_by`)."""
        return frozenset(self.shown_by(product))

    def shown_in(self, body: Term) -> frozenset[Term]:
        """The scalars of variables from outside the bag body `body` never NULL
        wherever it is positive: those every summand shows, read from outside
        (design/normalize.md §5)."""
        return self._cached("shown_in", body, lambda: self._shown_in(body))  # type: ignore[return-value]

    def _shown_in(self, body: Term) -> frozenset[Term]:
        found: frozenset[Term] | None = None
        for part in addends(body):
            params, product = sigmas(part)
            n = len(params)
            mine = frozenset(
                shift(t, -n)
                for t in self.shown(product)
                if (d := dangling(t)) and min(d) >= n
            )
            found = mine if found is None else found & mine
        return found or frozenset()

    def shown_by(self, product: Term) -> Mapping[Term, frozenset[Term]]:
        """For each scalar never NULL where the factors of `product` are positive,
        the factors that show it: what a factor shows, and every member of a class
        its equalities make (`classes`) with one of those, since equal values are
        NULL together; a constant in the class shows it itself. Computed once per set
        of the factors that show something or entail an equality, however they are
        ordered and whatever else the product holds (design/normalize.md §5)."""
        parts = [f for f in factors(product) if self.shows(f) or equalities(f)]
        key = frozenset(parts)
        found = self._shown_by.get(key)
        if found is None:
            found = self._shown_by[key] = _shown_by(parts, self)
        return found

    def not_null_beside(
        self, term: Term, shown: Mapping[Term, frozenset[Term]], factor: Term
    ) -> bool:
        """Whether `term` is never NULL where the factors of a product other than
        `factor` are positive, `shown` being the product's `shown_by`: a factor never
        uses what it shows itself."""
        return _not_null(
            term, lambda scalar: any(f is not factor for f in shown.get(scalar, ()))
        )

    def establish(self, condition: Condition) -> bool:
        """Whether `condition` holds."""
        match condition:
            case NotNull(term=term, given=given):
                shown = self.shown(nary(UMul, list(given)))
                return _not_null(term, shown.__contains__)
            case AtMostOne(term=term):
                return self.at_most_one(term)
            case Rows(term=term, count=count):
                return self.rows(term)[1] <= count
            case Fits(term=term, sort=sort):
                return _fits_value(term, sort)

    # -- tables --

    def table(self, path: tuple[str, ...]) -> Table:
        return self.schema.table(path)

    def not_null_columns(self, path: tuple[str, ...]) -> frozenset[int]:
        """The positions of a table's columns that are never NULL."""
        columns = self.table(path).columns
        return frozenset(i for i, column in enumerate(columns) if not column.nullable)

    def keys(self, path: tuple[str, ...]) -> list[tuple[int, ...]]:
        """The keys of a table whose columns are never NULL, as column positions."""
        never_null = self.not_null_columns(path)
        return [k for k in self.table(path).key_columns if set(k) <= never_null]

    # -- multiplicities --

    def bounds(self, term: Term) -> Bounds:
        """Bounds on the value of the U term `term` at any point."""
        return self._cached("bounds", term, lambda: self._bounds(term))  # type: ignore[return-value]

    def _bounds(self, term: Term) -> Bounds:
        match term:
            case Nat(value=value):
                return value, value
            case Indicator():
                return 0, 1
            case Squash(arg=arg):
                low, high = self.bounds(arg)
                return min(low, 1), min(high, 1)
            case UNot(arg=arg):
                low, high = self.bounds(arg)
                return (0, 0) if low > 0 else (1, 1) if high == 0 else (0, 1)
            case UMin(left=left, right=right):
                (a, b), (c, d) = self.bounds(left), self.bounds(right)
                return min(a, c), min(b, d)
            case UMonus(left=left, right=right):
                (a, b), (c, d) = self.bounds(left), self.bounds(right)
                return (0 if d == INFINITY else max(0, int(a - d))), max(0, b - c)
            case UAdd(args=args):
                pairs = [self.bounds(arg) for arg in args]
                return sum(p[0] for p in pairs), sum(p[1] for p in pairs)
            case UMul(args=args):
                low, high = 1, 1.0
                for arg in args:
                    a, b = self.bounds(arg)
                    low *= a
                    high = 0 if b == 0 or high == 0 else high * b
                return low, high
            case Rel(table=table):
                return 0, 1 if self.keys(table) else INFINITY
            case Sigma(bag=bag):
                low, high = self.rows(bag)
                # A key of a table the Σ ranges over, held: one term at most.
                if high > 1 and self._key_projection(term):
                    return min(low, 1), 1
                return low, high
            case App(fn=Lam(body=body)):
                return self.bounds(body)
            case App(fn=fn):
                return 0, self.rows(fn)[1]
        return 0, INFINITY

    def rows(self, bag: Term) -> Bounds:
        """Bounds on the total multiplicity `Σ_t bag(t)` of a bag."""
        return self._cached("rows", bag, lambda: self._rows(bag))  # type: ignore[return-value]

    def _rows(self, bag: Term) -> Bounds:
        match bag:
            case Lam(body=body):
                return self._total(body)
            case OrderBy(bag=inner):
                return self.rows(inner)
            case Limit(
                bag=inner, count=Const(value=int(n)), offset=Const(value=int(skip))
            ):
                low, high = self.rows(inner)
                return max(0, min(low - skip, n)), max(0, min(high - skip, n))
            case Limit(bag=inner):
                return 0, self.rows(inner)[1]
        return 0, INFINITY

    def _total(self, body: Term) -> Bounds:
        """Bounds on `Σ_t body`, where `t` is `BVar(0)` of `body`."""
        match body:
            case UAdd(args=args):
                pairs = [self._total(arg) for arg in args]
                return sum(p[0] for p in pairs), sum(p[1] for p in pairs)
            case Squash(arg=arg):
                low, high = self._total(arg)
                return min(low, 1), high
            case App(fn=fn, arg=BVar(index=0)) if not mentions(fn, 0):
                return self.rows(fn)
            case Sigma(bag=Lam(param=param, body=inner)):
                found = _without_binding(inner, 1)
                if found is not None:
                    rest, exact = found
                    return _at_most(self.bounds(Sigma(Lam(param, rest))), exact)
            case _:
                found = _without_binding(body, 0)
                if found is not None:
                    rest, exact = found
                    return _at_most(self.bounds(rest), exact)
        return 0, INFINITY

    def at_most_one(self, term: Term) -> bool:
        """Whether the U term `term` is at most 1 everywhere: by its bounds, by a key
        it projects, or apart at a binder `x` (`binders_apart`), `Σ_x A(x)·S(x)` with
        `Σ_x A(x) ≤ 1` and `S(x) ≤ 1`: the decomposition `squash.unique` rewrites
        by, so that the rules derive nothing at most 1 that this does not."""
        return self._cached("at_most_one", term, lambda: self._at_most_one(term))  # type: ignore[return-value]

    def _at_most_one(self, term: Term) -> bool:
        if self.bounds(term)[1] <= 1 or self._key_projection(term):
            return True
        return any(
            found is not None
            and self.at_most_one(found)
            and self.at_most_one(rest_apart(term, j))
            for j, found in enumerate(binders_apart(term))
        )

    def _key_projection(self, term: Term) -> bool:
        """`Σ_x R(x)·[u ≡ s(x)]·…` with `s` containing a NOT NULL key of `R` and every
        other factor ≤ 1: one `x` at most for each `u`."""
        if not isinstance(term, Sigma) or not isinstance(term.bag, Lam):
            return False
        found = factors(term.bag.body)
        x = BVar(0, term.bag.param)
        for rel in (f for f in found if isinstance(f, Rel) and f.arg == x):
            keys = self.keys(rel.table)
            for f in found:
                sides = equation(f)
                if sides is None:
                    continue
                # [u ≡ s] with u not reading x: u determines every column of s.
                s = next(
                    (b for a, b in (sides, sides[::-1]) if not mentions(a, 0)), None
                )
                if s is None:
                    continue
                read = columns(s)
                exposed = {i for i, c in enumerate(columns(x)) if c in read}
                others = [g for g in found if g is not rel and g is not f]
                if any(set(key) <= exposed for key in keys) and all(
                    self.bounds(g)[1] <= 1 for g in others
                ):
                    return True
        return False


def _not_null(term: Term, shown: Callable[[Term], bool]) -> bool:
    """Whether `term` is never NULL: shown so (`shown`, what given factors show), or
    because its parts are not. The one walk over NULL propagation."""
    if shown(term):
        return True
    match term:
        case Const() | Tuple() | Now() | Predicate() | Count():
            return True
        case Attr(row=Tuple(items=items), index=index):
            return _not_null(items[index], shown)
        case Case(branches=branches, default=default):
            parts = (*(value for _, value in branches), default)
        case _ if isinstance(term, _STRICT):
            parts = _scalar_parts(term)
        case _:
            return False
    return all(_not_null(part, shown) for part in parts)


def _scalar_parts(term: Term) -> tuple[Term, ...]:
    """The scalar arguments of an operator, the columns of a row argument included."""
    parts: list[Term] = []
    for child in term.children:
        parts.extend(child.items if isinstance(child, Tuple) else (child,))
    return tuple(parts)


def _without_binding(body: Term, index: int) -> tuple[Term, bool] | None:
    """`body` without its factor `[BVar(index) ≡ s]`, when that factor is the only
    occurrence of the variable: then `Σ` over the variable has at most one term, and
    exactly one when `s` fits the variable's sort (design/normalize.md §4.2). Returns the
    rest of `body` and whether `s` fits."""
    found = factors(body)
    for i, f in enumerate(found):
        s = bound_value(f, index)
        if s is None:
            continue
        rest = found[:i] + found[i + 1 :]
        if any(mentions(g, index) for g in rest):
            return None
        sides = equation(f)
        assert sides is not None
        var = sides[0] if sides[1] is s else sides[1]
        return nary(UMul, rest), _fits_value(s, var.sort)
    return None


def _at_most(bounds: Bounds, exact: bool) -> Bounds:
    return bounds if exact else (0, bounds[1])


def fits_sort(source: Sort, target: Sort) -> bool:
    """Whether every value of `source` is a value of `target` (design/normalize.md §4.2)."""
    if isinstance(source, TupleSort) and isinstance(target, TupleSort):
        return len(source.columns) == len(target.columns) and all(
            fits_sort(a, b) for a, b in zip(source.columns, target.columns)
        )
    if type(source) is not type(target):
        return False
    if isinstance(source, StringSort) and isinstance(target, StringSort):
        return target.length is None or (
            source.length is not None and source.length <= target.length
        )
    if isinstance(source, DecimalSort) and isinstance(target, DecimalSort):
        if target.precision is None:
            return True
        if source.precision is None:
            return False
        assert source.scale is not None and target.scale is not None
        return (
            source.scale <= target.scale
            and source.precision - source.scale <= target.precision - target.scale
        )
    return source == target


def _fits_value(term: Term, target: Sort) -> bool:
    """`fits_sort`, refined for constants by their value."""
    match term:
        case Null():
            return True
        case Const(value=value, sort=sort) if type(sort) is type(target):
            return value_problem(value, target) is None  # type: ignore[arg-type]
        case Tuple(items=items) if isinstance(target, TupleSort):
            return len(items) == len(target.columns) and all(
                _fits_value(item, column) for item, column in zip(items, target.columns)
            )
    return fits_sort(term.sort, target)


# ---- what positive factors show ------------------------------------------------------


def _shown_by(parts: list[Term], facts: Facts) -> dict[Term, frozenset[Term]]:
    by: dict[Term, list[Term]] = {}
    for factor in parts:
        for scalar in facts.shows(factor):
            by.setdefault(scalar, []).append(factor)
    for cls in classes(parts):
        # A constant in the class shows it itself.
        merged: list[Term] = [m for m in cls if isinstance(m, Const)]
        merged += [f for m in cls for f in by.get(m, ())]
        if merged:
            for m in cls:
                by[m] = merged
    return {scalar: frozenset(found) for scalar, found in by.items()}


def _shown(factor: Term, facts: Facts) -> Iterable[Term]:
    match factor:
        case Rel(table=path, arg=arg):
            for i in sorted(facts.not_null_columns(path)):
                yield Attr(arg, i)
        case Indicator(cond=cond):
            yield from _true_operands(cond)
        case Squash(arg=arg):
            # Positive only where some binding of a summand of its body is: what
            # every summand shows of the variables outside it.
            yield from sorted(facts.shown_in(arg), key=repr)


def _strict_operands(term: Term) -> Iterator[Term]:
    """`term` and the scalars it reads through operators that are NULL whenever an
    operand is, all never NULL wherever `term` is not: the converse of `_STRICT`
    without `And3` and `Or3`, which Kleene logic keeps non-NULL on a NULL operand
    (design/normalize.md §5)."""
    yield term
    if isinstance(term, _STRICT) and not isinstance(term, And3 | Or3):
        for part in _scalar_parts(term):
            yield from _strict_operands(part)


def _true_operands(cond: Term) -> Iterable[Term]:
    match cond:
        case Compare3(left=left, right=right):
            for side in (left, right):
                for column in columns(side):
                    yield from _strict_operands(column)
        case And3(args=args):
            for arg in args:
                yield from _true_operands(arg)
        case Not3(arg=IsNull(arg=arg)):
            yield from _strict_operands(arg)
