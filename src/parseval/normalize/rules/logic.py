"""`logic.*`: double negation, negated comparisons, De Morgan, the units of the
Kleene connectives, `Case` with constant conditions, and comparisons and arithmetic
on NULL (design/normalize.md §3.2). All hold in three-valued logic."""

from __future__ import annotations

from collections.abc import Iterator

from parseval.ir.facts import Facts
from parseval.ir.sorts import BOOL, ScalarSort
from parseval.ir.structure import FALSE, TRUE
from parseval.ir.terms import (
    EQ3,
    LT3,
    LTE3,
    NEQ3,
    And3,
    Arithmetic,
    Case,
    Compare3,
    IsNull,
    Neg,
    Not3,
    Null,
    NullSafeEQ,
    Or3,
    Term,
)
from parseval.normalize.rule import AnyRule, Procedure, Rule
from parseval.normalize.rules.common import REST_BOOL, A, B, P, one

# Negated comparisons, straight to the canonical order (§3.1), which has no `>`.
OPPOSITE = {
    EQ3: lambda a, b: NEQ3(a, b),
    NEQ3: lambda a, b: EQ3(a, b),
    LT3: lambda a, b: LTE3(b, a),
    LTE3: lambda a, b: LT3(b, a),
}

NEGATED_COMPARISONS = tuple(
    Rule(f"logic.not_{cmp.__name__.lower()}", (A, B), Not3(cmp(A, B)), negated(A, B))
    for cmp, negated in OPPOSITE.items()
)

NOT_NOT = Rule("logic.not_not", (P,), Not3(Not3(P)), P)
AND_TRUE = Rule(
    "logic.and_true",
    (REST_BOOL,),
    And3((TRUE, REST_BOOL)),
    REST_BOOL,
    rest=(REST_BOOL,),
)
OR_FALSE = Rule(
    "logic.or_false",
    (REST_BOOL,),
    Or3((FALSE, REST_BOOL)),
    REST_BOOL,
    rest=(REST_BOOL,),
)
AND_FALSE = Rule(
    "logic.and_false", (REST_BOOL,), And3((FALSE, REST_BOOL)), FALSE, rest=(REST_BOOL,)
)
OR_TRUE = Rule(
    "logic.or_true", (REST_BOOL,), Or3((TRUE, REST_BOOL)), TRUE, rest=(REST_BOOL,)
)


def _de_morgan(term: Term, facts: Facts) -> Iterator[Term]:
    """`¬(a ∧ b ∧ …)` → `¬a ∨ ¬b ∨ …` and `¬(a ∨ b ∨ …)` → `¬a ∧ ¬b ∧ …`, all
    arguments at once (design/normalize.md §3.2)."""
    if isinstance(term, Not3) and isinstance(term.arg, (And3, Or3)):
        dual = Or3 if isinstance(term.arg, And3) else And3
        yield from one(dual(tuple(Not3(a) for a in term.arg.args)), facts)


def _case(term: Term, facts: Facts) -> Iterator[Term]:
    """Branches whose condition is a constant: FALSE or NULL are never taken; the
    first TRUE one is taken, and nothing after it is evaluated (design/normalize.md
    §3.2)."""
    if not isinstance(term, Case):
        return
    branches: list[tuple[Term, Term]] = []
    default = term.default
    changed = False
    for cond, value in term.branches:
        if cond == FALSE or isinstance(cond, Null):
            changed = True
            continue
        if cond == TRUE:
            default, changed = value, True
            break
        branches.append((cond, value))
    if not changed:
        return
    yield from one(Case(tuple(branches), default) if branches else default, facts)


def _not_case(term: Term, facts: Facts) -> Iterator[Term]:
    """`NOT CASE WHEN c THEN v … ELSE d END` → `CASE WHEN c THEN NOT v … ELSE NOT d
    END`: the same conditions and the same value are evaluated (design/normalize.md
    §3.2)."""
    if isinstance(term, Not3) and isinstance(term.arg, Case):
        case = term.arg
        branches = tuple((cond, Not3(value)) for cond, value in case.branches)
        yield from one(Case(branches, Not3(case.default)), facts)


def _strict(term: Term, facts: Facts) -> Iterator[Term]:
    """A comparison or arithmetic with a NULL operand → NULL: each is NULL wherever
    an operand is (design/uexpr.md §5.1)."""
    match term:
        case Compare3(left=a, right=b) if isinstance(a, Null) or isinstance(b, Null):
            yield from one(Null(BOOL), facts)
        case Arithmetic(left=a, right=b, sort=ScalarSort() as sort) if isinstance(
            a, Null
        ) or isinstance(b, Null):
            yield from one(Null(sort), facts)
        case Neg(arg=Null(sort=sort)):
            yield from one(Null(sort), facts)


def _same_null(term: Term, facts: Facts) -> Iterator[Term]:
    """`a ≡ NULL` → `IsNull(a)`: the meaning of `≡` at NULL (design/normalize.md
    §3.2)."""
    match term:
        case NullSafeEQ(left=a, right=Null()) | NullSafeEQ(left=Null(), right=a):
            yield from one(IsNull(a), facts)


RULES: tuple[AnyRule, ...] = (
    NOT_NOT,
    Procedure("logic.not_case", _not_case, (Not3,)),
    *NEGATED_COMPARISONS,
    Procedure("logic.de_morgan", _de_morgan, (Not3,)),
    AND_TRUE,
    OR_FALSE,
    AND_FALSE,
    OR_TRUE,
    Procedure("logic.case", _case, (Case,)),
    Procedure("logic.strict", _strict, (Compare3, Arithmetic, Neg)),
    Procedure("logic.same_null", _same_null, (NullSafeEQ,)),
)
