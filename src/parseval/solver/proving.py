"""`proving`: the proving encoding of conditions (design/generate.md §2, §7.5), which
`generate`'s feasibility refutes with (§6.6): the shared encoding
of the IR's logic, `LIKE` with a constant pattern, and every other operator an
uninterpreted function of its arguments, since what holds for every function holds
for the real one. It states nothing that chooses values: no spacing of doubles, no
fields of a moment's text, no operation stated not to fail."""

from __future__ import annotations

from collections.abc import Sequence

from parseval.ir.sorts import ScalarSort
from parseval.ir.terms import Const, Like, Term, shape
from parseval.solver.encode import DEFAULTS, Encoder, Pair, kind
from parseval.solver.interface import Kind, T


class ProvingEncoder(Encoder[T]):
    """The proving policy (§7.5): `LIKE` with a constant pattern by the solver's
    regular expressions; an operator the shared encoding does not state is an
    uninterpreted function, one per operator, fields and argument kinds."""

    def other(self, term: Term) -> Pair[T]:
        match term:
            case Like(arg=arg, pattern=Const(value=str(pattern)), fold=fold):
                p = self.scalar(arg)
                return Pair(p.null, self.solver.like(p.value, pattern, fold), Kind.BOOL)
        return self.uninterpreted(term)

    def uninterpreted(self, term: Term) -> Pair[T]:
        """`term` as an uninterpreted function of its operands, one per operator, its
        fields and its argument kinds, each argument canonical at NULL."""
        sort = term.sort
        assert isinstance(sort, ScalarSort)
        values = [p for child in term.children for p in self.values(child)]
        flat = [part for p in values for part in self.canonical(p)]
        params = [k for p in values for k in (Kind.BOOL, p.kind)]
        k = kind(sort)
        name = f"{shape(term)!r}:{','.join(p.value for p in params)}->{k.value}"
        return Pair(
            self.solver.apply(f"{name}?", params, Kind.BOOL, flat),
            self.solver.apply(name, params, k, flat),
            k,
        )

    def undefined(self, term: Term, args: Sequence[T], k: Kind, failing: T) -> T:
        """The function `undefined:<operator>` of the arguments, which any value may
        be, wherever it fails: no partial operation is stated not to fail (§1,
        §7.5)."""
        name = f"undefined:{type(term).__name__}:{k.value}"
        return self.solver.apply(name, [k] * len(args), k, list(args))

    def canonical(self, p: Pair[T]) -> list[T]:
        """`p` as an argument: its NULL part, and its value with a NULL's fixed to its
        kind's default, `(n, ite(n, d, v))`, so a function of NULL gives one result
        (§6.6)."""
        s = self.solver
        return [p.null, s.ite(p.null, s.literal(DEFAULTS[p.kind], p.kind), p.value)]
