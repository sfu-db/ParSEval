"""The shape of U terms, shared by the evaluator, the facts and the rules: the
factors of a product, n-ary operators without units, bindings `[x ≡ s]`, which
variables a factor binds (design/normalize.md §4.3), and conditions (§3.3)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from itertools import pairwise
from typing import Any

from parseval.ir.binding import dangling, mentions, rename, shift
from parseval.ir.sorts import BOOL, FnSort, ScalarSort, Sort, TupleSort, U
from parseval.ir.terms import (
    EQ3,
    GT3,
    LT3,
    LTE3,
    And3,
    App,
    Attr,
    BVar,
    Const,
    Indicator,
    IsNull,
    Lam,
    Nat,
    Not3,
    Null,
    NullSafeEQ,
    Or3,
    Rel,
    Sigma,
    Squash,
    Term,
    Tuple,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UNot,
)
from parseval.ir.terms.base import per_term
from parseval.ir.terms.scalar import ConstValue

TRUE = Const(True, BOOL)
FALSE = Const(False, BOOL)

UNITS: dict[type[Term], Term] = {
    UAdd: Nat(0),
    UMul: Nat(1),
    And3: TRUE,
    Or3: FALSE,
}


def factors(term: Term) -> tuple[Term, ...]:
    """The factors of a product; any other term is its own only factor."""
    return term.args if isinstance(term, UMul) else (term,)


def addends(term: Term) -> tuple[Term, ...]:
    """The summands of a sum: none for `0`, and any other term is its own only
    one."""
    match term:
        case UAdd(args=args):
            return args
        case Nat(value=0):
            return ()
    return (term,)


def sigmas(term: Term) -> tuple[tuple[Sort, ...], Term]:
    """The parameter sorts of the Σs over λs that `term` starts with, outermost
    first, and the body under them."""
    params: list[Sort] = []
    while isinstance(term, Sigma) and isinstance(term.bag, Lam):
        params.append(term.bag.param)
        term = term.bag.body
    return tuple(params), term


def under_sigmas(params: Sequence[Sort], body: Term) -> Term:
    """`Σ_x… body` over `params`, outermost first: the inverse of `sigmas`."""
    for param in reversed(params):
        body = Sigma(Lam(param, body))
    return body


def summand_term(binders: Sequence[Sort], parts: Sequence[Term]) -> Term:
    """`Σ_x₁ … Σ_xₙ f₁·…·fₖ`, the inverse of `summand` (design/normalize.md §3.3)."""
    return under_sigmas(binders, nary(UMul, parts))


def zero_one(factor: Term) -> bool:
    """Whether `factor` is a 0/1 factor: `[b]`, `‖B‖` or `UNot(B)`."""
    return isinstance(factor, Indicator | Squash | UNot)


@per_term
def binders_apart(term: Term) -> tuple[Term | None, ...]:
    """For each binder `x = x_j` of `term`, `Σ_x₀ … Σ_xₙ₋₁ P`, outermost first, what
    determines `x` apart from the rest: `Σ_x A(x)`, with `A` the generators and the
    equations of `P` that read `x` and no other of the Σs, so that `term` is `Σ_x
    A(x)·(rest_apart(term, j))`. A condition stays in the rest, with the context
    copied into a sub-bag. None for a binder where either part has no factor
    (design/laws.md §3, a squash over at most one value). The rest is built only for a
    binder whose `Σ_x A(x)` a caller has accepted: it copies the whole product."""
    params, product = sigmas(term)
    found = factors(product)
    return tuple(_apart(params, found, j) for j in range(len(params)))


def rest_apart(term: Term, j: int) -> Term:
    """The rest of `term` apart at its binder `j` (`binders_apart`), under all the
    Σs but `x_j`, which it reads as the variable just outside it."""
    params, product = sigmas(term)
    n = len(params)
    found = factors(product)
    mine = _determining(found, n, j)
    moved = _outermost(n, j)
    under = [params[i] for i in range(n) if i != j]
    rest = [rename(f, moved) for f in found if not any(f is g for g in mine)]
    return summand_term(under, rest)


def _determining(found: tuple[Term, ...], n: int, j: int) -> list[Term]:
    """The factors of `found` that determine binder `j` of `n`: its generators and
    equations that read it and no other of the Σs."""
    x = n - 1 - j
    return [
        f
        for f in found
        if frozenset(i for i in dangling(f) if i < n) == {x}
        and (equation(f) is not None or not zero_one(f))
    ]


def _outermost(n: int, j: int) -> dict[int, int]:
    """The renaming of `n` binders that puts binder `j` outermost and the others
    under it in their order."""
    order = [j, *(i for i in range(n) if i != j)]
    return {n - 1 - old: n - 1 - new for new, old in enumerate(order)}


def _apart(params: tuple[Sort, ...], found: tuple[Term, ...], j: int) -> Term | None:
    n = len(params)
    mine = _determining(found, n, j)
    if not mine or len(mine) == len(found):
        return None
    moved = _outermost(n, j)
    return Sigma(
        Lam(params[j], nary(UMul, [shift(rename(f, moved), 1 - n) for f in mine]))
    )


def conjunction(terms: Sequence[Term]) -> Term:
    """`c₁ AND c₂ AND …`, the one condition, or TRUE for none."""
    if not terms:
        return Const(True, BOOL)
    return terms[0] if len(terms) == 1 else And3(tuple(terms))


def disjunction(terms: Sequence[Term]) -> Term:
    """`c₁ OR c₂ OR …`, the one condition, or FALSE for none."""
    if not terms:
        return Const(False, BOOL)
    return terms[0] if len(terms) == 1 else Or3(tuple(terms))


def before(keys: Sequence[tuple[Term, Term, bool, bool]]) -> Term:
    """`y ≺_k w`: `y` sorts strictly before `w` by the keys `(k(y), k(w), desc,
    nulls_first)`, lexicographically, never UNKNOWN (design/uexpr.md §5.3)."""
    cases = []
    for i, (a, b, desc, nulls_first) in enumerate(keys):
        null_a, null_b = IsNull(a), IsNull(b)
        first, second = (null_a, null_b) if nulls_first else (null_b, null_a)
        values = (Not3(null_a), Not3(null_b), (GT3 if desc else LT3)(a, b))
        strictly = disjunction([And3((first, Not3(second))), And3(values)])
        earlier = [NullSafeEQ(c, d) for c, d, _, _ in keys[:i]]
        cases.append(conjunction([*earlier, strictly]))
    return disjunction(cases)


def nary(cls: type[Term], args: Sequence[Term]) -> Term:
    """`cls(args)` for `UAdd`, `UMul`, `And3` or `Or3`, flattened and without units:
    the unit for no arguments, the argument itself for one."""
    flat: list[Term] = []
    unit = UNITS[cls]
    for arg in args:
        if type(arg) is cls:
            flat.extend(arg.args)  # type: ignore[attr-defined]
        elif arg != unit:
            flat.append(arg)
    if not flat:
        return unit
    if len(flat) == 1:
        return flat[0]
    return cls(tuple(flat))  # type: ignore[call-arg]


@per_term
def constants(term: Term) -> tuple[ConstValue, ...]:
    """The values of the constants in `term`, each once, in the order first met; `1`,
    `1.0` and `TRUE` apart."""
    if isinstance(term, Const):
        return (term.value,)
    found: dict[tuple[type, ConstValue], ConstValue] = {}
    for child in term.children:
        found.update(((type(v), v), v) for v in constants(child))
    return tuple(found.values())


@per_term
def is_constant(term: Term) -> bool:
    """Whether `term` reads nothing: a literal, or a row of literals."""
    match term:
        case Const() | Null():
            return True
        case Tuple(items=items):
            return all(is_constant(i) for i in items)
    return False


def is_bag(term: Term) -> bool:
    """Whether `term` is a bag: a function into U."""
    return isinstance(term.sort, FnSort) and term.sort.result == U


@per_term
def tables(term: Term) -> frozenset[tuple[str, ...]]:
    """The tables `term` reads."""
    if isinstance(term, Rel):
        return frozenset({term.table})
    return frozenset().union(*map(tables, term.children))


def is_condition(term: Term) -> bool:
    """Whether a U term is a condition, built from `Indicator`s, `UNot`s and
    constants by sums, products and squashes: it holds no bag (design/normalize.md
    §3.3)."""
    match term:
        case Indicator() | UNot() | Nat():
            return True
        case UAdd(args=args) | UMul(args=args):
            return all(is_condition(arg) for arg in args)
        case Squash(arg=arg):
            return is_condition(arg)
    return False


def hole(term: Term) -> bool:
    """Whether `term` is a hole, a term that reads a bag as a whole: `‖B‖`,
    `UNot(B)`, or an operator over a bag, such as an aggregate or a scalar subquery
    (design/normalize.md §3.3)."""
    match term:
        case Squash() | UNot():
            return True
    return any(isinstance(c.sort, FnSort) for c in term.children)


def equation(factor: Term) -> tuple[Term, Term] | None:
    """`(a, b)` if `factor` is `[a ≡ b]`."""
    if isinstance(factor, Indicator) and isinstance(factor.cond, NullSafeEQ):
        return factor.cond.left, factor.cond.right
    return None


def column_pairs(left: Term, right: Term) -> list[tuple[Term, Term]]:
    """The scalars `left` and `right` hold at one position: rows column by column, a
    tuple beside a row by the row's columns."""
    match left, right:
        case Tuple(items=xs), Tuple(items=ys):
            return [p for x, y in zip(xs, ys) for p in column_pairs(x, y)]
        case Tuple(items=xs), _:
            return [
                p for k, x in enumerate(xs) for p in column_pairs(x, Attr(right, k))
            ]
        case _, Tuple():
            return [(a, b) for b, a in column_pairs(right, left)]
    return [(left, right)]


