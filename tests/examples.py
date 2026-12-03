"""The translation examples of design/uexpr.md §5.2 and §7, built by hand with named
variables, as the translator builds them: every SELECT is staged (§9). Schema:
r(a, b, c) and s(b, c), all Int, with the unqualified table paths ("r",) and
("s",). `left_join` is the §7 form after normalization, with explicit de Bruijn
indices."""

from collections.abc import Callable

from parseval.ir.binding import abstract, fresh, instantiate
from parseval.ir.sorts import BOOL, INT, FnSort, Sort, TupleSort, U
from parseval.ir.terms import (
    EQ3,
    GT3,
    And3,
    App,
    Asc,
    Attr,
    BVar,
    Case,
    Const,
    Count,
    Exists,
    FVar,
    Indicator,
    IsNull,
    Lam,
    Limit,
    Max,
    Min,
    Not3,
    Null,
    NullSafeEQ,
    Or3,
    OrderBy,
    Rel,
    Scalar,
    Sigma,
    Squash,
    Sum,
    Term,
    Tuple,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UNot,
)

R = TupleSort((INT, INT, INT))
S = TupleSort((INT, INT))
INT1 = TupleSort((INT,))
INT2 = TupleSort((INT, INT))
JOINED = TupleSort((INT,) * 5)


def sigma(param: Sort, body: Term) -> Sigma:
    return Sigma(Lam(param, body))


def mul(*args: Term) -> UMul:
    return UMul(args)


def same(left: Term, right: Term) -> Indicator:
    return Indicator(NullSafeEQ(left, right))


def row(*items: Term) -> Tuple:
    return Tuple(items)


def five() -> Const:
    return Const(5, INT)


def columns(var: Term, count: int) -> list[Term]:
    return [Attr(var, i) for i in range(count)]


# ---- the stages of a SELECT ----------------------------------------------------------


def stage(
    table: str, sort: TupleSort, where: Callable[[FVar], Term] | None = None
) -> Lam:
    """`F = λx. Σ_r T(r) · [where(r)] · [x ≡ (r.0, …)]` for `FROM table r`."""
    x, r = fresh(sort, "x"), fresh(sort, table)
    test = [] if where is None else [Indicator(where(r))]
    body = UMul((Rel((table,), r), *test, same(x, row(*columns(r, len(sort.columns))))))
    return abstract(x, Sigma(abstract(r, body)))


def select(
    bag: Lam, outputs: Callable[[FVar], list[Term]], distinct: bool = False
) -> Lam:
    """`λt. Σ_w P(w) · [t ≡ (outputs(w))]`, squashed for DISTINCT."""
    w = fresh(bag.param, "w")
    values = outputs(w)
    t = fresh(TupleSort(tuple(v.sort for v in values)), "t")  # type: ignore[misc]
    total: Term = Sigma(abstract(w, mul(App(bag, w), same(t, row(*values)))))
    return abstract(t, Squash(total) if distinct else total)


def r_where(cond: Callable[[FVar], Term]) -> Lam:
    """SELECT r.a FROM R r WHERE cond(r)."""
    return select(stage("r", R, cond), lambda w: [Attr(w, 0)])


def correlated(r: FVar) -> Lam:
    """SELECT 1 FROM S s WHERE s.c = r.c, for the outer `r`."""
    inner = stage("s", S, lambda s: EQ3(Attr(s, 1), Attr(r, 2)))
    return select(inner, lambda w: [Const(1, INT)])


def s_b() -> Lam:
    """SELECT s.b FROM S s"""
    return select(stage("s", S), lambda w: [Attr(w, 0)])


def eq_any(q: Lam, r: FVar) -> Or3:
    """r.a = ANY (q) per §5.5, with q β-reduced at u."""
    u = fresh(INT1, "u")
    cmp = EQ3(Attr(r, 0), Attr(u, 0))
    member = instantiate(q, u)

    def some(test: Term) -> Exists:
        return Exists(abstract(u, mul(member, Indicator(test))))

    unknown = Case(((some(IsNull(cmp)), Null(BOOL)),), Const(False, BOOL))
    return Or3((some(cmp), unknown))


# ---- the examples ----------------------------------------------------------------------


