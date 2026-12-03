"""The decisions of a query's SPNF and their branches (design/generate.md §3), and the
branches one run of the query covers (§4): each outcome where its decision is
reached, every context closed and covered by the run wherever it holds, and the
order in which `generate` takes the branches."""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from rst import FACTS, SCHEMA, R, S, query
from seeded import random_database, seeded_params

from parseval.generate.coverage import covered
from parseval.generate.decisions.outcomes import Branch, Kind, Outcome
from parseval.generate.decisions.walk import Decisions, prioritized
from parseval.ir.binding import dangling
from parseval.ir.eval import Database, Row, evaluate_value
from parseval.normalize.strategy import spnf

PARAMS = seeded_params(0)


def _decisions(sql: str) -> Decisions:
    return Decisions(spnf(query(sql), FACTS), FACTS)


def _branches(sql: str) -> tuple[Branch, ...]:
    return _decisions(sql).branches


def _database(rows: Mapping[tuple[str, ...], Mapping[Row, int]]) -> Database:
    """A database of the shared schema: `rows` and every other table empty."""
    return {t.name: dict(rows.get(t.name, {})) for t in SCHEMA.tables}


def _taken(sql: str, rows: Mapping[tuple[str, ...], Mapping[Row, int]]) -> set[Branch]:
    """The branches of `sql` one run on the database of `rows` covers."""
    return set(covered(_decisions(sql), _database(rows), PARAMS))


# ---- each decision's branches ------------------------------------------------------

# A query, an outcome, a database on which some branch with that outcome is covered,
# and one on which none is.
COVERED = [
    (
        "SELECT a FROM r WHERE b > 1",
        Outcome.POSITIVE,
        {R: {(1, 2, 0): 1}},
        {R: {(1, 0, 0): 1}},
    ),
    (
        "SELECT a FROM r WHERE b > 1",
        Outcome.FALSE,
        {R: {(1, 0, 0): 1}},
        {R: {(1, 2, 0): 1}},
    ),
    (
        "SELECT a FROM r WHERE b > 1",
        Outcome.UNKNOWN,
        {R: {(1, None, 0): 1}},
        {R: {(1, 2, 0): 1}},
    ),
    (
        "SELECT DISTINCT b FROM s",
        Outcome.DUPLICATE,
        {S: {(1, 0): 1, (1, 1): 1}},
        {S: {(1, 0): 1, (2, 0): 1}},
    ),
    (
        "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
        Outcome.NONEMPTY,
        {R: {(1, 1, 0): 1}, S: {(1, 0): 1}},
        {R: {(1, 1, 0): 1}, S: {(2, 0): 1}},
    ),
    (
        "SELECT a FROM r EXCEPT ALL SELECT b FROM s",
        Outcome.GREATER,
        {R: {(1, 0, 0): 1}},
        {S: {(1, 0): 1}},
    ),
    (
        "SELECT a FROM r EXCEPT ALL SELECT b FROM s",
        Outcome.EQUAL,
        {R: {(1, 0, 0): 1}, S: {(1, 0): 1}},
        {R: {(1, 0, 0): 1}, S: {(1, 0): 2}},
    ),
    (
        "SELECT a FROM r EXCEPT ALL SELECT b FROM s",
        Outcome.LESS,
        {S: {(1, 0): 1}},
        {R: {(1, 0, 0): 1}},
    ),
    (
        "SELECT CASE WHEN b > 1 THEN a ELSE c END FROM r",
        Outcome.ARM,
        {R: {(1, 2, 0): 1}},
        {},
    ),
    # A condition in the SELECT list (§3.3): its boundaries, and its UNKNOWN.
    (
        "SELECT b > 5 FROM r",
        Outcome.THRESHOLD,
        {R: {(1, 5, 0): 1}},
        {R: {(1, 7, 0): 1}},
    ),
    (
        "SELECT c = 1 FROM s",
        Outcome.UNKNOWN,
        {S: {(1, None): 1}},
        {S: {(1, 1): 1}},
    ),
    (
        "SELECT COUNT(*) FROM r WHERE b IN (SELECT b FROM s)",
        Outcome.EMPTY,
        {},
        {R: {(1, 1, 0): 1}, S: {(1, 0): 1}},
    ),
    (
        "SELECT COUNT(*) FROM r WHERE b IN (SELECT b FROM s)",
        Outcome.ONE,
        {R: {(1, 1, 0): 1}, S: {(1, 0): 1}},
        {},
    ),
    (
        "SELECT COUNT(*) FROM r WHERE b IN (SELECT b FROM s)",
        Outcome.TWO,
        {R: {(1, 1, 0): 1, (2, 1, 0): 1}, S: {(1, 0): 1}},
        {R: {(1, 1, 0): 1}, S: {(1, 0): 1}},
    ),
    (
        "SELECT a, (SELECT c FROM s WHERE s.b = r.b) FROM r",
        Outcome.EMPTY,
        {R: {(1, 1, 0): 1}},
        {R: {(1, 1, 0): 1}, S: {(1, 5): 1}},
    ),
    (
        "SELECT a FROM r WHERE (SELECT COUNT(*) FROM s WHERE s.b = r.b) > 2",
        Outcome.THRESHOLD,
        {R: {(1, 1, 0): 1}, S: {(1, 0): 2}},
        {R: {(1, 1, 0): 1}, S: {(1, 0): 5}},
    ),
    (
        "SELECT a FROM r ORDER BY b",
        Outcome.TIE,
        {R: {(1, 1, 0): 1, (2, 1, 0): 1}},
        {R: {(1, 1, 0): 1, (2, 2, 0): 1}},
    ),
    (
        "SELECT b FROM r ORDER BY a LIMIT 1",
        Outcome.BEYOND,
        {R: {(1, 5, 0): 1, (2, 6, 0): 1}},
        {R: {(1, 5, 0): 1, (2, 5, 0): 1}},
    ),
    (
        "SELECT a FROM r ORDER BY b LIMIT 2",
        Outcome.BEYOND,
        {R: {(1, 1, 0): 1, (2, 2, 0): 1, (3, 3, 0): 1}},
        {R: {(1, 1, 0): 1, (2, 2, 0): 1}},
    ),
]


