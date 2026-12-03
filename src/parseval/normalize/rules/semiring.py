"""`semiring.*`: flattening, units and `Nat` arithmetic (design/normalize.md §3.2), and
distributing `·` over `+` (§3.3)."""

from __future__ import annotations

import math
from collections.abc import Iterator

from parseval.ir.facts import Facts
from parseval.ir.structure import is_condition, nary
from parseval.ir.terms import And3, Nat, Or3, Term, UAdd, UMul
from parseval.normalize.rule import Procedure, Rule
from parseval.normalize.rules.common import REST, one


def _flatten(term: Term, facts: Facts) -> Iterator[Term]:
    """`f(…, f(a, b), …)` → `f(…, a, b, …)` for `+`, `·`, `∧` and `∨` (design/normalize.md
    §3.2)."""
    if isinstance(term, (UAdd, UMul, And3, Or3)) and any(
        type(arg) is type(term) for arg in term.args
    ):
        yield from one(nary(type(term), term.args), facts)


def _nat(term: Term, facts: Facts) -> Iterator[Term]:
    """Two or more constants of a sum or product folded into one (design/normalize.md
    §3.2)."""
    if not isinstance(term, (UAdd, UMul)):
        return
    nats = [arg.value for arg in term.args if isinstance(arg, Nat)]
    if len(nats) < 2:
        return
    value = sum(nats) if isinstance(term, UAdd) else math.prod(nats)
    others = [arg for arg in term.args if not isinstance(arg, Nat)]
    yield from one(nary(type(term), [Nat(value), *others]), facts)


def _distribute(term: Term, facts: Facts) -> Iterator[Term]:
    """`a·(b + c)` → `a·b + a·c` for a sum that holds a bag (a UNION ALL, a ROLLUP, a
    LEFT JOIN), not for a sum of conditions (design/normalize.md §3.3)."""
    if not isinstance(term, UMul):
        return
    for i, arg in enumerate(term.args):
        if isinstance(arg, UAdd) and not is_condition(arg):
            others = [*term.args[:i], *term.args[i + 1 :]]
            summands = [nary(UMul, [*others, s]) for s in arg.args]
            yield from one(nary(UAdd, summands), facts)
            return


ADD_ZERO = Rule("semiring.add_zero", (REST,), UAdd((Nat(0), REST)), REST, rest=(REST,))
MUL_ONE = Rule("semiring.mul_one", (REST,), UMul((Nat(1), REST)), REST, rest=(REST,))
MUL_ZERO = Rule(
    "semiring.mul_zero", (REST,), UMul((Nat(0), REST)), Nat(0), rest=(REST,)
)

RULES = (
    Procedure("semiring.flatten", _flatten, (UAdd, UMul, And3, Or3)),
    Procedure("semiring.nat", _nat, (UAdd, UMul)),
    ADD_ZERO,
    MUL_ONE,
    MUL_ZERO,
    Procedure("semiring.distribute", _distribute, (UMul,)),
)
