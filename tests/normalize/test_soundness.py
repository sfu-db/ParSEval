"""Every rule is sound (design/normalize.md §4, §9): the query before and after one
application observe the same outcome on random databases that satisfy the schema,
under a random tie-breaker and random interpretations of the uninterpreted
functions."""

from __future__ import annotations

import pytest
from examples import EXAMPLES
from invariants import problems
from rst import EXAMPLE_FACTS, FACTS, SCHEMA, query
from seeded import observed

from parseval.ir.binding import shift
from parseval.ir.facts import Facts
from parseval.ir.specs import Schema
from parseval.ir.structure import factors
from parseval.ir.terms import (
    Aggregate,
    App,
    BVar,
    Indicator,
    Lam,
    Max,
    Nat,
    Sigma,
    Squash,
    Sum,
    Term,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UNot,
)
from parseval.normalize.rules import SPNF
from parseval.normalize.strategy import spnf

# Child indices from the root, as in `Term.children`.
Path = tuple[int, ...]
# A rule applied once: its name, the position, and the whole term after.
Applied = tuple[str, Path, Term]

SEEDS = range(8)

QUERIES = [
    "SELECT a FROM r WHERE b > 1",
    "SELECT DISTINCT b FROM r",
    "SELECT b, SUM(c) FROM r GROUP BY b",
    "SELECT COUNT(*), SUM(c), AVG(c) FROM r",
    "SELECT r.a, s.b FROM r LEFT JOIN s ON r.c = s.c",
    "SELECT r.a, s.c FROM r JOIN s ON r.b = s.b WHERE s.c > 0",
    "SELECT r.a FROM r WHERE EXISTS (SELECT s.c / s.b FROM s WHERE s.c = r.c)",
    "SELECT r.a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.c = r.c)",
    "SELECT r.a FROM r WHERE r.b IN (SELECT s.b FROM s)",
    "SELECT r.a FROM r WHERE r.b NOT IN (SELECT s.b FROM s)",
    "SELECT r.a FROM r WHERE r.b > ALL (SELECT s.b FROM s WHERE s.c < 2)",
    "SELECT b FROM r UNION SELECT b FROM s",
    "SELECT b FROM r INTERSECT ALL SELECT b FROM s",
    "SELECT b FROM r EXCEPT SELECT b FROM s",
    "SELECT b FROM r EXCEPT ALL SELECT b FROM s",
    "SELECT a FROM r WHERE b = (SELECT MAX(b) FROM s)",
    "SELECT a, (SELECT s.c FROM s WHERE s.b = r.a) FROM r",
    "SELECT a, CASE WHEN b > 0 THEN c / b ELSE 0 END FROM r",
    "SELECT c / b FROM r WHERE b <> 0",
    "SELECT a FROM r WHERE b <> 0 AND c / b > 1",
    "SELECT a FROM r WHERE b IS NULL OR c IS NOT NULL",
    "SELECT a FROM r WHERE a IS NOT NULL AND NOT (b = 1 OR c = 2)",
    "SELECT x.b FROM (SELECT b, c FROM r WHERE c > 0) AS x WHERE x.b < 2",
    "SELECT a, RANK() OVER (ORDER BY b) FROM r",
    "SELECT a, ROW_NUMBER() OVER (ORDER BY a DESC) FROM r",
    "SELECT a FROM r ORDER BY b LIMIT 2",
    "SELECT a FROM r ORDER BY a LIMIT 5",
    "SELECT COUNT(*) FROM r LIMIT 3",
    "SELECT r.a, COUNT(*) FROM r JOIN s ON r.b = s.b GROUP BY r.a",
    "SELECT r.a, COUNT(*) FROM r LEFT JOIN s ON r.b = s.b GROUP BY r.a",
    # The padded side binds `COUNT(DISTINCT s.b)`'s parameter by `[x ≡ NULL]`, which
    # `logic.same_null` writes `[x IS NULL]`, a binding too (design/normalize.md §4.3).
    (
        "SELECT COUNT(DISTINCT r.a), COUNT(DISTINCT s.b) "
        "FROM r LEFT JOIN s ON r.b = s.b AND s.c = 1 WHERE r.c = 2"
    ),
    "SELECT t.k, r.b FROM t JOIN r ON t.r_a = r.a",
    "SELECT t.k FROM t WHERE EXISTS (SELECT 1 FROM r WHERE r.a = t.r_a)",
    "SELECT UPPER(v), d + 1 FROM t WHERE LENGTH(v) > 1",
    "SELECT COALESCE(b, c, 0), b + 2 * 3 FROM r WHERE 1 + 1 = 2",
    "SELECT r.a FROM r, s WHERE r.b = s.b AND r.c = s.c",
    # Patterns for particular rules.
    "SELECT t.k, r.b FROM t JOIN r ON t.k = r.a",
    "SELECT a FROM r WHERE NOT (b < 1) AND NOT (c <> 2) AND NOT (b >= c)",
    "SELECT a FROM r WHERE NOT (b > 1) OR NOT (c <= 2)",
    "SELECT a FROM r WHERE NOT (NOT (b = 1)) AND NOT (b = 1 AND c = 2)",
    "SELECT a FROM r WHERE TRUE AND b > 1",
    "SELECT a FROM r WHERE b > 1 AND FALSE",
    "SELECT a FROM r WHERE FALSE OR b > 1",
    "SELECT a FROM r WHERE b > 1 OR TRUE",
    "SELECT a FROM r WHERE NULL",
    "SELECT a FROM r WHERE b IS NOT DISTINCT FROM b",
    "SELECT a FROM r WHERE (b, c) = (1, 2)",
    "SELECT CASE WHEN 1 = 1 THEN b ELSE c END FROM r",
    "SELECT CASE WHEN 1 = 2 THEN b WHEN b > 0 THEN c ELSE a END FROM r",
    "SELECT DISTINCT b FROM r INTERSECT ALL SELECT DISTINCT b FROM s",
    "SELECT DISTINCT b FROM r EXCEPT ALL SELECT DISTINCT b FROM s",
    "SELECT b FROM r EXCEPT SELECT DISTINCT b FROM s",
    "SELECT b FROM r INTERSECT SELECT b FROM r",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT b FROM s UNION ALL SELECT c FROM s)",
    # A partial operation that fails wherever it is evaluated: its arbitrary value
    # (design/uexpr.md §5.4) must be the same before and after each step.
    "SELECT a FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.c = r.c) AND 1 / (b - b) > 0",
    "SELECT r.a FROM r, s WHERE r.b = s.b AND 1 / (s.c - s.c) > 0",
    "SELECT b FROM r EXCEPT ALL SELECT 1 / (c - c) FROM s",
    "SELECT DISTINCT b FROM r INTERSECT ALL SELECT DISTINCT 1 / (c - c) FROM s",
    "SELECT a FROM r WHERE b NOT IN (SELECT 1 / (c - c) FROM s)",
    "SELECT t.k FROM t WHERE EXISTS (SELECT 1 FROM r WHERE r.a = t.r_a) AND 1 / (t.k - t.k) > 0",
    "SELECT b FROM r WHERE a IS NULL",
    "SELECT a FROM r WHERE b IS NOT DISTINCT FROM NULL",
    "SELECT r.a FROM r LEFT JOIN t ON t.k = r.b",
    "SELECT DISTINCT r.a FROM r LEFT JOIN s ON s.b = r.b",
    "SELECT a FROM r WHERE c IS DISTINCT FROM NULL OR a IS NOT DISTINCT FROM NULL",
    "SELECT b FROM r WHERE FALSE UNION ALL SELECT b FROM s",
    "SELECT DISTINCT x.b FROM (SELECT DISTINCT b FROM s) AS x",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE FALSE)",
    # Keys and foreign keys.
    "SELECT r1.b FROM r r1, r r2 WHERE r1.a = r2.a AND r2.c > 0",
    "SELECT t.k FROM t, r WHERE t.r_a = r.a",
    "SELECT t.k FROM r, t WHERE r.a = t.r_a AND t.v = 'a'",
    "SELECT t.k FROM t WHERE EXISTS (SELECT * FROM r WHERE r.a = t.r_a AND t.k > 1)",
    "SELECT t.k, r.c FROM t, r WHERE t.r_a = r.a",
    # MIN and MAX read the support of their bag.
    "SELECT MIN(b), MAX(c) FROM s",
    "SELECT a FROM r WHERE b = 1 AND c > 0 AND b = 1",
    "SELECT a FROM r WHERE b = NULL OR c + NULL > 1 OR -CAST(NULL AS INT) < 0",
    "SELECT b, MIN(c) FROM s GROUP BY b",
    # A row is the tuple of its columns (design/laws.md B7), and the empty bag (B5).
    "SELECT b FROM r GROUP BY b",
    "SELECT r.a FROM r JOIN (SELECT DISTINCT b FROM s) d ON d.b = r.b",
    "SELECT u.x FROM u JOIN (SELECT DISTINCT x, y FROM u) d ON d.x = u.x AND d.y = u.y",
    "SELECT a FROM r WHERE b NOT IN (SELECT c FROM s WHERE c IS NOT NULL)",
    "SELECT COUNT(*), SUM(c), AVG(c), MIN(b), MAX(b) FROM r WHERE FALSE",
    # Aggregates of aggregates of one kind (design/laws.md §3).
    "SELECT SUM(g.total) FROM (SELECT b, SUM(c) AS total FROM s GROUP BY b) AS g",
    "SELECT MAX(g.m), MIN(g.n) FROM (SELECT b, MAX(c) AS m, MIN(c) AS n FROM s GROUP BY b) AS g",
    (
        "SELECT r.b, SUM(g.total) FROM r JOIN "
        "(SELECT r_a, SUM(d) AS total FROM t GROUP BY r_a) g ON g.r_a = r.a GROUP BY r.b"
    ),
    # An aggregate of at most one value (design/laws.md §3), cast where its sort is
    # wider.
    "SELECT a, (SELECT AVG(r2.c) FROM r AS r2 WHERE r2.a = r.b) FROM r",
    "SELECT a, (SELECT SUM(t.d) FROM t WHERE t.k = r.b) FROM r",
    "SELECT a, MIN(b), MAX(c), SUM(c) FROM r GROUP BY a",
    # A sub-bag that is one condition, NULL or never NULL (design/normalize.md §3.3).
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 WHERE r.b > 1)",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 WHERE r.a > 1)",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 WHERE r.a > 1 AND r.c < 2)",
    # Existence (design/laws.md §3): squashes absorbed under NOT EXISTS, a disjunction
    # of EXISTS, a count against zero.
    (
        "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.c = r.c "
        "AND s.b IN (SELECT r_a FROM t))"
    ),
    (
        "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s JOIN "
        "(SELECT DISTINCT r_a FROM t) d ON d.r_a = s.b WHERE s.c = r.c)"
    ),
    (
        "SELECT a FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.c = r.c) "
        "OR EXISTS (SELECT 1 FROM t WHERE t.r_a = r.a)"
    ),
    "SELECT a FROM r WHERE b IN (SELECT c FROM s) OR b IN (SELECT r_a FROM t)",
    (
        "SELECT a FROM r WHERE NOT (EXISTS (SELECT 1 FROM s WHERE s.c = r.c) "
        "OR EXISTS (SELECT 1 FROM t WHERE t.r_a = r.a))"
    ),
    (
        "SELECT COUNT(*) > 0, COUNT(c) = 0, 1 <= COUNT(b), COUNT(*) < 1, "
        "0 <> COUNT(c), COUNT(b) <= 0, COUNT(b) IS NOT DISTINCT FROM 0 FROM s"
    ),
    "SELECT b, CASE WHEN COUNT(c) > 0 THEN 1 ELSE 0 END FROM s GROUP BY b",
    # A join with a grouped view on its whole key (design/laws.md §3).
    (
        "SELECT r.a, g.m FROM r JOIN (SELECT b, MAX(c) AS m FROM s GROUP BY b) g "
        "ON g.b IS NOT DISTINCT FROM r.b"
    ),
    (
        "SELECT r.a FROM r JOIN (SELECT b, c, SUM(b) AS m FROM s GROUP BY b, c) g "
        "ON g.b IS NOT DISTINCT FROM r.b AND g.c IS NOT DISTINCT FROM r.c WHERE g.m > 0"
    ),
]