def select_where() -> Lam:
    return r_where(lambda r: GT3(Attr(r, 1), five()))


def distinct() -> Lam:
    return select(stage("r", R), lambda w: [Attr(w, 0)], distinct=True)


def group_by_sum() -> Lam:
    # G = λg. ‖Σ_x F(x)·[g ≡ (x.0, Sum(λv. Σ_y F(y)·[y.0 ≡ x.0]·[v ≡ y.1]))]‖
    f = stage("r", R)
    x, y, v, g = fresh(R, "x"), fresh(R, "y"), fresh(INT, "v"), fresh(INT2, "g")
    inner = mul(App(f, y), same(Attr(y, 0), Attr(x, 0)), same(v, Attr(y, 1)))
    total = Sum(abstract(v, Sigma(abstract(y, inner))))
    keyed = mul(App(f, x), same(g, row(Attr(x, 0), total)))
    grouped = abstract(g, Squash(Sigma(abstract(x, keyed))))
    return select(grouped, lambda w: [Attr(w, 0), Attr(w, 1)])


def aggregated(aggregate: Callable[[Lam], Term]) -> Lam:
    """SELECT agg FROM R: `G = λg. [g ≡ (agg)]`, exactly one row."""
    g = fresh(INT1, "g")
    grouped = abstract(g, same(g, row(aggregate(stage("r", R)))))
    return select(grouped, lambda w: [Attr(w, 0)])


def sum_distinct() -> Lam:
    # Sum(λv. ‖Σ_y F(y)·[v ≡ y.1]‖)
    def total(f: Lam) -> Term:
        y, v = fresh(R, "y"), fresh(INT, "v")
        return Sum(
            abstract(v, Squash(Sigma(abstract(y, mul(App(f, y), same(v, Attr(y, 1)))))))
        )

    return aggregated(total)


def count_star() -> Lam:
    # Count(λy. F(y))
    def count(f: Lam) -> Term:
        y = fresh(R, "y")
        return Count(abstract(y, App(f, y)))

    return aggregated(count)


def min_b() -> Lam:
    # Min(λv. Σ_y F(y)·[v ≡ y.1])
    def least(f: Lam) -> Term:
        y, v = fresh(R, "y"), fresh(INT, "v")
        return Min(abstract(v, Sigma(abstract(y, mul(App(f, y), same(v, Attr(y, 1)))))))

    return aggregated(least)


def left_join() -> Lam:
    # R r LEFT JOIN S s ON r.c = s.c
    # matched: inside Σ_s: s = 0, r = 1, t = 2
    s, r, t = BVar(0, S), BVar(1, R), BVar(2, JOINED)
    on = Indicator(EQ3(Attr(r, 2), Attr(s, 1)))
    out = row(*(Attr(r, i) for i in range(3)), Attr(s, 0), Attr(s, 1))
    matched = sigma(R, sigma(S, mul(Rel(("r",), r), Rel(("s",), s), on, same(t, out))))
    # unmatched: inside Σ_r: r = 0, t = 1; inside the inner Σ_s: s = 0, r = 1
    r0, t1 = BVar(0, R), BVar(1, JOINED)
    inner_on = Indicator(EQ3(Attr(BVar(1, R), 2), Attr(BVar(0, S), 1)))
    no_match = UNot(sigma(S, mul(Rel(("s",), BVar(0, S)), inner_on)))
    padded = row(*(Attr(r0, i) for i in range(3)), Null(INT), Null(INT))
    unmatched = sigma(R, mul(Rel(("r",), r0), no_match, same(t1, padded)))
    return Lam(JOINED, UAdd((matched, unmatched)))


def correlated_exists() -> Lam:
    return r_where(lambda r: Exists(correlated(r)))


def or_exists() -> Lam:
    return r_where(
        lambda r: Or3((GT3(Attr(r, 0), Const(1, INT)), Exists(correlated(r))))
    )


def not_exists() -> Lam:
    return r_where(lambda r: Not3(Exists(correlated(r))))


def and_exists() -> Lam:
    return r_where(
        lambda r: And3((GT3(Attr(r, 0), Const(1, INT)), Exists(correlated(r))))
    )


