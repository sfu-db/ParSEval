"""`sigma.*`: eliminating a Σ bound to one value (design/normalize.md §3.2, §4.2), and
the Σ laws of the sum-product normal form (§3.3)."""

from __future__ import annotations

from collections.abc import Iterator

from parseval.ir.binding import dangling, mentions, rename, replaced, shift, substitute
from parseval.ir.facts import Facts, Fits
from parseval.ir.sorts import Sort, TupleSort
from parseval.ir.structure import (
    bound_value,
    equation,
    factors,
    nary,
    sigmas,
    summand_term,
    under_sigmas,
)
from parseval.ir.terms import (
    Attr,
    BVar,
    Indicator,
    Lam,
    Nat,
    NullSafeEQ,
    Rel,
    Sigma,
    Squash,
    Term,
    Tuple,
    UAdd,
    UMul,
)
from parseval.normalize.rule import Procedure, Rule
from parseval.normalize.rules.common import T, one


def _elim(term: Term, facts: Facts) -> Iterator[Term]:
    """`Σ_x [x ≡ s]·e` → `e[s/x]`, also with the binding under inner Σs:
    `Σ_x Σ_y… [x ≡ s(y)]·e` → `Σ_y… e[s(y)/x]`, and with a row bound column by
    column (`_bound`). Only a value of `x`'s sort can equal `x`, so every value of `s`
    must be one (§4.2). A table's rows stay variables, as the chase, the keys and
    canonical summands read them: a row a table atom reads is eliminated only into a
    variable. Done on the de Bruijn form: `x` is `BVar(k)` in the product under the
    `k` inner Σs."""
    if not isinstance(term, Sigma) or not isinstance(term.bag, Lam):
        return
    params, product = sigmas(term.bag.body)
    k = len(params)
    found = factors(product)
    binding = _bound(found, k, term.bag.param)
    if binding is None:
        return
    s, used = binding
    if not isinstance(s, BVar) and any(_in_table(f, k) for f in found):
        return
    rest = nary(UMul, [f for i, f in enumerate(found) if i not in used])
    result = substitute(rest, k, shift(s, -1, cutoff=k + 1))
    yield from one(under_sigmas(params, result), facts, Fits(s, term.bag.param))


def _bound(found: tuple[Term, ...], k: int, sort: Sort) -> tuple[Term, set[int]] | None:
    """The value the factors `found` bind `x = BVar(k)` of sort `sort` to, and the
    positions of the factors that bind it: `[x ≡ s]`; else `[x.0 ≡ s₀]·…·[x.n-1 ≡
    sₙ₋₁]` as `(s₀, …, sₙ₋₁)`, since a row is the tuple of its columns (design/laws.md
    B7). The binder is the whole scope of `x`, so whether a table generates it is
    known there, by `_elim`, and not in any product below."""
    for i, factor in enumerate(found):
        s = bound_value(factor, k)
        if s is not None:
            return s, {i}
    if not isinstance(sort, TupleSort):
        return None
    columns = _keys(found, k)
    if len(columns) < len(sort.columns):
        return None
    values = Tuple(tuple(columns[c][1] for c in range(len(sort.columns))))
    return values, {i for i, _ in columns.values()}


def _column_value(factor: Term, k: int) -> tuple[int, Term] | None:
    """`(i, s)` if `factor` is `[x.i ≡ s]` or `[s ≡ x.i]` for `x = BVar(k)`, with `x`
    not in `s` and `s` not a variable: `[x.i ≡ v]` is the binding of `v`, which the
    one-point law at `v`'s binder reads."""
    sides = equation(factor)
    if sides is None:
        return None
    for column, s in (sides, sides[::-1]):
        match column:
            case Attr(row=BVar(index=index), index=i) if index == k and not (
                isinstance(s, BVar) or mentions(s, k)
            ):
                return i, s
    return None


def _in_table(term: Term, index: int) -> bool:
    """Whether a table atom in `term` reads `BVar(index)` as its row; only the
    subterms that mention it are walked."""
    if not mentions(term, index):
        return False
    match term:
        case Rel(arg=BVar(index=i)):
            return i == index
        case Lam(body=body):
            return _in_table(body, index + 1)
    return any(_in_table(child, index) for child in term.children)


def _group(term: Term, facts: Facts) -> Iterator[Term]:
    """`Σ_g ‖Σ_y E(y, g)·[g ≡ u(k(y))]‖·[g.K ≡ κ]·e(g)` →
    `‖Σ_y E(y, u(κ))·[k(y) ≡ κ]‖·e(u(κ))`, the functional-dependency lemma with the
    one-point law (design/normalize.md §3.3; design/laws.md §3): `g` is the row of a group
    whose grouping columns `k(y)`, at the positions `K`, the factors beside bind to
    `κ`, and whose other columns read the group's rows only through `k(y)`. Decided
    at `Σ_g`, the binder of `g`; a table's rows stay variables."""
    if not isinstance(term, Sigma) or not isinstance(term.bag, Lam):
        return
    params, product = sigmas(term.bag.body)
    k = len(params)
    found = factors(product)
    # The group is a squashed factor: without one there is nothing to look for.
    if not any(isinstance(f, Squash) for f in found):
        return
    keys = _keys(found, k)
    if not keys or any(_in_table(f, k) for f in found):
        return
    for i, factor in enumerate(found):
        grouped = _grouped(factor, k, term.bag.param, keys)
        if grouped is None:
            continue
        squash, value = grouped
        used = {i, *(position for position, _ in keys.values())}
        rest = [f for n, f in enumerate(found) if n not in used]
        moved = shift(value, -1, cutoff=k + 1)
        result = substitute(nary(UMul, [*rest, squash]), k, moved)
        yield from one(under_sigmas(params, result), facts, Fits(value, term.bag.param))
        return