# Hand-built examples whose query is in QUERIES with the same shape, and which the
# strategies rewrite by the same rules.
WRITTEN_AS_SQL = {
    "select_where",
    "correlated_exists",
    "not_exists",
    "in_subquery",
    "not_in_subquery",
    "scalar_subquery",
    "UNION",
    "INTERSECT ALL",
    "EXCEPT ALL",
}


def _queries() -> list[tuple[str, Term, Facts]]:
    named = [
        (name, term, EXAMPLE_FACTS)
        for name, (term, _) in EXAMPLES.items()
        if name not in WRITTEN_AS_SQL
    ]
    translated = [(sql, query(sql), FACTS) for sql in QUERIES]
    return named + translated


CASES = _queries()


RULES = {rule.name: rule for rule in SPNF}


def replace(term: Term, path: Path, new: Term) -> Term:
    """`term` with the subterm at `path` replaced by `new`."""
    if not path:
        return new
    children = list(term.children)
    children[path[0]] = replace(children[path[0]], path[1:], new)
    return term.rebuild(children)


def subterm(term: Term, path: Path) -> Term:
    """The subterm of `term` at `path`."""
    for index in path:
        term = term.children[index]
    return term


def _positions(term: Term, path: Path = ()) -> list[Path]:
    """The paths of `term`'s subterms, outermost first."""
    found = [path]
    for i, child in enumerate(term.children):
        found += _positions(child, (*path, i))
    return found


