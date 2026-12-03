"""`indicator.*`: collapsing conditions into multiplicities (design/normalize.md §3.2,
§3.3; design/uexpr.md §5.5)."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping

from parseval.ir.binding import shift
from parseval.ir.facts import Facts
from parseval.ir.sorts import FnSort
from parseval.ir.structure import TRUE, columns, factors, nary, zero_one
from parseval.ir.terms import (
    EQ3,
    And3,
    App,
    BVar,
    Case,
    Const,
    Exists,
    Indicator,
    IsNull,
    Lam,
    Nat,
    Not3,
    Null,
    NullSafeEQ,
    Or3,
    Sigma,
    Squash,
    Term,
    UAdd,
    UMul,
    UNot,
)
from parseval.normalize.rule import Procedure, Rule
from parseval.normalize.rules.common import A, Q, T, one

INDICATOR_TRUE = Rule("indicator.true", (), Indicator(TRUE), Nat(1))
SAME = Rule("indicator.same", (A,), Indicator(NullSafeEQ(A, A)), Nat(1))


def _never_true(cond: Term) -> bool:
    """Whether the condition `cond` is never TRUE: FALSE or NULL, a `Case` whose
    values all are, a conjunction with a conjunct that is, or a disjunction whose
    disjuncts all are (design/normalize.md §3.2)."""
    match cond:
        case Null() | Const(value=False):
            return True
        case Case(branches=branches, default=default):
            return all(_never_true(v) for _, v in branches) and _never_true(default)
        case And3(args=args):
            return any(_never_true(a) for a in args)
        case Or3(args=args):
            return all(_never_true(a) for a in args)
    return False


def _truth(term: Term, facts: Facts) -> Iterator[Term]:
    """`[b]` → 0 when `b` is never TRUE, and `[a ∨ b]` → `[b]` when `a` is: `[·]` asks
    only whether its condition is TRUE (design/normalize.md §3.2)."""
    if not isinstance(term, Indicator):
        return
    if _never_true(term.cond):
        yield from one(Nat(0), facts)
    elif isinstance(term.cond, Or3):
        kept = [a for a in term.cond.args if not _never_true(a)]
        if len(kept) < len(term.cond.args):
            yield from one(Indicator(nary(Or3, kept)), facts)


# A law on `[c]` that holds where scalars are never NULL: the replacement of `[c]`
# and its requirements, each met when any one of its scalars is never NULL; None
# where the law does not match.
NotNullLaw = Callable[[Indicator], tuple[Term, list[tuple[Term, ...]]] | None]


def _is_null(factor: Indicator) -> tuple[Term, list[tuple[Term, ...]]] | None:
    """`[IsNull(a)]` → 0 where `a` is never NULL (design/normalize.md §3.2)."""
    if isinstance(factor.cond, IsNull):
        return Nat(0), [(factor.cond.arg,)]
    return None


def _is_not_null(factor: Indicator) -> tuple[Term, list[tuple[Term, ...]]] | None:
    """`[¬IsNull(a)]` → 1 where `a` is never NULL (design/normalize.md §3.2)."""
    match factor.cond:
        case Not3(arg=IsNull(arg=a)):
            return Nat(1), [(a,)]
    return None


def _eq(factor: Indicator) -> tuple[Term, list[tuple[Term, ...]]] | None:
    """`[a = b]` → `[a ≡ b]` where, column by column, `a` or `b` is never NULL: where
    the other is NULL, `=` is UNKNOWN and `≡` FALSE, and `[·]` is 0 for both
    (design/normalize.md §3.2)."""
    if isinstance(factor.cond, EQ3):
        a, b = factor.cond.left, factor.cond.right
        pairs: list[tuple[Term, ...]] = list(zip(columns(a), columns(b), strict=True))
        return Indicator(NullSafeEQ(a, b)), pairs
    return None


def _met(
    requirements: list[tuple[Term, ...]],
    shown: Mapping[Term, frozenset[Term]],
    factor: Term,
    facts: Facts,
) -> bool:
    """Whether each requirement is met: one of its scalars never NULL where the
    factors of the product other than `factor` are positive, `shown` being what the
    product's factors show."""
    return all(
        any(facts.not_null_beside(s, shown, factor) for s in scalars)
        for scalars in requirements
    )


