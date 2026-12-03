"""Locally nameless binding operations (design/uexpr.md §3).

Full de Bruijn substitution with index shifting: every operation is correct on
terms with dangling indices, and shifting is a no-op on closed terms.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Mapping

from parseval.ir.sorts import Sort
from parseval.ir.terms import App, Attr, BVar, FVar, Lam, SortError, Term
from parseval.ir.terms.base import memo, per_term

_names = itertools.count()


@per_term
def dangling(term: Term) -> frozenset[int]:
    """The de Bruijn indices of `term` that point outside it."""
    match term:
        case BVar(index=index):
            return frozenset({index})
        case Lam(body=body):
            return frozenset(i - 1 for i in dangling(body) if i > 0)
    return frozenset().union(*(dangling(child) for child in term.children))


def mentions(term: Term, index: int) -> bool:
    """Whether `BVar(index)`, counted from `term`'s position, occurs in `term`."""
    return index in dangling(term)


def fresh(sort: Sort, hint: str = "x") -> FVar:
    """A globally unique free variable, named `hint#n`."""
    return FVar(f"{hint}#{next(_names)}", sort)


def _map_vars(
    term: Term,
    replace: Callable[[Term, int], Term | None],
    touches: Callable[[Term, int], bool],
) -> Term:
    """Rebuild `term`, each subterm that `replace` gives a replacement for replaced
    by it; `replace` gets the subterm and the number of `Lam`s passed so far. A
    subterm that `touches` says holds nothing to replace is kept as it is, and a
    subterm shared at the same depth is rebuilt once (§3)."""
    memo: dict[tuple[int, int], Term] = {}

    def go(term: Term, depth: int) -> Term:
        if not touches(term, depth):
            return term
        key = (id(term), depth)
        done = memo.get(key)
        if done is not None:
            return done
        result = replace(term, depth)
        if result is None:
            inner = depth + 1 if isinstance(term, Lam) else depth
            result = term.rebuild(tuple(go(child, inner) for child in term.children))
        memo[key] = result
        return result

    return go(term, 0)


def _reaches(cutoff: int) -> Callable[[Term, int], bool]:
    """Whether a term, under `depth` binders, has a dangling index at least
    `cutoff + depth`: an index the operation changes."""
    return lambda term, depth: any(i >= cutoff + depth for i in dangling(term))


def shift(term: Term, amount: int, cutoff: int = 0) -> Term:
    """Add `amount` to every dangling index that is at least `cutoff`. Computed once
    per term, amount and cutoff (`memo`): a term moves across the same binders
    many times."""
    if amount == 0 or all(i < cutoff for i in dangling(term)):
        return term
    return memo(term, (shift, amount, cutoff), lambda: _shift(term, amount, cutoff))


def _shift(term: Term, amount: int, cutoff: int) -> Term:
    def moved(t: Term, depth: int) -> Term | None:
        match t:
            case BVar(index=i, sort=sort) if i >= cutoff + depth:
                return BVar(i + amount, sort)
        return None

    return _map_vars(term, moved, _reaches(cutoff))


def replaced(
    term: Term, mapping: Mapping[Term, Term], kept: frozenset[Term] = frozenset()
) -> Term:
    """`term` with each variable or column of a variable that is a key of `mapping`,
    read at `term`'s position, replaced by its value, shifted under binders
    (design/uexpr.md §3). A subterm that reads none of the keys is kept, and so is
    each term of `kept`, read at `term`'s position, wherever it stands."""
    if not mapping:
        return term
    keys = frozenset(i for k in mapping for i in dangling(k))
    shifted: dict[tuple[Term, int], Term] = {}
    kept_at: dict[int, frozenset[Term]] = {}

    def keeps(t: Term, depth: int) -> bool:
        found = kept_at.get(depth)
        if found is None:
            found = kept_at[depth] = frozenset(shift(k, depth) for k in kept)
        return t in found

    def value(key: Term, depth: int) -> Term | None:
        found = mapping.get(key)
        if found is None:
            return None
        moved = shifted.get((found, depth))
        if moved is None:
            moved = shifted[(found, depth)] = shift(found, depth)
        return moved

    def found(t: Term, depth: int) -> Term | None:
        if kept and keeps(t, depth):
            return t
        match t:
            case BVar(index=i, sort=sort) if i >= depth:
                return value(BVar(i - depth, sort), depth)
            case Attr(row=BVar(index=i, sort=sort), index=j) if i >= depth:
                return value(Attr(BVar(i - depth, sort), j), depth)
        return None

    def touches(t: Term, depth: int) -> bool:
        return any(i - depth in keys for i in dangling(t) if i >= depth)

    return _map_vars(term, found, touches)