@pytest.mark.parametrize(
    ("sql", "outcome", "covering", "missing"),
    COVERED,
    ids=[f"{case[1].value}:{case[0]}" for case in COVERED],
)
def test_one_run_covers_an_outcome_exactly_where_the_database_takes_it(
    sql: str,
    outcome: Outcome,
    covering: Mapping[tuple[str, ...], Mapping[Row, int]],
    missing: Mapping[tuple[str, ...], Mapping[Row, int]],
) -> None:
    assert any(b.outcome is outcome for b in _taken(sql, covering))
    assert not any(b.outcome is outcome for b in _taken(sql, missing))


def test_a_condition_has_a_false_and_an_unknown_branch_for_each_atom() -> None:
    """`b > 1 AND c > 1`: each atom FALSE, and each UNKNOWN, with the other TRUE."""
    sql = "SELECT a FROM r WHERE b > 1 AND c > 1"
    found = _branches(sql)
    assert sum(b.outcome is Outcome.FALSE for b in found) == 2
    assert sum(b.outcome is Outcome.UNKNOWN for b in found) == 2
    falsified = [
        b.outcome
        for b in _taken(sql, {R: {(1, 0, 2): 1}})
        if b.outcome in (Outcome.FALSE, Outcome.UNKNOWN)
    ]
    assert falsified == [Outcome.FALSE]