def _once(term: Term, path: Path, facts: Facts) -> list[Applied]:
    """Each rule of `SPNF` that applies at `path` of `term`, applied once there, in
    the order `spnf` tries them."""
    here = subterm(term, path)
    return [
        (rule.name, path, replace(term, path, after))
        for rule in SPNF
        if rule.heads is None or isinstance(here, rule.heads)
        if (after := next(rule.apply(here, facts), None)) is not None
    ]


_APPLIED: dict[Term, list[Applied]] = {}


def applied(term: Term, facts: Facts) -> list[Applied]:
    """Each rule applied once at each position where `spnf` tries the rules on its
    way from `term`; once per case, as a case's term fixes its facts."""
    if term not in _APPLIED:
        found: list[Applied] = []
        normal = _walk(term, (), facts, found, set())
        assert normal is spnf(term, facts), "the walk is not the strategy's"
        _APPLIED[term] = found
    return _APPLIED[term]


def _walk(
    whole: Term, path: Path, facts: Facts, found: list[Applied], normal: set[Term]
) -> Term:
    """`whole` with its subterm at `path` normalized as `spnf` does: its children
    first, then the first rule that applies at its root, until none does. Where it
    tries the rules, each rule that applies is applied once, into `found`."""
    while (here := subterm(whole, path)) not in normal:
        for i in range(len(here.children)):
            whole = _walk(whole, (*path, i), facts, found, normal)
        once = _once(whole, path, facts)
        found += once
        if once:
            whole = once[0][2]
        else:
            # Every step is context-free: a normal form is one wherever it stands.
            normal.add(subterm(whole, path))
    return whole


