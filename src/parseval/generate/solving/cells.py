"""`cells`: the cells of a branch's requirements (design/generate.md §6.5, §7.2): each row
variable written as its cells, the cells a requirement equates made one variable,
and cells pinned at their current values."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from parseval.ir.eval import Value
from parseval.ir.sorts import ScalarSort, TupleSort
from parseval.ir.structure import column_pairs, equivalence
from parseval.ir.terms import (
    EQ3,
    And3,
    Attr,
    BVar,
    Indicator,
    IsNull,
    Not3,
    Null,
    NullSafeEQ,
    Or3,
    Term,
    Tuple,
)
from parseval.ir.terms.base import per_term
from parseval.ir.values import literal
from parseval.solver.encode import variables


def is_cell(term: Term) -> bool:
    """Whether `term` is a variable of the solver: a column `x.j` of a row variable,
    or a scalar variable (`variables`)."""
    return variables(term) == frozenset({term})


@per_term
def asks_null(term: Term) -> frozenset[Term]:
    """The cells `term` can ask to be NULL where it is TRUE (§7.2): those read under an
    `IS NULL` no `NOT` negates, or by `≡` against NULL. Below an operator that is not
    a connective either polarity counts."""
    match term:
        case IsNull(arg=arg):
            return variables(arg)
        case NullSafeEQ(left=Null(), right=side) | NullSafeEQ(left=side, right=Null()):
            return variables(side)
        case Not3(arg=arg):
            return _asks_not_null(arg)
    return frozenset().union(*map(asks_null, term.children))


@per_term
def _asks_not_null(term: Term) -> frozenset[Term]:
    """`asks_null` of a term read negated: an `IS NULL` there asks a value."""
    match term:
        case IsNull(arg=arg) | NullSafeEQ(left=Null(), right=arg):
            return _asks_not_null(arg)
        case NullSafeEQ(left=arg, right=Null()):
            return _asks_not_null(arg)
        case Not3(arg=arg):
            return asks_null(arg)
        case And3(args=args) | Or3(args=args):
            return frozenset().union(*map(_asks_not_null, args))
    return frozenset().union(*map(asks_null, term.children))


def pinned(cells: Iterable[Term], current: Mapping[Term, Value]) -> list[Term]:
    """`[x ≡ v]` for each cell `x` at its current value `v`, in a fixed order: the
    requirement a pin adds (§6.5)."""
    found: list[Term] = []
    for x in sorted(cells, key=repr):
        sort = x.sort
        assert isinstance(sort, ScalarSort)
        found.append(Indicator(NullSafeEQ(x, literal(current[x], sort))))
    return found


@per_term
def expanded(term: Term) -> Term:
    """`term` with every row variable outside a column access written as the tuple of
    its columns, and a column of a tuple as that item."""
    match term:
        case BVar(sort=TupleSort(columns=columns)):
            return Tuple(tuple(Attr(term, j) for j in range(len(columns))))
        case Attr(row=BVar()):
            return term
        case Attr(row=row, index=index):
            inner = expanded(row)
            if isinstance(inner, Tuple):
                return inner.items[index]
            return Attr(inner, index)
    if not term.children:
        return term
    return term.rebuild([expanded(c) for c in term.children])


@dataclass(frozen=True, slots=True)
class Classes:
    """The requirements with each class of equated cells one variable, its least
    member, and the class each cell belongs to."""

    requirements: tuple[Term, ...]
    representative: Mapping[Term, Term]


def classes(requirements: Sequence[Term]) -> Classes:
    """Make the cells that a requirement `[a = b]` or `[a ≡ b]` equates one variable
    (§7.2). `[a ≡ b]` is then TRUE and goes; `[a = b]` keeps that `a` is not NULL."""
    written = [expanded(r) for r in requirements]
    least = equivalence((p for r in written for p in _equalities(r)[0]), _order)
    mapping = {t: r for t, r in least.items() if t is not r}
    done: dict[Term, Term] = {}
    found: list[Term] = []
    for r in written:
        pairs, strict = _equalities(r)
        if pairs:
            if strict:
                found.extend(
                    Indicator(Not3(IsNull(mapping.get(a, a)))) for a, _ in pairs
                )
            continue
        found.append(_replaced(r, mapping, done))
    return Classes(tuple(dict.fromkeys(found)), mapping)


def _equalities(requirement: Term) -> tuple[list[tuple[Term, Term]], bool]:
    """The pairs of cells the requirement equates, when it does nothing else, and
    whether it is strict: `[a = b]` (so `a` is not NULL) or `[a ≡ b]`, on cells or
    on rows column by column."""
    match requirement:
        case Indicator(cond=EQ3(left=left, right=right)):
            strict = True
        case Indicator(cond=NullSafeEQ(left=left, right=right)):
            strict = False
        case _:
            return [], False
    pairs = column_pairs(left, right)
    if all(is_cell(a) and is_cell(b) for a, b in pairs):
        return pairs, strict
    return [], False


def _order(t: Term) -> tuple[int, int]:
    """Cells by variable, then column: the least of a class represents it."""
    match t:
        case Attr(row=BVar(index=i), index=j):
            return i, j
        case BVar(index=i):
            return i, -1
    raise TypeError(f"not a cell: {t}")


def _replaced(term: Term, mapping: Mapping[Term, Term], done: dict[Term, Term]) -> Term:
    """`term` with each cell its class's representative; `done` the subterms already
    replaced, since a requirement shares its subterms."""
    if term in mapping:
        return mapping[term]
    if not term.children:
        return term
    found = done.get(term)
    if found is None:
        found = done[term] = term.rebuild(
            [_replaced(c, mapping, done) for c in term.children]
        )
    return found