def _in_product(name: str, law: NotNullLaw) -> Procedure:
    """`law` on an indicator on its own, and on each indicator factor of a product,
    where it may use what the other factors show (design/normalize.md §5). What they
    show is one analysis of the product, made once; a result is built only where its
    requirements are met, since each would copy the product."""

    def apply(term: Term, facts: Facts) -> Iterator[Term]:
        if not isinstance(term, UMul | Indicator):
            return
        args = factors(term)
        shown: Mapping[Term, frozenset[Term]] | None = None
        for i, factor in enumerate(args):
            found = law(factor) if isinstance(factor, Indicator) else None
            if found is None:
                continue
            after, requirements = found
            if shown is None:
                shown = facts.shown_by(term)
            if _met(requirements, shown, factor, facts):
                yield from one(nary(UMul, [*args[:i], after, *args[i + 1 :]]), facts)

    return Procedure(name, apply, (UMul, Indicator))


IS_NULL = _in_product("indicator.is_null", _is_null)
NOT_NULL = _in_product("indicator.not_null", _is_not_null)
EQUAL = _in_product("indicator.eq", _eq)

# ---- subqueries ----------------------------------------------------------------------
# The subquery rules of design/uexpr.md §5.5: a subquery becomes bag structure. A
# condition otherwise stays whole (design/normalize.md §3.3).


def _exists(term: Term, facts: Facts) -> Iterator[Term]:
    """`[Exists(Q₁) ∨ … ∨ Exists(Qₙ)]` → `‖Σ_t Q₁(t) + … + Σ_t Qₙ(t)‖`, for `n ≥ 1`
    and every disjunct an `Exists`: `‖·‖` maps `+` to `∨`, and `Exists` is never
    UNKNOWN (design/laws.md §3 the existence of a union; design/normalize.md §3.3)."""
    if not isinstance(term, Indicator):
        return
    match term.cond:
        case Exists():
            disjuncts: tuple[Term, ...] = (term.cond,)
        case Or3(args=args):
            disjuncts = args
        case _:
            return
    bags = [d.bag for d in disjuncts if isinstance(d, Exists)]
    if len(bags) < len(disjuncts):
        return
    yield from one(Squash(nary(UAdd, [_total(q) for q in bags])), facts)


def _total(bag: Term) -> Sigma:
    """`Σ_t bag(t)`, the number of rows of `bag`."""
    sort = bag.sort
    assert isinstance(sort, FnSort)
    return Sigma(Lam(sort.param, App(shift(bag, 1), BVar(0, sort.param))))


_t = BVar(0, T)
NOT_EXISTS = Rule(
    "indicator.not_exists",
    (Q,),
    Indicator(Not3(Exists(Q))),
    UNot(Sigma(Lam(T, App(Q, _t)))),
)


def _and(term: Term, facts: Facts) -> Iterator[Term]:
    """`[a ∧ b ∧ …]` → `[a]·[b]·…`, all arguments at once (one at a time would nest a
    long conjunction as deep as it is long) (design/normalize.md §3.2)."""
    if isinstance(term, Indicator) and isinstance(term.cond, And3):
        yield from one(nary(UMul, [Indicator(a) for a in term.cond.args]), facts)


def _idempotent(term: Term, facts: Facts) -> Iterator[Term]:
    """A product with a 0/1 factor twice → the product with it once: `[b]·[b] = [b]`,
    and so for `‖B‖` and `UNot(B)`, each 0 or 1 (design/normalize.md §3.2)."""
    if isinstance(term, UMul):
        kept: list[Term] = []
        for f in term.args:
            if f in kept and zero_one(f):
                continue
            kept.append(f)
        if len(kept) < len(term.args):
            yield from one(nary(UMul, kept), facts)


RULES = (
    INDICATOR_TRUE,
    Procedure("indicator.truth", _truth, (Indicator,)),
    Procedure("indicator.and", _and, (Indicator,)),
    Procedure("indicator.idempotent", _idempotent, (UMul,)),
    SAME,
    IS_NULL,
    NOT_NULL,
    EQUAL,
    Procedure("indicator.exists", _exists, (Indicator,)),
    NOT_EXISTS,
)
