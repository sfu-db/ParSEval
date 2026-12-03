"""Translating SQL to the IR (design/uexpr.md §9): the examples of §7 as the
hand-built terms of `examples.py`, the forms of one query that translate alike, each
clause's term, and what is unsupported or an error."""

from collections import Counter

import pytest
from examples import (
    INT1,
    JOINED,
    SET_OPERATIONS,
    R,
    S,
    and_exists,
    columns,
    combine,
    count_star,
    distinct,
    group_by_sum,
    in_subquery,
    left_join,
    min_b,
    not_exists,
    not_in_subquery,
    or_exists,
    order_by_hidden_column,
    order_by_limit,
    r_where,
    row,
    s_b,
    same,
    scalar_subquery,
    select,
    select_where,
    stage,
    sum_distinct,
)
from rst import EXAMPLE_SCHEMA, SCHEMA, query
from seeded import random_database, seeded_params

from parseval.ir.binding import abstract, fresh, instantiate
from parseval.ir.eval import evaluate
from parseval.ir.printer import pretty
from parseval.ir.sorts import (
    DECIMAL,
    FLOAT,
    INT,
    STRING,
    FnSort,
    ScalarSort,
    Sort,
    StringSort,
    TupleSort,
    U,
)
from parseval.ir.structure import before
from parseval.ir.terms import (
    EQ3,
    GT3,
    LTE3,
    Add,
    And3,
    App,
    Asc,
    Attr,
    BVar,
    Cast,
    Const,
    Count,
    Desc,
    Exists,
    FVar,
    Indicator,
    Lam,
    Limit,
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
    TieBreak,
    Tuple,
    UAdd,
    UMul,
)
from parseval.sql import Feature, QueryError, UnsupportedError, read_schema, translate


def q(sql: str) -> Term:
    """The term of `sql` over the tables ("r",) and ("s",) of the hand-built
    examples."""
    return translate(sql, EXAMPLE_SCHEMA)


def sigma_over(var: FVar, body: Term) -> Sigma:
    """`Σ_var body`, with `var` named."""
    return Sigma(abstract(var, body))


def _stage(query: Term) -> Lam:
    """The FROM/WHERE stage `F` of a SELECT `λt. Σ_w F(w) · …` (design/uexpr.md §9)."""
    assert isinstance(query, Lam) and isinstance(query.body, Sigma)
    rows = query.body.bag
    assert isinstance(rows, Lam) and isinstance(rows.body, UMul)
    applied = rows.body.args[0]
    assert isinstance(applied, App) and isinstance(applied.fn, Lam)
    return applied.fn


CORRELATED = "SELECT 1 FROM s WHERE s.c = r.c"
HAND_BUILT = [
    ("SELECT r.a FROM r WHERE r.b > 5", select_where),
    ("SELECT DISTINCT r.a FROM r", distinct),
    (f"SELECT r.a FROM r WHERE r.a > 1 OR EXISTS ({CORRELATED})", or_exists),
    (f"SELECT r.a FROM r WHERE NOT EXISTS ({CORRELATED})", not_exists),
    (f"SELECT r.a FROM r WHERE r.a > 1 AND EXISTS ({CORRELATED})", and_exists),
    ("SELECT r.a FROM r WHERE r.a IN (SELECT s.b FROM s)", in_subquery),
    ("SELECT r.a FROM r WHERE r.a = ANY (SELECT s.b FROM s)", in_subquery),
    ("SELECT r.a FROM r WHERE r.a = SOME (SELECT s.b FROM s)", in_subquery),
    ("SELECT r.a FROM r WHERE r.a NOT IN (SELECT s.b FROM s)", not_in_subquery),
    ("SELECT r.a, SUM(r.b) FROM r GROUP BY r.a", group_by_sum),
    ("SELECT SUM(DISTINCT r.b) FROM r", sum_distinct),
    ("SELECT COUNT(*) FROM r", count_star),
    ("SELECT MIN(r.b) FROM r", min_b),
    ("SELECT r.a FROM r WHERE r.a = (SELECT MAX(s.b) FROM s)", scalar_subquery),
    ("SELECT r.a, r.b FROM r ORDER BY r.a LIMIT 10", order_by_limit),
    ("SELECT r.a FROM r ORDER BY r.b", order_by_hidden_column),
]


@pytest.mark.parametrize(
    ("sql", "expected"), HAND_BUILT, ids=[sql for sql, _ in HAND_BUILT]
)
def test_matches_the_hand_built_examples(sql: str, expected: object) -> None:
    assert q(sql) == expected()  # type: ignore[operator]


def test_aliases_and_case_do_not_matter() -> None:
    expected = q("SELECT r.a FROM r WHERE r.b > 5")
    assert q("SELECT x.a AS foo FROM r AS x WHERE x.b > 5") == expected
    assert q("SELECT A FROM R WHERE B > 5") == expected


def test_join_forms_agree() -> None:
    on = q("SELECT r.a FROM r JOIN s ON r.c = s.c")
    assert q("SELECT r.a FROM r, s WHERE r.c = s.c") == on
    assert q("SELECT r.a FROM r CROSS JOIN s WHERE r.c = s.c") == on
    assert q("SELECT r.a FROM (r JOIN s ON r.c = s.c)") == on
    x, rv, sv = fresh(JOINED, "x"), fresh(R, "r"), fresh(S, "s")
    body = UMul(
        (
            Rel(("r",), rv),
            Rel(("s",), sv),
            Indicator(EQ3(Attr(rv, 2), Attr(sv, 1))),
            same(x, row(*columns(rv, 3), *columns(sv, 2))),
        )
    )
    f = abstract(x, sigma_over(rv, sigma_over(sv, body)))
    assert on == select(f, lambda w: [Attr(w, 0)])