def equivalence(
    pairs: Iterable[tuple[Term, Term]], key: Callable[[Term], Any]
) -> dict[Term, Term]:
    """Each term the pairs equate, directly or through others, with the least member
    of its class by `key`."""
    parent: dict[Term, Term] = {}

    def find(t: Term) -> Term:
        while parent.get(t, t) is not t:
            t = parent[t]
        return t

    for a, b in pairs:
        ra, rb = find(a), find(b)
        if ra is not rb:
            low, high = sorted((ra, rb), key=key)
            parent[high] = low
        parent.setdefault(ra, ra)
        parent.setdefault(rb, rb)
    return {t: find(t) for t in parent}


def bound_value(factor: Term, index: int) -> Term | None:
    """`s` if `factor` is `[x ≡ s]` or `[s ≡ x]` for `x = BVar(index)`, with `x` not
    in `s`; NULL if it is `[x IS NULL]` for a scalar `x`, how `logic.same_null` writes
    `[x ≡ NULL]` (design/normalize.md §4.3)."""
    match factor:
        case Indicator(cond=IsNull(arg=BVar(index=i, sort=ScalarSort() as sort))) if (
            i == index
        ):
            return Null(sort)
    sides = equation(factor)
    if sides is not None:
        for var, other in (sides, sides[::-1]):
            if (
                isinstance(var, BVar)
                and var.index == index
                and not mentions(other, index)
            ):
                return other
    return None