def rename(term: Term, mapping: Mapping[int, int]) -> Term:
    """`term` with each dangling index `i` in `mapping` replaced by `mapping[i]`: a
    permutation of the binders around it (design/uexpr.md §3). Computed once per
    term and the part of `mapping` it reads (`memo`)."""
    read = tuple(
        (i, mapping[i])
        for i in sorted(dangling(term))
        if i in mapping and mapping[i] != i
    )
    if not read:
        return term
    return memo(term, (rename, read), lambda: _rename(term, dict(read)))


def _rename(term: Term, mapping: Mapping[int, int]) -> Term:
    def renamed(t: Term, depth: int) -> Term | None:
        match t:
            case BVar(index=i, sort=sort) if i >= depth and i - depth in mapping:
                return BVar(mapping[i - depth] + depth, sort)
        return None

    def touches(term: Term, depth: int) -> bool:
        return any(i - depth in mapping for i in dangling(term) if i >= depth)

    return _map_vars(term, renamed, touches)


def instantiate(lam: Lam, arg: Term) -> Term:
    """β-reduce `lam(arg)`: `BVar(0)` becomes `arg`, shifted under inner binders,
    and the other dangling indices of the body drop by one."""
    if arg.sort != lam.param:
        raise SortError(f"instantiate: argument sort {arg.sort!r} is not {lam.param!r}")
    return substitute(lam.body, 0, arg)


def substitute(term: Term, index: int, value: Term) -> Term:
    """`term` without the binder of `BVar(index)`: that variable becomes `value`,
    shifted under inner binders, and the dangling indices above it drop by one.
    `value` is seen from `term`'s position once the binder is gone."""

    def substituted(t: Term, depth: int) -> Term | None:
        match t:
            case BVar(index=i) if i == index + depth:
                return shift(value, depth)
            case BVar(index=i, sort=sort) if i > index + depth:
                return BVar(i - 1, sort)
        return None

    return _map_vars(term, substituted, _reaches(index))


def apply(fn: Term, arg: Term) -> Term:
    """`fn(arg)`, β-reduced when `fn` is a `Lam`."""
    return instantiate(fn, arg) if isinstance(fn, Lam) else App(fn, arg)


def abstract(var: FVar, body: Term) -> Lam:
    """Close `body` over `var`: its occurrences become bound by the new `Lam`, and the
    dangling indices of `body` rise by one."""

    def closed(t: Term, depth: int) -> Term | None:
        match t:
            case BVar(index=i, sort=sort) if i >= depth:
                return BVar(i + 1, sort)
            case FVar() if t == var:
                return BVar(depth, var.sort)
        return None

    def touches(term: Term, depth: int) -> bool:
        return _reaches(0)(term, depth) or var in free_vars(term)

    return Lam(var.sort, _map_vars(body, closed, touches))


@per_term
def free_vars(term: Term) -> frozenset[FVar]:
    """The named free variables of `term`."""
    if isinstance(term, FVar):
        return frozenset({term})
    return frozenset().union(*(free_vars(child) for child in term.children))


def check_scopes(term: Term) -> None:
    """Check that every `BVar` points at an enclosing `Lam` whose parameter has its
    sort."""
    dangling_sorts = _needs(term)
    if dangling_sorts:
        index = min(dangling_sorts)
        raise ValueError(f"check_scopes: dangling BVar({index}) in {term!r}")


@per_term
def _needs(term: Term) -> dict[int, frozenset[Sort]]:
    """The sorts `term` reads each of its dangling indices at; raises `SortError`
    where a `Lam` binds a variable read at another sort. Computed once per term, so
    a subterm shared at many places is checked once."""
    match term:
        case BVar(index=index, sort=sort):
            return {index: frozenset({sort})}
        case Lam(param=param, body=body):
            inner = _needs(body)
            if inner.get(0, frozenset({param})) != frozenset({param}):
                raise SortError(
                    f"check_scopes: {sorted(inner[0], key=repr)!r} read under a Lam "
                    f"over {param!r}"
                )
            return {i - 1: sorts for i, sorts in inner.items() if i > 0}
    found: dict[int, frozenset[Sort]] = {}
    for child in term.children:
        for i, sorts in _needs(child).items():
            found[i] = found.get(i, frozenset()) | sorts
    return found