def test_a_left_join_is_the_hand_built_left_join_under_its_select() -> None:
    """The stage of `SELECT * FROM r LEFT JOIN s ON r.c = s.c` ranges over the rows
    of the §7 left join."""
    x, j = fresh(JOINED, "x"), fresh(JOINED, "j")
    body = UMul((instantiate(left_join(), j), same(x, row(*columns(j, 5)))))
    f = abstract(x, sigma_over(j, body))
    assert q("SELECT * FROM r LEFT JOIN s ON r.c = s.c") == select(
        f, lambda w: columns(w, 5)
    )


@pytest.mark.parametrize(("side", "parts"), [("RIGHT", 2), ("FULL", 3)])
def test_a_right_join_has_two_parts_and_a_full_join_three(
    side: str, parts: int
) -> None:
    query = q(f"SELECT r.a, s.b FROM r {side} JOIN s ON r.c = s.c")
    joined = _stage(query).body
    assert isinstance(joined, Sigma) and isinstance(joined.bag, Lam)
    union = joined.bag.body.args[0]  # type: ignore[attr-defined]
    assert isinstance(union, UAdd) and len(union.args) == parts


def test_cte_and_derived_table_agree() -> None:
    cte = q("WITH c AS (SELECT r.a FROM r) SELECT c.a FROM c")
    assert q("SELECT c.a FROM (SELECT r.a FROM r) AS c") == cte
    # The CTE is applied (β-reduced) at its variable in the stage of the query.
    inner = select(stage("r", R), lambda w: [Attr(w, 0)])
    x, v = fresh(INT1, "x"), fresh(INT1, "c")
    f = abstract(
        x, sigma_over(v, UMul((instantiate(inner, v), same(x, row(Attr(v, 0))))))
    )
    assert cte == select(f, lambda w: [Attr(w, 0)])


def test_cte_referenced_twice_gets_two_variables() -> None:
    query = q(
        "WITH c AS (SELECT r.a FROM r) SELECT x.a FROM c AS x, c AS y WHERE x.a = y.a"
    )
    outer = _stage(query).body
    assert isinstance(outer, Sigma) and isinstance(outer.bag, Lam)
    assert isinstance(outer.bag.body, Sigma)


@pytest.mark.parametrize(
    ("sql", "sort", "value"),
    [
        ("SELECT 1", TupleSort((INT,)), None),
        ("SELECT NULL", TupleSort((STRING,)), Null(STRING)),
    ],
)
def test_a_select_without_from_is_one_row_of_its_values(
    sql: str, sort: Sort, value: Term | None
) -> None:
    query = q(sql)
    assert isinstance(query, Lam) and query.param == sort
    if value is not None:
        assert query.body == same(BVar(0, sort), row(value))


def test_a_table_resolves_in_the_default_schema() -> None:
    ddl = "CREATE TABLE t (a INT); CREATE TABLE other.t (b INT)"
    postgres = read_schema(ddl, "postgres")
    unqualified = translate("SELECT a FROM t", postgres)
    assert translate("SELECT a FROM public.t", postgres) == unqualified
    assert translate("SELECT b FROM other.t", postgres) != unqualified


def test_all_is_the_negation_of_any() -> None:
    subquery = "(SELECT s.b FROM s WHERE s.c = r.c)"
    assert q(f"SELECT r.a FROM r WHERE r.a > ALL {subquery}") == q(
        f"SELECT r.a FROM r WHERE NOT (r.a <= ANY {subquery})"
    )


def test_a_correlated_scalar_subquery_is_the_scalar_of_its_select() -> None:
    def value(r: FVar) -> Term:
        inner = stage("s", S, lambda s: EQ3(Attr(s, 1), Attr(r, 2)))
        return Scalar(select(inner, lambda w: [Attr(w, 0)]))

    sql = "SELECT r.a FROM r WHERE r.a = (SELECT s.b FROM s WHERE s.c = r.c)"
    assert q(sql) == r_where(lambda r: EQ3(Attr(r, 0), value(r)))


def test_subqueries_translate_in_other_positions() -> None:
    assert q("SELECT r.a FROM r WHERE '5' IN (SELECT s.b FROM s)") == q(
        "SELECT r.a FROM r WHERE 5 IN (SELECT s.b FROM s)"
    )
    for sql in [
        "SELECT r.a FROM r WHERE (r.a, r.c) IN (SELECT s.b, s.c FROM s)",
        "SELECT r.a FROM r JOIN s ON s.b IN (SELECT r2.a FROM r AS r2)",
        "WITH c AS (SELECT s.b FROM s) SELECT r.a FROM r WHERE r.a IN (SELECT c.b FROM c)",
        f"SELECT r.a FROM r WHERE EXISTS (SELECT 1 FROM s WHERE EXISTS ({CORRELATED}))",
    ]:
        q(sql)


def test_group_by_forms_agree() -> None:
    expected = q("SELECT r.a, SUM(r.b) FROM r GROUP BY r.a")
    assert q("SELECT r.a, SUM(r.b) FROM r GROUP BY 1") == expected
    assert q("SELECT r.a AS x, SUM(r.b) FROM r GROUP BY x") == expected


