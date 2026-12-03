"""`squash.*`, `unot.*`, `umin.*` and `umonus.*`: the laws of the sum-product normal
form (design/normalize.md §3.3)."""

from __future__ import annotations

from collections.abc import Iterator

from parseval.ir.facts import AtMostOne, Facts, NotNull
from parseval.ir.structure import binders_apart, factors, nary, rest_apart
from parseval.ir.terms import (
    And3,
    Indicator,
    IsNull,
    Lam,
    Nat,
    Not3,
    Or3,
    Sigma,
    Squash,
    Term,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UNot,
)
from parseval.normalize.rule import Procedure, Rule
from parseval.normalize.rules.common import REST, E, F, one

# `‖‖e‖‖` → `‖e‖` and `‖[b]‖` → `[b]` are `squash.at_most_one`; `UNot(‖e‖)` →
# `UNot(e)` is `squash.absorb`.
SQUASH_ONE = Rule("squash.at_most_one", (E,), Squash(E), E, (AtMostOne(E),))
UNOT_ADD = Rule(
    "unot.add",
    (E, REST),
    UNot(UAdd((E, REST))),
    UMul((UNot(E), UNot(REST))),
    rest=(REST,),
)
UNOT_UNOT = Rule("unot.unot", (E,), UNot(UNot(E)), Squash(E))
UMIN_SAME = Rule("umin.same", (E,), UMin(E, E), E)
UMONUS_ZERO = Rule("umonus.zero", (E,), UMonus(E, Nat(0)), E)
UMONUS_FROM_ZERO = Rule("umonus.from_zero", (E,), UMonus(Nat(0), E), Nat(0))
UMIN_ONE = Rule(
    "umin.at_most_one",
    (E, F),
    UMin(E, F),
    UMul((E, F)),
    (AtMostOne(E), AtMostOne(F)),
)
UMONUS_ONE = Rule(
    "umonus.at_most_one",
    (E, F),
    UMonus(E, F),
    UMul((E, UNot(F))),
    (AtMostOne(E), AtMostOne(F)),
)


def _absorb(term: Term, facts: Facts) -> Iterator[Term]:
    """`‖… ‖e‖ …‖` → `‖… e …‖` for squashes in positive positions: Σ bodies,
    factors and summands; and so under `UNot`, `1 ∸ ‖·‖`, which reads only the
    support. `‖Σ_x ‖e‖·f‖ = ‖Σ_x e·f‖`: both are 1 exactly when some `x` makes `e`
    and `f` positive (design/laws.md §3 support absorption; design/normalize.md §3.3)."""
    match term:
        case Squash(arg=arg) | UNot(arg=arg):
            stripped = _strip(arg)
            if stripped is not arg:
                yield from one(term.rebuild([stripped]), facts)


def _strip(term: Term) -> Term:
    """`term` without the squashes in its positive positions; `term` itself when it
    has none."""
    match term:
        case Squash(arg=arg):
            return _strip(arg)
        case UMul() | UAdd():
            children = [_strip(c) for c in term.children]
            return term.rebuild(children)
        case Sigma(bag=Lam(param=param, body=body)):
            stripped = _strip(body)
            return term if stripped is body else Sigma(Lam(param, stripped))
    return term


def _unique(term: Term, facts: Facts) -> Iterator[Term]:
    """`‖Σ_x Σ_y… A(x)·S(x, y…)‖` → `Σ_x A(x)·‖Σ_y… S(x, y…)‖` when `Σ_x A(x) ≤ 1`:
    at most one `x` makes `A` positive, and `A` is at most 1 there (design/laws.md §3,
    a squash over at most one value). `A` are the factors that read `x` and no other
    of the Σs (`binders_apart`); a factor that reads none of them stays under the
    squash, where the context copied into a sub-bag stands (design/normalize.md §3.3).
    Decided at the squash, whose Σs hold the whole scope of `x`."""
    if not isinstance(term, Squash):
        return
    for j, found in enumerate(binders_apart(term.arg)):
        match found:
            case Sigma(bag=Lam(param=param, body=a)) if facts.establish(
                AtMostOne(found)
            ):
                rest = rest_apart(term.arg, j)
                yield from one(Sigma(Lam(param, nary(UMul, [a, Squash(rest)]))), facts)
                return


def _unot_nat(term: Term, facts: Facts) -> Iterator[Term]:
    """`UNot(0)` → 1 and `UNot(n)` → 0 for `n > 0`: `UNot` is `1 ∸ ‖·‖` (design/laws.md
    B4; design/normalize.md §3.3)."""
    if isinstance(term, UNot) and isinstance(term.arg, Nat):
        yield from one(Nat(1 if term.arg.value == 0 else 0), facts)


def _unot_indicator(term: Term, facts: Facts) -> Iterator[Term]:
    """`UNot([b₁]·…·[bₙ])` → `[¬b ∨ IsNull(b)]` for `b = b₁ ∧ … ∧ bₙ`, "`b` is not
    TRUE", and `[¬b]` where `b` is never NULL: `UNot([b]) = [¬b] + [b IS UNKNOWN]`
    by Kleene's trichotomy. A sub-bag without Σs or generators is a condition
    (design/laws.md §1; design/normalize.md §3.3)."""
    if not isinstance(term, UNot):
        return
    found = factors(term.arg)
    conds = [f.cond for f in found if isinstance(f, Indicator)]
    if len(conds) < len(found):
        return
    b = nary(And3, conds)
    if facts.establish(NotNull(b, ())):
        yield from one(Indicator(Not3(b)), facts)
    else:
        yield from one(Indicator(Or3((Not3(b), IsNull(b)))), facts)


RULES = (
    SQUASH_ONE,
    Procedure("squash.absorb", _absorb, (Squash, UNot)),
    Procedure("squash.unique", _unique, (Squash,)),
    UNOT_ADD,
    UNOT_UNOT,
    Procedure("unot.nat", _unot_nat, (UNot,)),
    Procedure("unot.indicator", _unot_indicator, (UNot,)),
    UMIN_SAME,
    UMONUS_ZERO,
    UMONUS_FROM_ZERO,
    UMIN_ONE,
    UMONUS_ONE,
)
