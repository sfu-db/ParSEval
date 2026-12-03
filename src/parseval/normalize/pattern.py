"""Patterns of rewrite rules (design/normalize.md §2.1).

A pattern is a term in which the rule's parameters, `FVar`s, stand for any term of
their sort, and `SortParam`s stand for any sort. Products, sums and the Kleene
connectives match modulo associativity and commutativity, with at most one *rest*
parameter taking the arguments left over. A parameter stands outside the binders of
the pattern it is matched by; the right-hand side shifts it under its own.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from parseval.ir.binding import free_vars, shift
from parseval.ir.sorts import FnSort, ScalarSort, Sort
from parseval.ir.structure import UNITS, nary
from parseval.ir.terms import FVar, Lam, Term


@dataclass(frozen=True, slots=True, repr=False)
class SortParam(ScalarSort):
    """A sort parameter of a pattern: it matches any value sort."""

    name: str

    def __repr__(self) -> str:
        return f"'{self.name}"


@dataclass(frozen=True)
class Match:
    """What a pattern's parameters matched: each parameter's term, and each sort
    parameter's sort."""

    terms: Mapping[str, Term]
    sorts: Mapping[str, Sort]


def under_binders(pattern: Term) -> frozenset[FVar]:
    """The `FVar`s that stand under a binder of `pattern`."""
    match pattern:
        case Lam(body=body):
            return free_vars(body)
    return frozenset[FVar]().union(*map(under_binders, pattern.children))


def match(
    pattern: Term,
    term: Term,
    params: frozenset[str],
    rest: frozenset[str],
) -> Iterator[Match]:
    """Every way `pattern` matches `term`."""
    yield from _match(pattern, term, Match({}, {}), params, rest)


def _match(
    pattern: Term,
    term: Term,
    found: Match,
    params: frozenset[str],
    rest: frozenset[str],
) -> Iterator[Match]:
    if isinstance(pattern, FVar) and pattern.name in params:
        sorts = _unify(pattern.sort, term.sort, found.sorts)
        if sorts is None:
            return
        bound = found.terms.get(pattern.name)
        if bound is None:
            yield Match({**found.terms, pattern.name: term}, sorts)
        elif bound == term:
            yield Match(found.terms, sorts)
        return
    if type(pattern) is not type(term):
        return
    if type(pattern) in UNITS:
        yield from _match_nary(pattern, term, found, params, rest)
    elif isinstance(pattern, Lam):
        assert isinstance(term, Lam)
        sorts = _unify(pattern.param, term.param, found.sorts)
        if sorts is not None:
            inside = Match(found.terms, sorts)
            yield from _match(pattern.body, term.body, inside, params, rest)
    else:
        names = type(pattern).__match_args__  # type: ignore[attr-defined]
        values = [(getattr(pattern, n), getattr(term, n)) for n in names]
        yield from _match_values(values, found, params, rest)


def _match_values(
    pairs: list[tuple[object, object]],
    found: Match,
    params: frozenset[str],
    rest: frozenset[str],
) -> Iterator[Match]:
    """Every way each pattern value of `pairs` matches its value, in order."""
    if not pairs:
        yield found
        return
    (pattern, value), *others = pairs
    for step in _match_value(pattern, value, found, params, rest):
        yield from _match_values(others, step, params, rest)


def _match_value(
    pattern: object,
    value: object,
    found: Match,
    params: frozenset[str],
    rest: frozenset[str],
) -> Iterator[Match]:
    if isinstance(pattern, Term):
        if isinstance(value, Term):
            yield from _match(pattern, value, found, params, rest)
    elif isinstance(pattern, Sort):
        if isinstance(value, Sort):
            sorts = _unify(pattern, value, found.sorts)
            if sorts is not None:
                yield Match(found.terms, sorts)
    elif pattern == value:
        yield found


def _match_nary(
    pattern: Term,
    term: Term,
    found: Match,
    params: frozenset[str],
    rest: frozenset[str],
) -> Iterator[Match]:
    """Arguments modulo associativity and commutativity, the rest parameter taking
    the arguments no other pattern argument matched."""
    wanted: tuple[Term, ...] = pattern.args  # type: ignore[attr-defined]
    args: tuple[Term, ...] = term.args  # type: ignore[attr-defined]
    leftover = [p for p in wanted if isinstance(p, FVar) and p.name in rest]
    fixed = [p for p in wanted if p not in leftover]
    if len(leftover) > 1 or len(fixed) > len(args):
        return
    if not leftover and len(fixed) != len(args):
        return

    def assign(i: int, used: frozenset[int], state: Match) -> Iterator[Match]:
        if i == len(fixed):
            if not leftover:
                yield state
                return
            remaining = [a for j, a in enumerate(args) if j not in used]
            value = nary(type(term), remaining)
            yield from _match(leftover[0], value, state, params, rest)
            return
        for j, arg in enumerate(args):
            if j not in used:
                for step in _match(fixed[i], arg, state, params, rest):
                    yield from assign(i + 1, used | {j}, step)

    yield from assign(0, frozenset(), found)


def _unify(
    pattern: Sort, sort: Sort, sorts: Mapping[str, Sort]
) -> Mapping[str, Sort] | None:
    match pattern:
        case SortParam(name=name):
            bound = sorts.get(name)
            if bound is None:
                return {**sorts, name: sort}
            return sorts if bound == sort else None
        case FnSort(param=param, result=result) if isinstance(sort, FnSort):
            inner = _unify(param, sort.param, sorts)
            return None if inner is None else _unify(result, sort.result, inner)
    return sorts if pattern == sort else None


# ---- building the right-hand side ----


def build(pattern: Term, found: Match, depth: int = 0) -> Term:
    """The instance of `pattern` under `found`, at `depth` binders below the root.
    N-ary operators are flattened and lose their units."""
    if isinstance(pattern, FVar) and pattern.name in found.terms:
        return shift(found.terms[pattern.name], depth)
    if isinstance(pattern, Lam):
        param = _substitute_sort(pattern.param, found.sorts)
        return Lam(param, build(pattern.body, found, depth + 1))
    if type(pattern) in UNITS:
        args = pattern.args  # type: ignore[attr-defined]
        return nary(type(pattern), [build(arg, found, depth) for arg in args])
    names = type(pattern).__match_args__  # type: ignore[attr-defined]
    fields = {n: _build_value(getattr(pattern, n), found, depth) for n in names}
    return type(pattern)(**fields)


def _build_value(value: object, found: Match, depth: int) -> object:
    if isinstance(value, Term):
        return build(value, found, depth)
    if isinstance(value, Sort):
        return _substitute_sort(value, found.sorts)
    return value


def _substitute_sort(sort: Sort, sorts: Mapping[str, Sort]) -> Sort:
    match sort:
        case SortParam(name=name):
            return sorts[name]
        case FnSort(param=param, result=result):
            return FnSort(
                _substitute_sort(param, sorts), _substitute_sort(result, sorts)
            )
    return sort