def test_having_filters_the_group_rows() -> None:
    # HAVING reads the group row: λt. Σ_g G(g)·[g.1 > 1]·[t ≡ (g.0)]
    x, rv = fresh(R, "x"), fresh(R, "r")
    f = abstract(
        x, sigma_over(rv, UMul((Rel(("r",), rv), same(x, row(*columns(rv, 3))))))
    )
    y = fresh(R, "y")
    count = Count(abstract(y, UMul((App(f, y), same(Attr(y, 0), Attr(x, 0))))))
    g = fresh(TupleSort((INT, INT)), "g")
    groups = abstract(
        g, Squash(sigma_over(x, UMul((App(f, x), same(g, row(Attr(x, 0), count))))))
    )
    t = fresh(INT1, "t")
    having = Indicator(GT3(Attr(g, 1), Const(1, INT)))
    body = UMul((App(groups, g), having, same(t, row(Attr(g, 0)))))
    expected = abstract(t, sigma_over(g, body))
    assert q("SELECT r.a FROM r GROUP BY r.a HAVING COUNT(*) > 1") == expected


def test_where_filter_and_keys_reach_every_aggregate() -> None:
    query = q(
        "SELECT r.a, COUNT(r.b) FILTER (WHERE r.b > 1) FROM r WHERE r.c = 1 GROUP BY r.a"
    )
    # F inside G, and again inside the aggregate, where it is applied at x5.
    assert str(query) == (
        "λx0. Σx1. (λx2. ‖Σx3. (λx4. Σx5. r(x5) · [x5.2 = 1] · [x4 ≡ (x5.0, x5.1, x5.2)])"
        "(x3) · [x2 ≡ (x3.0, COUNT(λx4. Σx5. (λx6. Σx7. r(x7) · [x7.2 = 1] · "
        "[x6 ≡ (x7.0, x7.1, x7.2)])(x5) · [x5.0 ≡ x3.0] · [x5.1 > 1] · [x4 ≡ x5.1]))]‖)"
        "(x1) · [x0 ≡ (x1.0, x1.1)]"
    )


def test_each_aggregate_has_its_result_sort() -> None:
    query = q("SELECT AVG(r.a), MIN(r.b), COUNT(DISTINCT r.c), SUM(r.a + 0.5) FROM r")
    assert isinstance(query, Lam)
    assert query.param == TupleSort((DECIMAL, INT, INT, DECIMAL))


def _nodes(term: Term) -> list[Term]:
    """The distinct nodes of `term`, a shared subterm once."""
    seen: dict[int, Term] = {}
    stack = [term]
    while stack:
        node = stack.pop()
        if id(node) not in seen:
            seen[id(node)] = node
            stack.extend(node.children)
    return list(seen.values())


def test_aggregates_share_the_from_stage() -> None:
    query = q("SELECT r.a, SUM(r.b), MAX(r.c), COUNT(*) FROM r GROUP BY r.a")
    stages = {
        id(node.fn)
        for node in _nodes(query)
        if isinstance(node, App) and isinstance(node.fn, Lam)
    }
    # One F, shared by G and the three aggregates, and G itself.
    assert len(stages) == 2


def test_grouped_rows_keep_their_duplicates() -> None:
    # Two groups with the same sum are two rows: the projection is not squashed.
    query = q("SELECT SUM(r.b) FROM r GROUP BY r.a")
    assert isinstance(query, Lam) and isinstance(query.body, Sigma)
    distinct = q("SELECT DISTINCT SUM(r.b) FROM r GROUP BY r.a")
    assert isinstance(distinct, Lam) and isinstance(distinct.body, Squash)


def test_group_row_holds_keys_other_columns_and_aggregates() -> None:
    schema = read_schema("CREATE TABLE k (id INT PRIMARY KEY, v INT, w INT)")
    query = translate("SELECT k.v, k.id, COUNT(*) FROM k GROUP BY k.id", schema)
    assert str(query).endswith("[x0 ≡ (x1.1, x1.0, x1.2)]")
    by_expression = translate(
        "SELECT k.v + k.w, COUNT(*) FROM k GROUP BY k.v + k.w", schema
    )
    assert str(by_expression).endswith("[x0 ≡ (x1.0, x1.1)]")


def test_ctes_are_visible_in_every_nested_query() -> None:
    q("WITH w AS (SELECT r.a FROM r) SELECT (SELECT MIN(w.a) FROM w), MIN(s.b) FROM s")
    q("WITH w AS (SELECT r.a FROM r) SELECT w.a FROM w UNION SELECT s.b FROM s")


def test_order_by_keys_match_select_items_in_the_ir() -> None:
    expected = q("SELECT DISTINCT r.a FROM r ORDER BY r.a")
    assert q("SELECT DISTINCT(r.a) FROM r ORDER BY r.a") == expected
    assert q("SELECT DISTINCT (r.a + 1) FROM r ORDER BY r.a + 1") == q(
        "SELECT DISTINCT r.a + 1 FROM r ORDER BY 1"
    )


def test_canonical_spellings_translate_alike() -> None:
    in_list = q("SELECT r.a FROM r WHERE r.a IN (1, 2)")
    assert q("SELECT r.a FROM r WHERE r.a = ANY (ARRAY[1, 2])") == in_list
    assert q("SELECT r.a FROM r WHERE r.a = ANY ('{1, 2}')") == in_list
    assert q("SELECT r.a FROM r WHERE r.a = ANY ('{}')") == q(
        "SELECT r.a FROM r WHERE FALSE"
    )
    schema = read_schema("CREATE TABLE e (d DATE)", "postgres")
    literal = translate("SELECT e.d + INTERVAL '7 months' FROM e", schema)
    cast_form = translate("SELECT e.d + '7 months'::interval FROM e", schema)
    assert cast_form == literal