def check_sound(term: Term, applications: list[Applied], schema: Schema) -> None:
    """Each application leaves every outcome of `term` unchanged and keeps the
    invariants of design/normalize.md §5."""
    expected = [observed(term, schema, seed) for seed in SEEDS]
    for rule, path, after in applications:
        assert not problems(after), f"{rule} at {path}: {problems(after)}"
        outcomes = [observed(after, schema, seed) for seed in SEEDS]
        assert outcomes == expected, f"{rule} changed the outcome at {path}"


@pytest.mark.parametrize(
    ("name", "term", "facts"), CASES, ids=[name for name, _, _ in CASES]
)
def test_every_rule_that_applies_on_the_way_to_spnf_is_sound(name, term, facts):
    check_sound(term, applied(term, facts), facts.schema)


# ---- single rules on terms that contain their pattern ----


def apply_once(rule_name: str, term: Term, facts: Facts) -> list[Applied]:
    """The named rule applied once, at the first position where it applies."""
    for path in _positions(term):
        for application in _once(term, path, facts):
            if application[0] == rule_name:
                return [application]
    raise AssertionError(f"{rule_name} applies nowhere")


def _bag(sql: str) -> Lam:
    bag = query(sql)
    assert isinstance(bag, Lam)
    return bag


def _around(make) -> Lam:
    """`λt. make(Q1(t), Q2(t))` for two one-column queries."""
    q1, q2 = _bag("SELECT b FROM r WHERE c > 0"), _bag("SELECT b FROM s")
    t = BVar(0, q1.param)
    return Lam(q1.param, make(App(q1, t), App(q2, t)))