CopyRange = tuple[Term, Term, tuple[Term, Term]]


def copy_range(args: Sequence[Term], index: int) -> CopyRange | None:
    """`(lo, hi, factors)` if `args` has `[lo ≤ c]` and `[c ≤ hi]` for `c =
    BVar(index)`, a copy index (design/uexpr.md §5.3); `factors` are those two."""
    low: tuple[Term, Term] | None = None
    high: tuple[Term, Term] | None = None
    for arg in args:
        if isinstance(arg, Indicator) and isinstance(arg.cond, LTE3):
            left, right = arg.cond.left, arg.cond.right
            if (
                isinstance(right, BVar)
                and right.index == index
                and not mentions(left, index)
            ):
                low = (left, arg)
            elif (
                isinstance(left, BVar)
                and left.index == index
                and not mentions(right, index)
            ):
                high = (right, arg)
    if low is None or high is None:
        return None
    return low[0], high[0], (low[1], high[1])


def binds(term: Term, index: int) -> bool:
    """Whether `term` gives `x = BVar(index)` its values (design/normalize.md §4.3):
    `R(x)`, `B(x)` with `B` not reading `x`, a binding `[x ≡ s]`, a copy range, or a
    Σ, product, sum or squash whose body binds it."""
    match term:
        case Rel(arg=BVar(index=i)):
            return i == index
        case App(fn=fn, arg=BVar(index=i)):
            return i == index and not mentions(fn, index)
        case Indicator():
            return bound_value(term, index) is not None
        case Sigma(bag=Lam(body=body)):
            return binds(body, index + 1)
        case UMul(args=args):
            return any(binds(arg, index) for arg in args) or (
                copy_range(args, index) is not None
            )
        case UAdd(args=args):
            return all(binds(arg, index) for arg in args)
        case Squash(arg=arg) | UMonus(left=arg):
            return binds(arg, index)
        case UMin(left=left, right=right):
            return binds(left, index) or binds(right, index)
    return False