def test_grouping_set_forms_agree() -> None:
    def query(group_by: str) -> Term:
        return q(f"SELECT r.a, r.b, SUM(r.c) FROM r GROUP BY {group_by}")

    rollup = query("ROLLUP (r.a, r.b)")
    assert query("GROUPING SETS ((r.a, r.b), (r.a), ())") == rollup
    assert query("GROUPING SETS ((r.a, r.b))") == query("r.a, r.b")
    assert query("r.a, ROLLUP (r.b)") == query("GROUPING SETS ((r.a, r.b), (r.a))")
    assert q("SELECT r.a FROM r GROUP BY CUBE (r.a)") == q(
        "SELECT r.a FROM r GROUP BY ROLLUP (r.a)"
    )
    assert q("SELECT SUM(r.c) FROM r GROUP BY GROUPING SETS (())") == q(
        "SELECT SUM(r.c) FROM r"
    )


def test_grouping_sets_null_rolled_up_keys_and_set_grouping_bits() -> None:
    query = str(
        q("SELECT r.a, r.b, GROUPING(r.a, r.b) FROM r GROUP BY ROLLUP (r.a, r.b)")
    )
    # One branch per set: (a, b), (a) and (); GROUPING(a, b) is 0, 1 and 3.
    assert "[x2 ≡ (x3.0, x3.1, 0)]‖ + ‖" in query
    assert "[x2 ≡ (x3.0, NULL, 1)]‖ + [x2 ≡ (NULL, NULL, 3)]" in query


def test_a_window_aggregate_ranges_over_its_partition() -> None:
    # λt. Σ_x F(x)·[t ≡ (x.0, Sum(λv. Σ_y F(y)·[y.2 ≡ x.2]·[v ≡ y.1]))]
    x, rv = fresh(R, "x"), fresh(R, "r")
    f = abstract(
        x, sigma_over(rv, UMul((Rel(("r",), rv), same(x, row(*columns(rv, 3))))))
    )
    y, v = fresh(R, "y"), fresh(INT, "v")
    window = Sum(
        abstract(
            v,
            sigma_over(
                y, UMul((App(f, y), same(Attr(y, 2), Attr(x, 2)), same(v, Attr(y, 1))))
            ),
        )
    )
    t = fresh(TupleSort((INT, INT)), "t")
    expected = abstract(
        t, sigma_over(x, UMul((App(f, x), same(t, row(Attr(x, 0), window)))))
    )
    assert q("SELECT r.a, SUM(r.b) OVER (PARTITION BY r.c) FROM r") == expected


def test_window_frame_forms_agree() -> None:
    def query(over: str) -> Term:
        return q(f"SELECT r.a, SUM(r.b) OVER ({over}) FROM r")

    assert query("ORDER BY r.a RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW") == (
        query("ORDER BY r.a")
    )
    assert query("ORDER BY r.a RANGE UNBOUNDED PRECEDING") == query("ORDER BY r.a")
    assert query(
        "ORDER BY r.a RANGE BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING"
    ) == query("")


def test_a_window_function_may_read_groups_and_key_the_order_by() -> None:
    grouped = q(
        "SELECT r.a, SUM(SUM(r.b)) OVER (), DENSE_RANK() OVER (ORDER BY r.a) FROM r GROUP BY r.a"
    )
    assert isinstance(grouped, Lam) and grouped.param == TupleSort((INT, INT, INT))
    # The ORDER BY key is the selected window, not a hidden column.
    ordered = q(
        "SELECT r.a, RANK() OVER (ORDER BY r.b) FROM r ORDER BY RANK() OVER (ORDER BY r.b)"
    )
    assert isinstance(ordered, OrderBy) and ordered.visible == 2
    assert ordered.bag.sort == FnSort(TupleSort((INT, INT)), U)


def test_row_number_numbers_the_copies_of_each_row() -> None:
    # λt. Σ_x ‖F(x)‖·Σ_c [1 <= c]·[c <= m(x)]·[t ≡ (x.0, pos(x, c))]   (design/uexpr.md §5.3)
    x, rv = fresh(R, "x"), fresh(R, "r")
    f = abstract(
        x, sigma_over(rv, UMul((Rel(("r",), rv), same(x, row(*columns(rv, 3))))))
    )
    c, u, z = fresh(INT, "c"), fresh(R, "u"), fresh(R, "z")
    copies = Count(abstract(u, UMul((App(f, u), same(u, x)))))
    by_key = before([(Attr(z, 1), Attr(x, 1), False, True)])
    tie = And3((NullSafeEQ(Attr(z, 1), Attr(x, 1)), TieBreak(z, x)))
    position = Add(
        Count(abstract(z, UMul((App(f, z), Indicator(Or3((by_key, tie))))))), c
    )
    t = fresh(TupleSort((INT, INT)), "t")
    body = UMul(
        (
            Indicator(LTE3(Const(1, INT), c)),
            Indicator(LTE3(c, copies)),
            same(t, row(Attr(x, 0), position)),
        )
    )
    expected = abstract(
        t, sigma_over(x, UMul((Squash(App(f, x)), sigma_over(c, body))))
    )
    assert q("SELECT r.a, ROW_NUMBER() OVER (ORDER BY r.b) FROM r") == expected


def test_positional_forms_agree() -> None:
    def query(window: str) -> Term:
        return q(f"SELECT r.a, {window} FROM r")

    assert query("LAG(r.a) OVER (ORDER BY r.b)") == query(
        "LAG(r.a, 1) OVER (ORDER BY r.b)"
    )
    assert query("LEAD(r.a) OVER (ORDER BY r.b)") == query(
        "LEAD(r.a, 1) OVER (ORDER BY r.b)"
    )
    assert query("SUM(r.a) OVER (ORDER BY r.b ROWS UNBOUNDED PRECEDING)") == query(
        "SUM(r.a) OVER (ORDER BY r.b ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)"
    )