def test_a_comparison_with_a_constant_has_its_boundaries() -> None:
    """`b > 5`: `b` equal to 4, 5 and 6, in place of the comparison (§3.3)."""
    sql = "SELECT a FROM r WHERE b > 5"
    found = [b for b in _branches(sql) if b.outcome is Outcome.THRESHOLD]
    assert len(found) == 3
    for value in (4, 5, 6):
        taken = _taken(sql, {R: {(1, value, 0): 1}})
        assert sum(b in taken for b in found) == 1


def test_a_comparison_that_is_never_unknown_has_no_unknown_branch() -> None:
    found = _branches("SELECT a FROM r WHERE b IS NULL")
    assert {b.outcome for b in found} == {Outcome.POSITIVE, Outcome.FALSE}


def test_a_condition_in_the_select_list_is_true_false_and_unknown() -> None:
    """A value that is a condition has every outcome of its atoms: no outcome of it
    is the summand's positive branch (§3.3)."""
    found = _branches("SELECT b > 5 FROM r")
    outcomes = {b.outcome for b in found}
    assert {Outcome.TRUE, Outcome.FALSE, Outcome.UNKNOWN} <= outcomes


def test_the_condition_of_a_case_arm_is_no_value() -> None:
    """A `CASE` decides by its arms; its conditions have no outcomes of their own."""
    found = _branches("SELECT CASE WHEN b > 1 THEN a ELSE c END FROM r")
    assert {b.outcome for b in found} == {Outcome.POSITIVE, Outcome.ARM}


def test_an_order_under_a_limit_ties_only_at_its_boundary() -> None:
    """Under a LIMIT, the order's branches are more rows than it shows and a tie at
    its boundary, the limit's; a tie elsewhere changes nothing it shows (§3.7)."""
    found = {
        (b.decision.kind, b.outcome)
        for b in _branches("SELECT a FROM r ORDER BY b LIMIT 2")
    }
    assert (Kind.LIMIT, Outcome.BEYOND) in found and (Kind.LIMIT, Outcome.TIE) in found
    assert (Kind.ORDER, Outcome.TIE) not in found


def test_a_threshold_replaces_the_comparison_it_comes_from() -> None:
    """`COUNT(…) > 2` has thresholds 1, 2 and 3, each reachable: the comparison is not
    kept beside them."""
    sql = "SELECT a FROM r WHERE (SELECT COUNT(*) FROM s WHERE s.b = r.b) > 2"
    found = [b for b in _branches(sql) if b.outcome is Outcome.THRESHOLD]
    assert len(found) == 3
    for n in (1, 2, 3):
        taken = _taken(sql, {R: {(1, 1, 0): 1}, S: {(1, 0): n}})
        assert sum(b in taken for b in found) == 1


# ---- reached (§3.5, §4.2) ----------------------------------------------------------


def test_a_row_that_joins_nothing_does_not_reach_the_filter() -> None:
    """A row of `r` with `b = 1` that joins no row of `s` never meets `r.b > 0`: the
    filter is not covered TRUE there, and is once the row joins."""
    sql = "SELECT r.a FROM r JOIN s ON s.b = r.a WHERE r.b > 0 OR r.c > 0"
    atom = [
        b
        for b in _branches(sql)
        if b.outcome is Outcome.TRUE and b.decision.kind is Kind.CONDITION
    ]
    assert atom
    alone = _taken(sql, {R: {(1, 1, 0): 1}, S: {(5, 5): 1}})
    joined = _taken(sql, {R: {(1, 1, 0): 1}, S: {(1, 1): 1}})
    assert not any(b in alone for b in atom)
    assert any(b in joined for b in atom)


def test_an_atom_of_an_or_is_false_only_where_it_decides() -> None:
    """In `b > 1 OR c > 1`, `b > 1` decides only where `c > 1` is not TRUE: a row with
    `b = 0, c = 5` takes no FALSE of `b > 1`, a row with `b = 0, c = 0` does."""
    sql = "SELECT a FROM r WHERE b > 1 OR c > 1"
    false = {b for b in _branches(sql) if b.outcome is Outcome.FALSE}
    assert len(false) == 2
    assert not false & _taken(sql, {R: {(1, 0, 5): 1}})
    assert false <= _taken(sql, {R: {(1, 0, 0): 1}})


