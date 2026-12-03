"""What an aggregate reads of its bag (design/normalize.md §3.3): `agg.values`, its
elements that are not NULL; `agg.support`, which values occur, not how
often, so the bag of `MIN` and `MAX` may be squashed; `agg.single`, the one value of
a bag of at most one; `agg.nonempty`, whether a count's bag has a row."""

from __future__ import annotations

from collections.abc import Iterator
from fractions import Fraction

from parseval.ir.binding import mentions, shift
from parseval.ir.facts import AtMostOne, Facts, Fits
from parseval.ir.sorts import NumericSort, ScalarSort, Sort, TupleSort
from parseval.ir.structure import (
    addends,
    bound_value,
    factors,
    nary,
    sigmas,
    summand_term,
)
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    NEQ3,
    Aggregate,
    App,
    Avg,
    BVar,
    Cast,
    Compare3,
    Const,
    Count,
    Exists,
    Indicator,
    IsNull,
    Lam,
    Max,
    Min,
    Not3,
    NullSafeEQ,
    Scalar,
    Sigma,
    Squash,
    Sum,
    Term,
    Tuple,
    UAdd,
    UMul,
)
from parseval.normalize.rule import Procedure
from parseval.normalize.rules.common import CONVERSE, one


def _support(term: Term, facts: Facts) -> Iterator[Term]:
    """`A(λv. B(v))` → `A(λv. ‖B(v)‖)` for `A` among `Min` and `Max`, which read which
    values occur and not how often (design/laws.md B5), when `B(v)` is not known to be
    at most 1, where `squash.at_most_one` would drop the squash again."""
    match term:
        case Min(bag=Lam(param=v, body=body)) | Max(bag=Lam(param=v, body=body)):
            if not facts.at_most_one(body):
                yield from one(term.rebuild([Lam(v, Squash(body))]), facts)


def _values(term: Term, facts: Facts) -> Iterator[Term]:
    """`Agg(λv. B(v))` → `Agg(λv. B(v)·[¬IsNull(v)])` for an aggregate of values,
    unless every summand of `B` shows `v` never NULL, as every summand of the empty
    bag does: each skips NULL elements (design/normalize.md §3.3)."""
    match term:
        case (
            Sum(bag=bag) | Avg(bag=bag) | Min(bag=bag) | Max(bag=bag) | Count(bag=bag)
        ) if isinstance(bag, Lam) and isinstance(bag.param, ScalarSort):
            v = BVar(0, bag.param)
            if addends(bag.body) and v not in facts.shown_in(bag.body):
                yield from one(term.rebuild([_non_null(bag)]), facts)


def _non_null(bag: Lam) -> Lam:
    """`λv. B(v)·[¬IsNull(v)]` for `bag = λv. B(v)`: the elements of `bag` that are
    not NULL."""
    kept = Indicator(Not3(IsNull(BVar(0, bag.param))))
    return Lam(bag.param, nary(UMul, [bag.body, kept]))


def _single(term: Term, facts: Facts) -> Iterator[Term]:
    """`A(λv. B(v))` → `Scalar(λt. Σ_v B(v)·[t ≡ (v)])` for `A` among `Sum`, `Avg`,
    `Min` and `Max` when `Σ_v B(v) ≤ 1`: each is the one element of such a bag and
    NULL on the empty one, as the scalar subquery `SELECT v FROM B` is; cast to the
    aggregate's sort where that is wider, which is exact (design/laws.md §3, an
    aggregate of at most one value). Decided at the aggregate, whose bag is the scope
    of `v`."""
    match term:
        case (
            Sum(bag=Lam(param=ScalarSort() as v) as bag)
            | Avg(bag=Lam(param=ScalarSort() as v) as bag)
            | Min(bag=Lam(param=ScalarSort() as v) as bag)
            | Max(bag=Lam(param=ScalarSort() as v) as bag)
        ):
            pass
        case _:
            return
    row = TupleSort((v,))
    selected = Indicator(NullSafeEQ(BVar(1, row), Tuple((BVar(0, v),))))
    body = nary(UMul, [shift(bag.body, 1, 1), selected])
    value: Term = Scalar(Lam(row, Sigma(Lam(v, body))))
    match term.sort:
        case ScalarSort() as sort if sort != value.sort:
            value = Cast(value, sort)
    yield from one(value, facts, AtMostOne(Sigma(bag)))