def test_only_positional_windows_range_over_copies() -> None:
    def copies(sql: str) -> bool:
        query = q(sql)
        assert isinstance(query, Lam) and isinstance(query.body, Sigma)
        inner = query.body.bag
        assert isinstance(inner, Lam)
        # ‖P(w)‖ · Σ_c …  (design/uexpr.md §5.3)
        return isinstance(inner.body, UMul) and isinstance(inner.body.args[1], Sigma)

    assert not copies("SELECT r.a, RANK() OVER (ORDER BY r.b) FROM r")
    assert copies("SELECT r.a, RANK() OVER (ORDER BY r.b), LAG(r.a) OVER () FROM r")
    assert copies("SELECT SUM(r.a) OVER (ROWS 1 PRECEDING) FROM r GROUP BY r.a")


@pytest.mark.parametrize(
    ("desc", "nulls_first", "expected"),
    [
        (
            False,
            False,
            "w IS NULL AND NOT y IS NULL OR NOT y IS NULL AND NOT w IS NULL AND y < w",
        ),
        (
            True,
            True,
            "y IS NULL AND NOT w IS NULL OR NOT y IS NULL AND NOT w IS NULL AND y > w",
        ),
    ],
)
def test_before_orders_two_rows_by_direction_and_nulls(
    desc: bool, nulls_first: bool, expected: str
) -> None:
    y, w = FVar("y", INT), FVar("w", INT)
    assert str(before([(y, w, desc, nulls_first)])) == expected


def test_a_function_without_a_translation_is_uninterpreted() -> None:
    schema = read_schema("CREATE TABLE t (a INT, s VARCHAR(10), n NUMERIC(10, 2))")
    query = translate("SELECT MD5(t.s), TRIM(LEADING 'x' FROM t.s) FROM t", schema)
    assert str(query).endswith("[x0 ≡ (MD5(x1.1), TRIM[position=LEADING](x1.1, 'x'))]")
    # An aggregate is a function of the bag of its argument values.
    stddev = str(translate("SELECT STDDEV_SAMP(t.n) FROM t GROUP BY t.a", schema))
    assert "STDDEV_SAMP(λx4. Σx5." in stddev and "[x4 ≡ x5.2])" in stddev
    # An ORDER BY inside the call adds its keys to the elements, with their order.
    ordered = str(
        translate("SELECT STRING_AGG(t.s, ',' ORDER BY t.a DESC) FROM t", schema)
    )
    assert "GROUP_CONCAT[order=DESC NULLS LAST](',', λx3." in ordered
    assert "[x3 ≡ (x4.1, x4.0)]" in ordered
    within = translate(
        "SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY t.n) FROM t", schema
    )
    assert isinstance(within, Lam) and within.param == TupleSort((FLOAT,))


def _output(query: Term) -> tuple[Term, ...]:
    """The output row `(…)` of a staged query `λt. Σ_w … · [t ≡ (…)]`."""
    assert isinstance(query, Lam) and isinstance(query.body, Sigma)
    bag = query.body.bag
    assert isinstance(bag, Lam) and isinstance(bag.body, UMul)
    binding = bag.body.args[-1]
    assert isinstance(binding, Indicator) and isinstance(binding.cond, NullSafeEQ)
    assert isinstance(binding.cond.right, Tuple)
    return binding.cond.right.items


def test_equal_calls_share_a_column() -> None:
    # g = (r.a, SUM(r.b)): the second SUM(r.b) reads the same column of g.
    first, second = _output(q("SELECT SUM(r.b), SUM(r.b) FROM r GROUP BY r.a"))
    assert first == second
    left, right = _output(
        q("SELECT RANK() OVER (ORDER BY r.b), RANK() OVER (ORDER BY r.b) FROM r")
    )
    assert left == right


@pytest.mark.parametrize(
    ("window", "sort"),
    [
        ("NTILE(4) OVER (ORDER BY r.b)", INT),
        ("FIRST_VALUE(r.a) OVER (ORDER BY r.b)", INT),
        ("LAST_VALUE(r.a) OVER (ORDER BY r.b)", INT),
        ("NTH_VALUE(r.a, 2) OVER (ORDER BY r.b ROWS 2 PRECEDING)", INT),
        ("PERCENT_RANK() OVER (ORDER BY r.b)", FLOAT),
        ("CUME_DIST() OVER (PARTITION BY r.c ORDER BY r.b)", FLOAT),
        ("STDDEV_SAMP(r.a) OVER (PARTITION BY r.c)", FLOAT),
    ],
)
def test_standard_window_functions_have_their_result_sorts(
    window: str, sort: ScalarSort
) -> None:
    query = q(f"SELECT r.a, {window} FROM r")
    assert isinstance(query, Lam) and query.param == TupleSort((INT, sort))


def test_a_declared_function_is_uninterpreted_unless_volatile() -> None:
    schema = read_schema(
        "CREATE TABLE t (a INT, n NUMERIC(10, 2));"
        "CREATE FUNCTION tax(p NUMERIC, r NUMERIC) RETURNS NUMERIC "
        "AS 'select p * r' LANGUAGE sql IMMUTABLE;"
        "CREATE FUNCTION tax(p INT) RETURNS INT AS 'select p' LANGUAGE sql STABLE;"
        "CREATE FUNCTION noisy(p INT) RETURNS INT AS 'select p' LANGUAGE sql",
        "postgres",
    )
    query = translate("SELECT TAX(t.n, 0.1), tax(t.a), public.tax(t.a) FROM t", schema)
    assert str(query).endswith(
        "[x0 ≡ (public.tax(x1.1, 0.1), public.tax(x1.0), public.tax(x1.0))]"
    )
    with pytest.raises(UnsupportedError) as raised:  # VOLATILE: no signature
        translate("SELECT noisy(t.a) FROM t", schema)
    assert raised.value.feature is Feature.UNKNOWN_FUNCTION