def test_a_filter_under_a_grouping_is_reached_where_it_fails() -> None:
    """`GROUP BY` reads its rows through a squash that binds the group: a row the
    `WHERE` removes still reaches the filter, and covers it FALSE (§4.2)."""
    sql = "SELECT b, COUNT(*) FROM r WHERE c > 1 GROUP BY b"
    false = {b for b in _branches(sql) if b.outcome is Outcome.FALSE}
    assert false and false <= _taken(sql, {R: {(1, 1, 0): 1}})


# ---- every context is closed, and covered where it holds -------------------------

WINDOWS = [
    "SELECT a, ROW_NUMBER() OVER (ORDER BY b) FROM r",
    "SELECT a, LAG(b) OVER (ORDER BY a) FROM r",
]
# A self-join under DISTINCT, grouped: normalization moves one side's table atom into
# the inner summand, below the level that binds it (§3.4, own factors).
SELF_JOINS = [
    (
        "SELECT d.b, COUNT(*) FROM (SELECT DISTINCT x.b, x.c FROM s AS x JOIN s AS y"
        " ON x.b = y.c AND x.b <> x.c) AS d GROUP BY d.b"
    ),
]

# Sub-bags that read the row around them through equalities alone, read once for
# all their keys (design/generate.md §4.3): through a table's column, a value of an
# aggregate, an anti-join, `IS NOT DISTINCT FROM`, and a union's element, whose
# equality the join lets fail.
CORRELATED = (
    "SELECT a FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.b = r.b AND s.c > 2)",
    "SELECT a, (SELECT SUM(c) FROM s WHERE s.b = r.b) FROM r",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    "SELECT a FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.b IS NOT DISTINCT FROM r.c)",
    (
        "SELECT b, (SELECT COUNT(*) FROM (SELECT b, c FROM s UNION SELECT a, b FROM r)"
        " u WHERE u.b = r.b AND u.c > 1) FROM r"
    ),
)

QUERIES = sorted(
    {case[0] for case in COVERED}
    | set(WINDOWS)
    | set(SELF_JOINS)
    | set(CORRELATED)
    | {
        "SELECT a FROM r WHERE b > 1 OR c > 1",
        "SELECT b, COUNT(*) FROM r WHERE c > 1 GROUP BY b",
    }
)


@pytest.mark.parametrize("sql", WINDOWS)
def test_a_window_function_is_no_decision(sql: str) -> None:
    """The copy range of a row's positions and the bag that orders rows by `≺τ` are
    devices of the translation (design/generate.md §3.1): a query that only computes a
    window function has its summand's branch alone, and the run measures it on a
    database where the window has rows."""
    found = _branches(sql)
    assert {b.outcome for b in found} == {Outcome.POSITIVE}
    assert set(found) <= _taken(sql, {R: {(1, 2, 3): 1, (2, 2, 4): 1}})


def test_a_predicate_on_a_window_position_is_a_decision() -> None:
    """`rn <= 2` is FALSE on some row and meets its boundaries; a row number is never
    NULL, so it has no UNKNOWN branch (§3.3)."""
    found = _branches(
        "SELECT * FROM (SELECT a, ROW_NUMBER() OVER (ORDER BY b) AS rn FROM r) x"
        " WHERE rn <= 2"
    )
    assert {b.outcome for b in found} == {
        Outcome.POSITIVE,
        Outcome.FALSE,
        Outcome.THRESHOLD,
    }