# ---- equalities ---------------------------------------------------------------------


def classes(conditions: Sequence[Term]) -> Classes:
    """The classes of the variables and constants that the 0/1 factors `conditions`
    equate, each with its members in the order they are met: the union of the
    equalities each condition entails (design/normalize.md §5). An
    equality with any other scalar is a condition like any other."""
    return _union([pair for factor in conditions for pair in equalities(factor)])


@per_term
def equalities(factor: Term) -> tuple[tuple[Term, Term], ...]:
    """Pairs of scalars that join the classes a 0/1 factor `[c]` equates, where `c`
    is TRUE; none for any other factor (design/normalize.md §5)."""
    if not isinstance(factor, Indicator):
        return ()
    return tuple(pair for cls in _entailed(factor.cond) for pair in pairwise(cls))


Classes = tuple[tuple[Term, ...], ...]


def _entailed(cond: Term) -> Classes:
    """The classes of variables and constants that `cond` equates wherever it is
    TRUE: an equality literal; every conjunct of an `AND`; what every disjunct of an
    `OR` equates."""
    match cond:
        case EQ3(left=a, right=b) | NullSafeEQ(left=a, right=b):
            return _union([(x, y) for x, y in _scalars(a, b) if atom(x) and atom(y)])
        case And3(args=args):
            return _union(
                [p for arg in args for c in _entailed(arg) for p in pairwise(c)]
            )
        case Or3(args=args):
            found = _entailed(args[0])
            for arg in args[1:]:
                found = _meet(found, _entailed(arg))
            return found
    return ()


def _meet(a: Classes, b: Classes) -> Classes:
    """The classes both `a` and `b` equate: each class of `a` split by the class of
    `b` its members are in."""
    where = {m: i for i, cls in enumerate(b) for m in cls}
    found: list[tuple[Term, ...]] = []
    for cls in a:
        parts: dict[int, list[Term]] = {}
        for m in cls:
            if m in where:
                parts.setdefault(where[m], []).append(m)
        found.extend(tuple(part) for part in parts.values() if len(part) > 1)
    return tuple(found)


def _union(pairs: Sequence[tuple[Term, Term]]) -> Classes:
    """The classes of a union-find over `pairs`, in the order their members are
    met."""
    parent: dict[Term, Term] = {}

    def find(t: Term) -> Term:
        parent.setdefault(t, t)
        while parent[t] is not t:
            parent[t] = parent[parent[t]]
            t = parent[t]
        return t

    for x, y in pairs:
        parent[find(x)] = find(y)
    found: dict[Term, list[Term]] = {}
    for t in parent:
        found.setdefault(find(t), []).append(t)
    return tuple(tuple(c) for c in found.values() if len(c) > 1)


def atom(scalar: Term) -> bool:
    """Whether `scalar` is a variable, a column of one, or a constant."""
    match scalar:
        case BVar() | Attr(row=BVar()) | Const():
            return True
    return False


def _scalars(a: Term, b: Term) -> list[tuple[Term, Term]]:
    """The pairs of scalars an equality of `a` and `b` equates: the columns of two
    rows, or the two scalars."""
    if not isinstance(a.sort, TupleSort):
        return [(a, b)]
    return [(_column(a, i), _column(b, i)) for i in range(len(a.sort.columns))]


def _column(row: Term, i: int) -> Term:
    """Column `i` of the row `row`, as a term."""
    return row.items[i] if isinstance(row, Tuple) else Attr(row, i)


def columns(term: Term) -> tuple[Term, ...]:
    """A scalar as itself, a row as its columns."""
    sort = term.sort
    if not isinstance(sort, TupleSort):
        return (term,)
    return tuple(_column(term, i) for i in range(len(sort.columns)))