def test_exists_keeps_its_subquery() -> None:
    # The SELECT list is part of the subquery: dropping it is a rewrite (P5).
    where = "SELECT r.a FROM r WHERE EXISTS"
    query = q(f"{where} (SELECT COUNT(*) FROM s WHERE s.b > 100)")
    exists = _stage(query).body.bag.body.args[1].cond  # type: ignore[attr-defined]
    assert isinstance(exists, Exists) and isinstance(exists.bag, Lam)
    assert exists.bag.param == TupleSort((INT,))
    # An ORDER BY without LIMIT in a subquery is dropped, as SQL ignores it.
    assert q(f"{where} (SELECT s.b FROM s WHERE s.c = r.c ORDER BY s.b)") == q(
        f"{where} (SELECT s.b FROM s WHERE s.c = r.c)"
    )


SELECT_WHERE = "SELECT r.a FROM r WHERE r.b > 5"


@pytest.mark.parametrize("op", SET_OPERATIONS)
def test_set_operations_match_the_hand_built_examples(op: str) -> None:
    expected = Lam(INT1, combine(op, select_where().body, s_b().body))
    assert q(f"{SELECT_WHERE} {op} SELECT s.b FROM s") == expected


def test_order_by_forms_agree() -> None:
    expected = q("SELECT r.a, r.b FROM r ORDER BY r.a LIMIT 10")
    for order in ("1", "a", "r.a"):
        assert q(f"SELECT r.a, r.b FROM r ORDER BY {order} LIMIT 10") == expected
    assert q("SELECT r.a AS x, r.b FROM r ORDER BY x LIMIT 10") == expected
    assert q("SELECT r.a, r.b FROM r ORDER BY r.a FETCH FIRST 10 ROWS ONLY") == expected


def test_order_by_expressions_may_read_output_names() -> None:
    # qualify leaves output names unqualified, also inside an expression.
    expected = q("SELECT r.a, r.b FROM r ORDER BY r.a - r.b")
    assert q("SELECT r.a, r.b FROM r ORDER BY a - b") == expected
    renamed = q("SELECT r.a AS x, r.b FROM r ORDER BY x - b")
    assert renamed == q("SELECT r.a AS x, r.b FROM r ORDER BY r.a - r.b")


def test_null_ordering_follows_the_dialect() -> None:
    def keys(sql: str) -> tuple[object, ...]:
        ordered = query(sql)
        assert isinstance(ordered, OrderBy)
        return ordered.keys

    (descending,) = keys("SELECT r.a FROM r ORDER BY r.a DESC")
    assert isinstance(descending, Desc) and descending.nulls_first
    (ascending,) = keys("SELECT r.a FROM r ORDER BY r.a")
    assert isinstance(ascending, Asc) and not ascending.nulls_first
    (explicit,) = keys("SELECT r.a FROM r ORDER BY r.a DESC NULLS LAST")
    assert not explicit.nulls_first  # type: ignore[attr-defined]


def test_a_limit_without_a_count_or_all_has_a_null_count() -> None:
    offset = q("SELECT r.a FROM r ORDER BY r.a OFFSET 2")
    assert isinstance(offset, Limit)
    assert (offset.count, offset.offset) == (Null(INT), Const(2, INT))
    unlimited = query("SELECT r.a FROM r LIMIT ALL")
    assert isinstance(unlimited, Limit) and unlimited.count == Null(INT)
    plain = q("SELECT r.a FROM r LIMIT 3")
    assert isinstance(plain, Limit) and isinstance(plain.bag, Lam)


def test_a_subquery_keeps_its_order_by_only_under_a_limit() -> None:
    assert q("SELECT d.a FROM (SELECT r.a FROM r ORDER BY r.b) AS d") == q(
        "SELECT d.a FROM (SELECT r.a FROM r) AS d"
    )
    limited = q("SELECT d.a FROM (SELECT r.a FROM r ORDER BY r.b LIMIT 2) AS d")
    product = _stage(limited).body.bag.body  # type: ignore[attr-defined]
    assert isinstance(product.args[0], App) and isinstance(product.args[0].fn, Limit)


def test_set_operation_columns_get_a_common_sort() -> None:
    schema = read_schema("CREATE TABLE r (a INT); CREATE TABLE d (x NUMERIC(5, 1))")
    untyped = translate("SELECT NULL UNION SELECT r.a FROM r", schema)
    assert isinstance(untyped, Lam) and untyped.param == TupleSort((INT,))
    mixed = translate("SELECT r.a FROM r UNION ALL SELECT d.x FROM d", schema)
    assert isinstance(mixed, Lam) and mixed.param == TupleSort((DECIMAL,))
    assert any(isinstance(node, Cast) for node in _nodes(mixed))


def test_a_set_operation_column_keeps_a_length_both_sides_fit() -> None:
    schema = read_schema(
        "CREATE TABLE r (a VARCHAR(5), b CHAR(3)); CREATE TABLE s (a VARCHAR(10))"
    )

    def row(sql: str) -> Sort:
        term = translate(sql, schema)
        assert isinstance(term, Lam)
        return term.param

    assert row("SELECT r.a FROM r UNION SELECT r.a FROM r") == TupleSort(
        (StringSort(5),)
    )
    assert row("SELECT r.a FROM r UNION SELECT s.a FROM s") == TupleSort((STRING,))
    # NULL fits CHAR(3); a 4-character literal does not, so the column is unbounded.
    assert row("SELECT r.b FROM r UNION ALL SELECT NULL") == TupleSort((StringSort(3),))
    assert row("SELECT r.b FROM r UNION ALL SELECT 'xyzw'") == TupleSort((STRING,))