def _keys(found: tuple[Term, ...], k: int) -> dict[int, tuple[int, Term]]:
    """The columns of `g = BVar(k)` that factors of the product bind by `≡`, each with
    the position of the first factor that does and the value it binds."""
    keys: dict[int, tuple[int, Term]] = {}
    for position, factor in enumerate(found):
        column = _column_value(factor, k)
        if column is not None:
            keys.setdefault(column[0], (position, column[1]))
    return keys


def _grouped(
    factor: Term, k: int, sort: Sort, keys: dict[int, tuple[int, Term]]
) -> tuple[Term, Term] | None:
    """For `factor`, a squashed summand `‖Σ_y E(y, g)·[g ≡ u(k(y))]‖` whose grouping
    columns `keys` bind, `‖Σ_y E(y, u(κ))·[k(y) ≡ κ]‖` and `u(κ)`, both seen from the
    product; None when it is no group of `g = BVar(k)` or a column reads its rows
    otherwise than through `k(y)`."""
    if not isinstance(factor, Squash):
        return None
    inner, body = sigmas(factor.arg)
    m = len(inner)
    if not inner or isinstance(body, UAdd):
        return None
    g = BVar(k + m, sort)
    parts = factors(body)
    for j, part in enumerate(parts):
        items = _binding(part, g)
        if items is None or any(c >= len(items) for c in keys):
            continue
        grouping = {items[c]: shift(value, m) for c, (_, value) in keys.items()}
        if not all(_inner_column(t, m) for t in grouping):
            continue
        u = Tuple(tuple(replaced(t, grouping) for t in items))
        if any(i < m for i in dangling(u)):
            continue
        others = [replaced(p, {g: u}) for n, p in enumerate(parts) if n != j]
        joins = [Indicator(NullSafeEQ(t, v)) for t, v in grouping.items()]
        squash = Squash(summand_term(inner, [*others, *joins]))
        return squash, shift(u, -m)
    return None


def _binding(factor: Term, g: BVar) -> tuple[Term, ...] | None:
    """The items of `(t₁, …)` if `factor` is `[g ≡ (t₁, …)]`, with `g` in no item."""
    match bound_value(factor, g.index):
        case Tuple(items=items):
            return items
    return None


def _inner_column(term: Term, m: int) -> bool:
    """Whether `term` is a variable of the `m` innermost binders, or a column of one."""
    match term:
        case BVar(index=i) | Attr(row=BVar(index=i)):
            return i < m
    return False


ZERO = Rule("sigma.zero", (), Sigma(Lam(T, Nat(0))), Nat(0))


def _split(term: Term, facts: Facts) -> Iterator[Term]:
    """`Σ_x (a + b)` → `Σ_x a + Σ_x b`: each summand is evaluated at the values it
    generates, before and after (design/normalize.md §3.3)."""
    if isinstance(term, Sigma) and isinstance(term.bag, Lam):
        lam = term.bag
        if isinstance(lam.body, UAdd):
            parts = [Sigma(Lam(lam.param, arg)) for arg in lam.body.args]
            yield from one(nary(UAdd, parts), facts)


def _pull(term: Term, facts: Facts) -> Iterator[Term]:
    """`(Σ_x a)·(Σ_y b)·c` → `Σ_x Σ_y a·b·c`, every Σ of the product at once, so each
    factor is shifted under the new binders once (pulled one at a time, a product of
    `n` Σs shifts each factor `n` times) (design/normalize.md §3.3)."""
    if not isinstance(term, UMul):
        return
    bags = [a.bag for a in term.args if isinstance(a, Sigma) and isinstance(a.bag, Lam)]
    if not bags:
        return
    n = len(bags)
    others = [
        shift(a, n)
        for a in term.args
        if not (isinstance(a, Sigma) and isinstance(a.bag, Lam))
    ]
    # Under the `n` new binders, the j-th bag's own variable is `BVar(n - 1 - j)`
    # and what it reads from outside moves up by `n - 1`: one renaming of each body.
    bodies = [
        rename(
            lam.body,
            {i: n - 1 - j if i == 0 else i + n - 1 for i in dangling(lam.body)},
        )
        for j, lam in enumerate(bags)
    ]
    yield from one(summand_term([lam.param for lam in bags], [*bodies, *others]), facts)


RULES = (
    Procedure("sigma.elim", _elim, (Sigma,)),
    Procedure("sigma.group", _group, (Sigma,)),
    ZERO,
    Procedure("sigma.split", _split, (Sigma,)),
    Procedure("sigma.pull", _pull, (UMul,)),
)