@pytest.mark.parametrize("sql", QUERIES)
def test_every_context_is_closed_and_the_run_covers_it_where_it_holds(
    sql: str,
) -> None:
    """A branch's context reads no outside variable and evaluates; wherever it is
    `1`, the run, which reads every position of the decision term, covers the branch
    (§4, §6.1)."""
    decisions = _decisions(sql)
    every = [*decisions.branches, decisions.productive]
    targets = {b: decisions.target(b) for b in every if b is not None}
    assert targets and not any(dangling(t.condition) for t in targets.values())
    for seed in range(4):
        database, params = random_database(SCHEMA, seed), seeded_params(seed)
        taken = covered(decisions, database, params)
        for b, t in targets.items():
            if evaluate_value(t.condition, database, params) == 1:
                assert b in taken, (b.decision.kind, b.outcome, seed)


# ---- order ---------------------------------------------------------------------------


def test_positive_branches_come_first() -> None:
    """A query's branches in the order of design/generate.md §3.9."""
    decisions = _decisions(
        "SELECT a FROM r WHERE b > 1 UNION ALL SELECT a FROM r WHERE c > 1"
    )
    ordered = prioritized(decisions)
    keys = [
        (b.outcome is not Outcome.POSITIVE, decisions.rows(b), decisions.depth(b))
        for b in ordered
    ]
    assert keys == sorted(keys)


@pytest.mark.parametrize(
    ("sql", "tie"),
    [
        ("SELECT a FROM r ORDER BY b LIMIT 2", True),
        ("SELECT a FROM r ORDER BY a + 1 LIMIT 1", True),
        ("SELECT a FROM r ORDER BY a DESC LIMIT 1", False),
        ("SELECT a, b FROM r ORDER BY b, a LIMIT 1", False),
        ("SELECT b FROM r GROUP BY b ORDER BY b LIMIT 3", False),
    ],
    ids=["other key", "key of a column", "column key", "column keys", "groups"],
)
def test_a_boundary_tie_is_an_outcome_only_where_a_shown_column_is_no_key(
    sql: str, tie: bool
) -> None:
    """Two rows tied on every key show as one row where every visible column is a
    key, so the limit has no tie at its boundary there (design/generate.md §3.7)."""
    found = {(b.decision.kind, b.outcome) for b in _branches(sql)}
    assert ((Kind.LIMIT, Outcome.TIE) in found) is tie
    assert (Kind.LIMIT, Outcome.BEYOND) in found


def test_a_target_that_asks_many_rows_comes_after_those_that_ask_few() -> None:
    """`LIMIT 3`'s outcomes ask four rows of its bag, beyond the window and tied at
    its boundary: of the outcomes that are not positive, they come last
    (design/generate.md §3.7, §3.9)."""
    decisions = _decisions("SELECT b, COUNT(*) FROM r GROUP BY b ORDER BY b LIMIT 3")
    ordered = [b for b in prioritized(decisions) if b.outcome is not Outcome.POSITIVE]
    window = [b for b in ordered if b.decision.kind is Kind.LIMIT]
    assert {b.outcome for b in window} == {Outcome.BEYOND, Outcome.TIE}
    assert all(decisions.rows(b) == 4 for b in window)
    assert ordered[-len(window) :] == window


@pytest.mark.parametrize(
    ("sql", "null"),
    [
        ("SELECT COUNT(a) FROM r", False),
        ("SELECT BIT_AND(a) FROM r", False),
        ("SELECT BIT_AND(c) FROM s", True),
    ],
    ids=[
        "COUNT of a key",
        "an uninterpreted aggregate of a key",
        "of a nullable column",
    ],
)
def test_an_aggregate_has_a_null_branch_only_where_its_value_can_be_null(
    sql: str, null: bool
) -> None:
    """`r.a` is a key, never NULL, so normalization drops `COUNT`'s filter of NULLs
    and no database gives either aggregate a NULL value; `s.c` can be NULL, and an
    uninterpreted aggregate's bag keeps it (design/generate.md §3.2)."""
    found = _branches(sql)
    assert any(b.outcome is Outcome.NULL for b in found) is null
