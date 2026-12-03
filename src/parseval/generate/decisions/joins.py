"""`joins`: the join edges of a summand and the contexts of their branches
(design/generate.md §3.4): a row of either side unmatched on one join atom, and a pair
on which it is UNKNOWN, each stated over the edge's two tables alone."""

from __future__ import annotations

from dataclasses import dataclass

from parseval.generate.decisions.context import Level, Path, flat
from parseval.ir.binding import dangling, rename
from parseval.ir.sorts import Sort
from parseval.ir.structure import nary
from parseval.ir.terms import (
    BVar,
    Indicator,
    IsNull,
    Lam,
    Rel,
    Sigma,
    Squash,
    Term,
    UMul,
    UNot,
)


@dataclass(frozen=True, slots=True)
class Edge:
    """Two table variables of a path, by their index at its last summand, `inner`
    one of that summand's own, `other` of it too or of an enclosing summand (a
    correlation), and the join atoms between them (§3.4)."""

    inner: int
    other: int
    atoms: tuple[Term, ...]

    def correlated(self, here: Path) -> bool:
        """Whether `other` is a variable of an enclosing summand."""
        return self.other >= len(here[-1].sorts)


def edges(here: Path) -> list[Edge]:
    """The join edges of the summand at the end of `here`: its conditions, each a
    conjunct since SPNF splits `AND` into factors (`normalize.md` §3.3), that read
    two table variables of the path and nothing else, one at least of the summand's
    own (§3.4)."""
    own = len(here[-1].sorts)
    tables = _tables(here)
    found: dict[tuple[int, int], list[Term]] = {}
    for f in here[-1].factors:
        if not isinstance(f, Indicator):
            continue
        read = dangling(f.cond)
        pair = sorted(read & tables)
        if len(pair) != 2 or pair[0] >= own or read != set(pair):
            continue
        found.setdefault((pair[0], pair[1]), []).append(f.cond)
    return [Edge(i, j, tuple(atoms)) for (i, j), atoms in found.items()]


def _tables(here: Path) -> frozenset[int]:
    """The indices, at the last summand of `here`, of the path's table variables."""
    found: set[int] = set()
    after = sum(len(level.sorts) for level in here)
    for level in here:
        after -= len(level.sorts)
        for f in level.factors:
            match f:
                case Rel(arg=BVar(index=i)):
                    found.add(i + after)
    return frozenset(found)


# ---- the branches of an edge ---------------------------------------------------------


class Opened:
    """A path's factors read under all its binders, from which the branches of its
    last summand's join edges are stated on their own, each factor taken with its
    binders renumbered to the branch's (`rename`). One summand's state."""

    def __init__(self, here: Path) -> None:
        self.sorts, self.factors = flat(here)

    def unmatched(self, edge: Edge, row: int, atom: Term) -> Path:
        """`Σ_x R(x)·L(x)·‖Σ_y S(y)·L(y)·θ₋ᵢ‖·UNot(Σ_y S(y)·L(y)·θ)` for the row `x`
        of `edge` with index `row`, `θᵢ` being `atom`, stated on its own (§3.4)."""
        partner = edge.other if row == edge.inner else edge.inner
        # Under `Σ_y` inside `Σ_x`: `y` is 0 and `x` is 1.
        inner = {partner: 0, row: 1}
        theta = [rename(Indicator(a), inner) for a in edge.atoms]
        others = [t for a, t in zip(edge.atoms, theta) if a is not atom]
        mine = self._own(row, {row: 0})
        theirs = self._own(partner, {partner: 0})
        y = self._sort(partner)
        exists = Squash(Sigma(Lam(y, nary(UMul, [*theirs, *others]))))
        none = UNot(Sigma(Lam(y, nary(UMul, [*theirs, *theta]))))
        return (Level((self._sort(row),), (*mine, exists, none)),)

    def unknown(self, edge: Edge, atom: Term) -> Path:
        """`Σ_{x,y} R(x)·L(x)·S(y)·L(y)·θ₋ᵢ·[θᵢ IS NULL]`, stated on its own
        (§3.4)."""
        both = {edge.inner: 0, edge.other: 1}
        theta = [
            rename(Indicator(a if a is not atom else IsNull(a)), both)
            for a in edge.atoms
        ]
        mine = self._own(edge.inner, both)
        theirs = self._own(edge.other, both)
        sorts = (self._sort(edge.other), self._sort(edge.inner))
        return (Level(sorts, (*mine, *theirs, *theta)),)

    def _own(self, index: int, mapping: dict[int, int]) -> list[Term]:
        """`L(x)`: the factors of the path that read `x` alone, at any level, since
        normalization may move a correlated table's atom into the inner summand,
        renumbered by `mapping`."""
        found = [f for f in self.factors if dangling(f) == {index}]
        return [rename(f, mapping) for f in dict.fromkeys(found)]

    def _sort(self, index: int) -> Sort:
        return self.sorts[len(self.sorts) - 1 - index]