SINGLE = [
    (
        "logic.not_not",
        query("SELECT a FROM r WHERE NOT (NOT (b IS NULL))"),
    ),
    ("indicator.idempotent", _around(lambda a, b: UMul((Squash(a), Squash(a), b)))),
    ("umin.same", _around(lambda a, b: UMin(a, a))),
    ("umonus.zero", _around(lambda a, b: UMonus(a, Nat(0)))),
    ("umonus.from_zero", _around(lambda a, b: UAdd((a, UMonus(Nat(0), b))))),
    ("unot.unot", _around(lambda a, b: UMul((a, UNot(UNot(b)))))),
    ("semiring.nat", _around(lambda a, b: UMul((Nat(2), Nat(3), a)))),
    ("unot.nat", _around(lambda a, b: UMul((a, UNot(Nat(0)))))),
    ("squash.absorb", _around(lambda a, b: Squash(UMul((Squash(a), b))))),
]


def _distinct_of_group_aggregates(kind: type[Max | Sum], name: str) -> Term:
    """The query `SELECT name(DISTINCT g.total) FROM (SELECT b, name(c) AS total FROM
    s GROUP BY b) g` in SPNF, with its outer aggregate's NULL guard moved under the
    squash: `A(λv. ‖Σ_x F(x)·[v ≡ A(λw. G)]·[¬IsNull(v)]‖)`, the shape `agg.nested`
    reads under a squash."""
    distinct = query(
        f"SELECT {name}(DISTINCT g.total) FROM "
        f"(SELECT b, {name}(c) AS total FROM s GROUP BY b) AS g"
    )
    normal = spnf(distinct, FACTS)
    for path in _positions(normal):
        match subterm(normal, path):
            case Aggregate(bag=Lam(param=v, body=UMul(args=args))) as outer if (
                type(outer) is kind
            ):
                guard = next(f for f in args if isinstance(f, Indicator))
                (squash,) = (f for f in args if isinstance(f, Squash))
                match squash.arg:
                    case Sigma(bag=Lam(param=x, body=body)):
                        under = UMul((*factors(body), shift(guard, 1)))
                        whole = kind(Lam(v, Squash(Sigma(Lam(x, under)))))
                        return replace(normal, path, whole)
    raise AssertionError(f"no {name} of a squashed bag")


def test_a_max_of_distinct_group_maxima_is_the_max_of_their_elements():
    """`Max` reads only its bag's support, so `agg.nested` applies under the squash
    (design/laws.md §3, aggregates of aggregates)."""
    term = _distinct_of_group_aggregates(Max, "MAX")
    check_sound(term, apply_once("agg.nested", term, FACTS), SCHEMA)


def test_a_sum_of_distinct_group_sums_is_not_the_sum_of_their_elements():
    """A squash forgets how often a group's sum occurs, which `Sum` counts: under it,
    `agg.nested` does not apply (design/laws.md §3)."""
    term = _distinct_of_group_aggregates(Sum, "SUM")
    rule = RULES["agg.nested"]
    assert not any(
        list(rule.apply(subterm(term, path), FACTS)) for path in _positions(term)
    )


@pytest.mark.parametrize(("rule", "term"), SINGLE, ids=[rule for rule, _ in SINGLE])
def test_single_rule_is_sound(rule, term):
    check_sound(term, apply_once(rule, term, FACTS), SCHEMA)


def test_every_rule_is_checked():
    """Every rule is checked against the evaluator: where it applies on the way to
    `spnf` on the cases above, or on its own."""
    used = {rule for _, term, facts in CASES for rule, _, _ in applied(term, facts)}
    alone = {rule for rule, _ in SINGLE}
    assert set(RULES) <= used | alone, sorted(set(RULES) - used - alone)