def test_nested_set_operations_and_subqueries_translate() -> None:
    q(f"({SELECT_WHERE} UNION SELECT s.b FROM s) EXCEPT SELECT s.c FROM s")
    q(
        "SELECT r.a FROM r WHERE r.a IN (SELECT s.b FROM s UNION SELECT r2.c FROM r AS r2)"
    )
    q("SELECT r.a FROM r UNION SELECT s.b FROM s ORDER BY 1 LIMIT 3")


@pytest.mark.parametrize(
    ("sql", "error"),
    [
        ("SELECT r.a, r.b FROM r UNION SELECT s.b FROM s", QueryError),
        ("SELECT r.a FROM r WHERE r.a = (SELECT s.b, s.c FROM s)", QueryError),
        ("SELECT r.a FROM r; SELECT s.b FROM s", QueryError),
        ("SELECT DISTINCT r.a FROM r ORDER BY r.b", UnsupportedError),
    ],
)
def test_ill_formed_queries_are_errors(sql: str, error: type[Exception]) -> None:
    """No query in any dialect is a `QueryError`; one SQLite orders by a row it
    picks is unsupported (design/uexpr.md §9)."""
    with pytest.raises(error):
        q(sql)


def test_unknown_tables_and_columns_are_errors() -> None:
    postgres = read_schema("CREATE TABLE t (a INT)", "postgres")
    with pytest.raises(QueryError):
        q("SELECT r.z FROM r")
    with pytest.raises(QueryError):
        q("SELECT x FROM missing")
    with pytest.raises(QueryError):
        translate("SELECT a FROM nowhere.t", postgres)
    with pytest.raises(QueryError, match="unknown table"):
        q("SELECT 1 FROM missing")
    with pytest.raises(QueryError, match="unknown table"):
        translate("SELECT 1 FROM nowhere.t", postgres)


ONE_ROW = [
    (
        "SELECT a.x, COUNT(*) FROM (SELECT COUNT(*) AS x FROM s) AS a, r",
        "SELECT (SELECT COUNT(*) FROM s), COUNT(*) FROM r",
    ),
    (
        "SELECT SUM(r.a) / a.x FROM r CROSS JOIN (SELECT MAX(s.b) AS x FROM s) AS a",
        "SELECT SUM(r.a) / (SELECT MAX(s.b) FROM s) FROM r",
    ),
]


@pytest.mark.parametrize(("sql", "same"), ONE_ROW, ids=[s for s, _ in ONE_ROW])
@pytest.mark.parametrize("seed", [0, 1, 2, 3])
def test_a_column_of_a_one_row_query_is_its_value_in_every_group(
    sql: str, same: str, seed: int
) -> None:
    """A query that aggregates without GROUP BY has at most one row, the empty key: a
    column of it read in an aggregate query is that row's value, NULL without rows
    (design/uexpr.md §9)."""
    database = random_database(SCHEMA, seed, 3)
    params = seeded_params(seed)
    assert evaluate(query(sql), database, params) == evaluate(
        query(same), database, params
    )


def test_without_a_dialect_integers_divide_as_integers() -> None:
    """A schema read without a dialect reads as PostgreSQL (design/dialects.md §2),
    whatever sqlglot's own dialect marks of `/`."""
    schema = read_schema("CREATE TABLE r (a INT PRIMARY KEY, b INT)")
    found = evaluate(
        translate("SELECT r.a / r.b FROM r", schema),
        {("r",): {(7, 2): 1}},
        seeded_params(0),
    )
    assert found == Counter({(3,): 1})


# A column neither grouped nor aggregated that the grouping keys determine in every
# row (design/uexpr.md §9), one way each.
DETERMINED = [
    ("primary key", "SELECT r.a, r.b, COUNT(*) FROM r GROUP BY r.a"),
    (
        "join equality",
        "SELECT s.b, r.c, COUNT(*) FROM r JOIN s ON r.a = s.b GROUP BY s.b",
    ),
    ("constant", "SELECT r.b, r.c, COUNT(*) FROM r WHERE r.c = 1 GROUP BY r.b, r.c"),
    ("left join key", "SELECT t.k, r.b FROM t LEFT JOIN r ON t.r_a = r.a GROUP BY t.k"),
    ("using", "SELECT t.v, COUNT(*) FROM t JOIN w USING (k) GROUP BY k"),
    (
        "chain",
        (
            "SELECT t.k, r.b FROM t JOIN r ON t.r_a = r.a JOIN w ON w.r_a = r.a"
            " GROUP BY t.k"
        ),
    ),
    (
        "derived grouped",
        (
            "SELECT d.b, d.n, COUNT(*) FROM (SELECT b, COUNT(*) AS n FROM s GROUP BY b)"
            " AS d GROUP BY d.b"
        ),
    ),
    (
        "derived key",
        "SELECT x.a, x.c, COUNT(*) FROM (SELECT r.a, r.c FROM r) AS x GROUP BY x.a",
    ),
]


@pytest.mark.parametrize(
    "sql", [sql for _, sql in DETERMINED], ids=[name for name, _ in DETERMINED]
)
def test_a_column_the_grouping_keys_determine_translates(sql: str) -> None:
    assert query(sql) is not None