def outer_equality(g: Term, width: int) -> tuple[Term, Term, bool] | None:
    """`g` as `[e ≡ o]` or `[e = o]`, `e` over the `width` binders of its product and
    `o` over the row around it, read there, binding none of the binders, with whether
    it is `=`; None otherwise. A sub-bag that reads the row around it through such
    equalities alone is read once for all its keys (design/generate.md §4.3,
    design/coverage.md §3.2)."""
    if any(binds(g, i) for i in range(width)):
        return None
    match g:
        case Indicator(
            cond=EQ3(left=left, right=right)
            | NullSafeEQ(left=left, right=right) as cond
        ):
            for e, o in ((left, right), (right, left)):
                inside, outside = dangling(e), dangling(o)
                if (
                    all(i < width for i in inside)
                    and outside
                    and all(i >= width for i in outside)
                ):
                    return e, shift(o, -width), isinstance(cond, EQ3)
    return None


# ---- sharing ------------------------------------------------------------------------


def shared_bags(term: Term) -> list[Term]:
    """The closed bags that stand at two or more places of `term`, each after those
    it uses: what a printer names once and refers to by its name, the IR's notation
    as `B1 = …` and SQL as a `WITH` (design/coverage.md §3.2)."""
    # Terms are interned, so a node is shared wherever it is used twice.
    order = _nodes(term)
    # The number of places each node stands at, parents before children.
    places: Counter[Term] = Counter({term: 1})
    for node in reversed(order):
        for child in node.children:
            places[child] += places[node]

    def named(node: Term) -> bool:
        sort = node.sort
        return (
            places[node] > 1
            and isinstance(node, Lam)
            and isinstance(sort, FnSort)
            and sort.result == U
            and not dangling(node)
        )

    return [node for node in order if named(node)]


def shared_row_functions(term: Term) -> dict[Term, Lam]:
    """The scalars of one row that stand at two or more places of `term` outside
    those taken, each with its function of the row, `λr. s`: what SQL writes once,
    as a column of the row's table (design/coverage.md §3.2). A scalar is one of a row
    when it reads one variable, a row, and is no column or constant of it; its
    function is its key, so one read at two depths is one. Functions are taken from
    the largest down, and a place inside one taken is no place of its parts."""
    order = _nodes(term)
    sizes: dict[Term, int] = {}
    for node in order:
        sizes[node] = 1 + sum(sizes[child] for child in node.children)
    functions = {node: f for node in order if (f := _row_function(node)) is not None}
    places: Counter[Term] = Counter({term: 1})
    taken: dict[Term, Lam] = {}
    chosen: set[Term] = set()
    pending = sorted(order, key=lambda node: -sizes[node])
    at = 0
    while at < len(pending):
        size = sizes[pending[at]]
        group = []
        while at < len(pending) and sizes[pending[at]] == size:
            group.append(pending[at])
            at += 1
        totals: Counter[Term] = Counter()
        for node in group:
            if node in functions:
                totals[functions[node]] += places[node]
        chosen |= {f for f, n in totals.items() if n > 1}
        for node in group:
            if functions.get(node) in chosen:
                taken[node] = functions[node]
                continue
            for child in node.children:
                places[child] += places[node]
    return taken


def _nodes(term: Term) -> list[Term]:
    """Every distinct node of `term`, after its children."""
    order: list[Term] = []
    finished: set[Term] = set()
    pending: list[tuple[Term, bool]] = [(term, False)]
    while pending:
        node, expanded = pending.pop()
        if expanded:
            order.append(node)
        elif node not in finished:
            finished.add(node)
            pending.append((node, True))
            pending.extend((child, False) for child in reversed(node.children))
    return order


def _row_function(node: Term) -> Lam | None:
    """`λr. s` for the scalar `node` of the one row `r` it reads; None for any other
    node, a column or a constant among them."""
    if not isinstance(node.sort, ScalarSort) or isinstance(node, BVar | Attr):
        return None
    read = dangling(node)
    if len(read) != 1:
        return None
    (index,) = read
    sort = _variable_sort(node, index)
    if not isinstance(sort, TupleSort):
        return None
    return Lam(sort, rename(node, {index: 0}))


def _variable_sort(term: Term, index: int) -> Sort | None:
    """The sort of the variable `index` dangling in `term`."""
    match term:
        case BVar(index=i, sort=sort) if i == index:
            return sort
        case Lam(body=body):
            return _variable_sort(body, index + 1)
    for child in term.children:
        if index in dangling(child):
            return _variable_sort(child, index)
    return None