def in_subquery() -> Lam:
    return r_where(lambda r: eq_any(s_b(), r))


def not_in_subquery() -> Lam:
    return r_where(lambda r: Not3(eq_any(s_b(), r)))


def combine(op: str, a: Term, b: Term) -> Term:
    """The U-expression of `Q1 op Q2`, given `a = Q1(t)` and `b = Q2(t)`."""
    match op:
        case "UNION ALL":
            return UAdd((a, b))
        case "UNION":
            return Squash(UAdd((a, b)))
        case "INTERSECT ALL":
            return UMin(a, b)
        case "INTERSECT":
            return Squash(mul(a, b))
        case "EXCEPT ALL":
            return UMonus(a, b)
        case "EXCEPT":
            return mul(Squash(a), UNot(b))
    raise ValueError(op)


def set_operation(op: str) -> Lam:
    t = BVar(0, INT1)
    return Lam(INT1, combine(op, App(select_where(), t), App(s_b(), t)))


def projected_ab() -> Lam:
    # SELECT r.a, r.b FROM R r
    return select(stage("r", R), lambda w: [Attr(w, 0), Attr(w, 1)])


def order_by_limit() -> Limit:
    # SELECT r.a, r.b FROM R r ORDER BY r.a LIMIT 10
    key = Asc(Lam(INT2, Attr(BVar(0, INT2), 0)), nulls_first=True)
    return Limit(OrderBy(projected_ab(), (key,), 2), Const(10, INT), Const(0, INT))


def order_by_hidden_column() -> OrderBy:
    # SELECT r.a FROM R r ORDER BY r.b  ⇒  wide rows (r.a, r.b), one visible column
    key = Asc(Lam(INT2, Attr(BVar(0, INT2), 1)), nulls_first=True)
    return OrderBy(projected_ab(), (key,), 1)


def scalar_subquery() -> Lam:
    # WHERE r.a = (SELECT MAX(s.b) FROM S s): Scalar of λu. Σ_g G(g)·[u ≡ (g.0)]
    # with G = λg. [g ≡ (Max(λv. Σ_y F(y)·[v ≡ y.0]))]
    f = stage("s", S)
    y, v, g = fresh(S, "y"), fresh(INT, "v"), fresh(INT1, "g")
    biggest = Max(abstract(v, Sigma(abstract(y, mul(App(f, y), same(v, Attr(y, 0)))))))
    grouped = abstract(g, same(g, row(biggest)))
    value = Scalar(select(grouped, lambda w: [Attr(w, 0)]))
    return r_where(lambda r: EQ3(Attr(r, 0), value))


SET_OPERATIONS = [
    "UNION ALL",
    "UNION",
    "INTERSECT ALL",
    "INTERSECT",
    "EXCEPT ALL",
    "EXCEPT",
]

EXAMPLES: dict[str, tuple[Term, Sort]] = {
    "select_where": (select_where(), FnSort(INT1, U)),
    "distinct": (distinct(), FnSort(INT1, U)),
    "group_by_sum": (group_by_sum(), FnSort(INT2, U)),
    "sum_distinct": (sum_distinct(), FnSort(INT1, U)),
    "count_star": (count_star(), FnSort(INT1, U)),
    "min_b": (min_b(), FnSort(INT1, U)),
    "left_join": (left_join(), FnSort(JOINED, U)),
    "correlated_exists": (correlated_exists(), FnSort(INT1, U)),
    "or_exists": (or_exists(), FnSort(INT1, U)),
    "not_exists": (not_exists(), FnSort(INT1, U)),
    "and_exists": (and_exists(), FnSort(INT1, U)),
    "in_subquery": (in_subquery(), FnSort(INT1, U)),
    "not_in_subquery": (not_in_subquery(), FnSort(INT1, U)),
    **{op: (set_operation(op), FnSort(INT1, U)) for op in SET_OPERATIONS},
    "order_by_limit": (order_by_limit(), FnSort(INT2, U)),
    "order_by_hidden_column": (order_by_hidden_column(), FnSort(INT1, U)),
    "scalar_subquery": (scalar_subquery(), FnSort(INT1, U)),
}
LAMBDAS = [name for name, (term, _) in EXAMPLES.items() if isinstance(term, Lam)]