def _nested(term: Term, facts: Facts) -> Iterator[Term]:
    """`A(λv. Σ_x F(x)·[v ≡ A(λw. G(x, w))]·[¬IsNull(v)])` → `A(λw. Σ_x F(x)·G(x, w))`
    for `A` among `Sum`, `Min` and `Max`, in each summand of the bag, where each
    group's aggregate fits `v`'s sort: each is a homomorphism of bags with NULL as its
    unit, so the aggregate of each group's aggregate, as often as the group occurs, is
    the aggregate of the groups' elements. `Min` and `Max` read only the support of
    their bag (`agg.support`), so for them the law holds under its squash too; `Sum`
    counts each group's sum as often as it occurs, which a squash forgets (design/laws.md
    §3, aggregates of aggregates). Decided at the outer aggregate, whose bag is the
    scope of `v`."""
    match term:
        case (
            Min(bag=Lam(param=v, body=Squash(arg=body)))
            | Max(bag=Lam(param=v, body=Squash(arg=body)))
        ):
            squashed = True
        case (
            Sum(bag=Lam(param=v, body=body))
            | Min(bag=Lam(param=v, body=body))
            | Max(bag=Lam(param=v, body=body))
        ):
            squashed = False
        case _:
            return
    found = [_ungrouped(part, v, type(term)) for part in addends(body)]
    lams = [lam for _, lam in found if lam is not None]
    if not found or len(lams) != len(found) or len({lam.param for lam in lams}) != 1:
        return
    w = lams[0].param
    rebuilt = nary(UAdd, [part for part, _ in found if part is not None])
    new = type(term)(Lam(w, Squash(rebuilt) if squashed else rebuilt))
    # The rewrite keeps the aggregate's sort, as every rewrite does.
    if new.sort != term.sort:
        return
    yield from one(new, facts, *(Fits(type(term)(lam), v) for lam in lams))


def _ungrouped(part: Term, v: Sort, kind: type[Term]) -> tuple[Term | None, Lam | None]:
    """For a summand `Σ_x F(x)·[v ≡ A(λw. G)]·[¬IsNull(v)]` of an aggregate `kind`'s
    bag, `Σ_x F(x)·(λw. G)(w)` with `w` where `v` stood, and `λw. G`; `(None, None)`
    when `v` is bound otherwise or read by another factor."""
    params, product = sigmas(part)
    n = len(params)
    value = BVar(n, v)
    lam: Lam | None = None
    rest: list[Term] = []
    for f in factors(product):
        s = bound_value(f, n)
        match s:
            case Aggregate(bag=Lam() as bag) if lam is None and type(s) is kind:
                lam = bag
                continue
        if f is Indicator(Not3(IsNull(value))):
            continue
        if mentions(f, n):
            return None, None
        rest.append(f)
    if lam is None:
        return None, None
    applied = App(lam, BVar(n, lam.param))
    return summand_term(params, [*rest, applied]), lam


# ---- a count against zero -------------------------------------------------------------

# The comparisons `n θ k` of a count `n` with a constant `k` that state, over the
# naturals, that its bag has a row (True) or has none (False). A count is never NULL,
# so `≡` is `=` on it.
_NONEMPTY: dict[tuple[type[Term], int], bool] = {
    (GT3, 0): True,
    (GTE3, 1): True,
    (NEQ3, 0): True,
    (EQ3, 0): False,
    (NullSafeEQ, 0): False,
    (LTE3, 0): False,
    (LT3, 1): False,
}


def _nonempty(term: Term, facts: Facts) -> Iterator[Term]:
    """`0 < Count(λv. B(v))` → `Exists(λv. B(v)·[¬IsNull(v)])` and `Count(λv. B(v)) =
    0` → `Not3(Exists(λv. B(v)·[¬IsNull(v)]))`, and so for each comparison with a
    constant that states the same over the naturals: `Count` is the number of its
    bag's elements that are not NULL, never NULL itself, and `0 < n` is `‖n‖`
    (design/laws.md §3 a count against zero; design/normalize.md §3.3). A row is never
    NULL, so `COUNT(*)` keeps its bag."""
    match term:
        case Compare3(left=left, right=right) | NullSafeEQ(left=left, right=right):
            pass
        case _:
            return
    kind: type[Term]
    match left, right:
        case Count() as n, Const() as k:
            kind = type(term)
        case Const() as k, Count() as n:
            # `k θ n` as `n θ' k`.
            kind = CONVERSE[type(term)]
        case _:
            return
    if not isinstance(k.sort, NumericSort) or not isinstance(n.bag, Lam):
        return
    match k.value:
        case int() | Fraction() | float() as value if value in (0, 1):
            found = _NONEMPTY.get((kind, int(value)))
        case _:
            return
    if found is None:
        return
    bag = n.bag
    if isinstance(bag.param, ScalarSort):
        bag = _non_null(bag)
    exists = Exists(bag)
    yield from one(exists if found else Not3(exists), facts)


RULES = (
    Procedure("agg.values", _values, (Sum, Avg, Min, Max, Count)),
    Procedure("agg.support", _support, (Min, Max)),
    Procedure("agg.nested", _nested, (Sum, Min, Max)),
    Procedure("agg.single", _single, (Sum, Avg, Min, Max)),
    Procedure("agg.nonempty", _nonempty, (EQ3, NEQ3, LT3, LTE3, GT3, GTE3, NullSafeEQ)),
)