UNSUPPORTED = [
    ("SELECT RANDOM() FROM r", Feature.VOLATILE_FUNCTION),
    ("SELECT my_func(r.a) FROM r", Feature.UNKNOWN_FUNCTION),
    ("SELECT r.a FROM r, LATERAL (SELECT s.b FROM s) AS l", Feature.LATERAL),
    ("WITH RECURSIVE c AS (SELECT 1 AS n) SELECT c.n FROM c", Feature.RECURSIVE_CTE),
    ("SELECT LAG(r.a, 1, 0) OVER () FROM r", Feature.WINDOW),
    # Only an aggregate over a window reads FILTER.
    ("SELECT ROW_NUMBER() FILTER (WHERE r.a > 1) OVER () FROM r", Feature.WINDOW),
    ("SELECT COUNT(DISTINCT r.a, r.b) FROM r", Feature.AGGREGATE),
    # No key determines `r.b` (SQLite reads it from an arbitrary row).
    ("SELECT COUNT(*), r.b FROM r", Feature.AGGREGATE),
    # A bare column of a non-empty grouping set: r.c varies within a group of r.b.
    ("SELECT r.b, r.c, COUNT(*) FROM r GROUP BY r.b", Feature.AGGREGATE),
    # Grouped by the padded side of a LEFT JOIN, r's unmatched rows form one group.
    ("SELECT s.b, r.c FROM r LEFT JOIN s ON s.b = r.a GROUP BY s.b", Feature.AGGREGATE),
    # A one-row query's column, NULL in the rows a LEFT JOIN pads, is no one value.
    (
        (
            "SELECT COUNT(*), a.x FROM r LEFT JOIN (SELECT COUNT(*) AS x FROM s) AS a"
            " ON r.a = a.x"
        ),
        Feature.AGGREGATE,
    ),
    (
        "SELECT r.a, SUM(r.a) FROM r GROUP BY GROUPING SETS ((r.b), ())",
        Feature.AGGREGATE,
    ),
    ("INSERT INTO r VALUES (1, 2, 3)", Feature.STATEMENT),
    # A clause the translator does not read is unsupported, not dropped.
    ("SELECT r.a FROM r UNION BY NAME SELECT s.b AS a FROM s", Feature.CLAUSE),
    ("SELECT r.a FROM r TABLESAMPLE SYSTEM (10)", Feature.CLAUSE),
    ("SELECT r.a, SUM(r.b) FROM r GROUP BY ALL", Feature.CLAUSE),
    ("(SELECT r.a FROM r) LIMIT 1", Feature.CLAUSE),
    ("SELECT DISTINCT ON (r.a) r.b FROM r", Feature.CLAUSE),
    ("SELECT v.x FROM (VALUES (1)) AS v(x)", Feature.TABLE_FUNCTION),
    (
        "SELECT SUM(r.a) OVER (ORDER BY r.b GROUPS UNBOUNDED PRECEDING) FROM r",
        Feature.WINDOW,
    ),
    (
        "SELECT SUM(r.a) OVER (ORDER BY r.b RANGE BETWEEN 1 PRECEDING AND CURRENT ROW) FROM r",
        Feature.WINDOW,
    ),
    ("SELECT SUM(r.a) OVER w FROM r WINDOW w AS (PARTITION BY r.b)", Feature.CLAUSE),
    ("SELECT RANK() OVER ()", Feature.AGGREGATE),
    ("SELECT r.a FROM r WHERE RANK() OVER () > 1", Feature.WINDOW),
    ("SELECT r.a FROM r WHERE SUM(r.b) > 1", Feature.AGGREGATE),
    ("SELECT COUNT(*)", Feature.AGGREGATE),
    ("SELECT r.a, (SELECT SUM(r.b) FROM s) FROM r GROUP BY r.a", Feature.AGGREGATE),
    ("SELECT r.a FROM r ORDER BY r.a FETCH FIRST 10 PERCENT ROWS ONLY", Feature.CLAUSE),
    ("SELECT r.a FROM r ORDER BY r.a FETCH FIRST 1 ROWS WITH TIES", Feature.CLAUSE),
    # sqlglot parses ALL and SOME over an array as function calls.
    ("SELECT r.a FROM r WHERE r.a <> ALL (ARRAY[1, 2])", Feature.UNKNOWN_FUNCTION),
    ("SELECT r.a FROM r WHERE r.a = SOME (ARRAY[1, 2])", Feature.UNKNOWN_FUNCTION),
]


@pytest.mark.parametrize(
    ("sql", "feature"), UNSUPPORTED, ids=[s for s, _ in UNSUPPORTED]
)
def test_unsupported_sql_raises_the_feature_it_uses(sql: str, feature: Feature) -> None:
    with pytest.raises(UnsupportedError) as raised:
        q(sql)
    assert raised.value.feature is feature


def test_a_row_in_a_subquery_of_other_sorts_is_cast_column_by_column():
    """`(r.a, r.b) IN (SELECT t.d, t.k …)` compares `r.a`, an Int, with the Decimal
    `t.d`: each column takes its partner's family (design/uexpr.md §5.6)."""
    term = query("SELECT r.a FROM r WHERE (r.a, r.b) IN (SELECT t.d, t.k FROM t)")
    assert "CAST(x3.0 AS Decimal)" in pretty(term)


@pytest.mark.parametrize(
    ("dialect", "sql"),
    [
        ("mysql", "SELECT DATEDIFF(a, b) FROM e"),
        ("snowflake", "SELECT DATEDIFF(month, b, a) FROM e"),
        ("tsql", "SELECT DATEDIFF(month, b, a) FROM e"),
    ],
)
def test_a_datediff_that_counts_boundaries_truncates_its_operands(dialect, sql):
    """Dialects that count the unit boundaries crossed translate as `DateDiff` of
    `DateTrunc`ed values (design/uexpr.md §5.7)."""
    schema = read_schema("CREATE TABLE e (a DATE, b DATE);", dialect)
    assert "DATE_TRUNC(" in pretty(translate(sql, schema))
