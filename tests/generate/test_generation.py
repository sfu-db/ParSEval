"""A query's generation (design/generate.md §5, §6): its suite meets the schema,
covers what it reports covered, keeps fixed rows apart from new ones by their keys,
chases foreign keys, finds a branch infeasible only by the abstraction and a search
that ends without rows missed, starts every database productive, and opens a
database only for a target that waits; it gives each database as a proposal is kept,
and a caller that takes no more stops it."""

from __future__ import annotations

import pytest
from rst import FACTS, SCHEMA, query

from parseval.generate import Suite, generate, generation, parameters
from parseval.generate.coverage import covered
from parseval.generate.decisions.context import Target
from parseval.generate.decisions.outcomes import Branch, Kind, Outcome, Status
from parseval.generate.decisions.walk import Decisions
from parseval.generate.instance.instance import Instance
from parseval.generate.instance.integrity import valid
from parseval.generate.propose.rows import core_inputs, core_rows
from parseval.generate.solving.rows import OpenRows
from parseval.ir.eval import Database, evaluate
from parseval.ir.sorts import INT
from parseval.ir.terms import Attr, NullSafeEQ, Or3
from parseval.normalize.strategy import spnf
from parseval.solver import Z3Adapter
from parseval.solver.encode import variables
from parseval.sql import read_schema, translate

PARAMS = parameters(SCHEMA)


R, S, T, U, V, W = (("public", name) for name in "rstuvw")


def _decisions(sql: str) -> Decisions:
    return Decisions(spnf(query(sql), FACTS), FACTS)


def _searched(sql: str) -> tuple[Decisions, Suite]:
    return _decisions(sql), generate(query(sql), SCHEMA, Z3Adapter)


def _suite(sql: str) -> Suite:
    return _searched(sql)[1]


def _covered_somewhere(decisions: Decisions, branch: Branch, suite: Suite) -> bool:
    return any(branch in covered(decisions, d, PARAMS) for d in suite.databases)


def _productive(sql: str) -> Target:
    decisions = _decisions(sql)
    assert decisions.productive is not None
    return decisions.target(decisions.productive)


def _first_database(sql: str) -> tuple[Database, dict[Branch, Status]]:
    """The first grown database of the query's suite, and each branch's status."""
    suite = _suite(sql)
    return suite.databases[1], dict(suite.coverage)


QUERIES = [
    "SELECT a FROM r WHERE b > 1",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    "SELECT CASE WHEN b > 1 THEN a ELSE c END FROM r",
    "SELECT COUNT(*) FROM r WHERE b IN (SELECT b FROM s)",
    "SELECT t.k, r.b FROM t JOIN r ON t.r_a = r.a WHERE t.v = 'ab' AND r.b > 3",
    "SELECT v.k FROM v WHERE v.uy > 2",
]


def test_a_count_over_a_positional_window_is_searched() -> None:
    """The copy range `[lo ≤ c]·[c ≤ hi]` of a positional window under an aggregate
    binds its counter (design/generate.md §3.1): the search ends, its databases meet
    the schema."""
    suite = _suite(
        "SELECT x.b, COUNT(*) FROM (SELECT b, c, LEAD(c) OVER (PARTITION BY b ORDER BY a)"
        " AS nc FROM r) x WHERE x.nc = x.c GROUP BY x.b"
    )
    assert all(valid(d, SCHEMA, PARAMS) for d in suite.databases)


@pytest.mark.parametrize("sql", QUERIES)
def test_the_suite_meets_the_schema_and_covers_what_it_reports(sql: str) -> None:
    decisions, suite = _searched(sql)
    assert all(valid(d, SCHEMA, PARAMS) for d in suite.databases)
    for branch, done in suite.coverage:
        if done is Status.COVERED:
            assert _covered_somewhere(decisions, branch, suite)
    assert any(
        b.outcome is Outcome.POSITIVE and done is Status.COVERED
        for b, done in suite.coverage
    )


def test_a_database_is_opened_only_for_a_branch_every_grown_one_blocks() -> None:
    """A count over a whole table: one row and two rows are no one database, so the
    suite holds the empty database and two grown ones; a filter's branches hold
    together in one (§5.1)."""
    suite = _suite("SELECT COUNT(*) FROM s")
    assert len(suite.databases) == 3
    assert {s for _, s in suite.coverage} == {Status.COVERED}
    assert len(_suite("SELECT a FROM r WHERE b > 1").databases) == 2


def test_every_branch_of_a_filter_is_covered_by_rows_with_their_own_keys() -> None:
    """`b > 1` true, false, unknown and at its boundaries: rows of `r`, each added by
    a branch with a key apart from the rows fixed before it."""
    database, status = _first_database("SELECT a FROM r WHERE b > 1")
    assert set(status.values()) == {Status.COVERED}
    rows = database[R]
    assert len(rows) >= 3
    assert len({row[0] for row in rows}) == len(rows)


@pytest.mark.parametrize("sql", QUERIES)
def test_every_grown_database_is_productive(sql: str) -> None:
    """Each grown database covers the productive branch: the query returns a row on
    it and its uncorrelated aggregates read rows (§4.2)."""
    decisions, suite = _searched(sql)
    first = decisions.productive
    assert all(first in covered(decisions, d, PARAMS) for d in suite.databases[1:])


def test_a_branch_no_productive_database_holds_gets_a_database_of_its_own() -> None:
    """`MAX(c)` over an empty `s` beside a row of `r` holds on no database where the
    uncorrelated `MAX` reads rows: joined with the productive branch it is
    infeasible, and a database opened for it alone covers it (§5.1)."""
    sql = "SELECT a, (SELECT MAX(c) FROM s) FROM r"
    decisions, suite = _searched(sql)
    (empty,) = [
        b
        for b in decisions.branches
        if (b.decision.kind, b.outcome) == (Kind.AGGREGATE, Outcome.EMPTY)
    ]
    assert dict(suite.coverage)[empty] is Status.COVERED
    alone = [d for d in suite.databases[1:] if empty in covered(decisions, d, PARAMS)]
    assert alone and all(
        decisions.productive not in covered(decisions, d, PARAMS) for d in alone
    )


def test_a_branch_blocked_beside_the_productive_rows_gets_a_productive_database() -> (
    None
):
    """Two rows of `t` with one `v` under `r.a = 1`: beside the productive row of `r`,
    keyed `1`, the branch's own row of `r` cannot take the key; joined with the
    productive branch, one productive database holds both (§4.2; BIRD's
    toxicology-230)."""
    sql = "SELECT DISTINCT t.v FROM t JOIN r ON t.r_a = r.a WHERE r.a = 1"
    suite = _suite(sql)
    (duplicate,) = [
        b
        for b, _ in suite.coverage
        if (b.decision.kind, b.outcome) == (Kind.SQUASH, Outcome.DUPLICATE)
    ]
    decisions = Decisions(spnf(query(sql), FACTS), FACTS)
    assert any(
        duplicate in covered(decisions, d, PARAMS)
        and evaluate(decisions.query, d, PARAMS)
        for d in suite.databases
    )


def test_a_query_never_productive_still_grows_its_databases() -> None:
    """A row of `r` only while `s` is empty: the productive branch, which asks `s` for
    a row, is infeasible, and the positive branch is still covered (§4.2)."""
    suite = _suite("SELECT a FROM r WHERE (SELECT COUNT(*) FROM s) = 0")
    statuses = {b.outcome: status for b, status in suite.coverage}
    assert statuses[Outcome.PRODUCTIVE] is Status.INFEASIBLE
    assert statuses[Outcome.POSITIVE] is Status.COVERED


def test_the_suite_starts_from_the_empty_database_and_the_productive_rows() -> None:
    """The suite is the empty database, then the first database, which holds the
    productive branch's rows; each branch is listed once, the productive branch
    covered (§5.1)."""
    sql = "SELECT a FROM r WHERE b > 1"
    suite = generate(query(sql), SCHEMA, Z3Adapter)
    decisions = _decisions(sql)
    assert decisions.productive is not None
    base = core_rows(
        decisions.target(decisions.productive),
        suite.databases[0],
        SCHEMA,
        PARAMS,
        Z3Adapter,
    )
    assert all(set(base[t]) <= set(suite.databases[1][t]) for t in base)
    listed = [b for b, _ in suite.coverage]
    assert len(listed) == len(set(listed))
    assert dict(suite.coverage)[decisions.productive] is Status.COVERED


def test_a_caller_that_takes_no_more_stops_the_generation() -> None:
    """The generation is taken a step at a time, each step the database a kept
    proposal made or None; a caller that stops at the first database has a suite of
    that database and the branches settled by then (§2, §5.4)."""
    sql = "SELECT b, COUNT(*) FROM s GROUP BY b"
    found = generation(query(sql), SCHEMA, Z3Adapter)
    first = next(step for step in found if step is not None)
    suite = found.suite()
    assert suite.databases[1:] == (first,)
    assert len(suite.coverage) < len(_decisions(sql).branches)


def test_the_generation_gives_every_database_of_its_suite() -> None:
    """Each database of the suite is given as it is when its last proposal is kept,
    after the databases opened before it (§5.1)."""
    found = generation(query("SELECT COUNT(*) FROM s"), SCHEMA, Z3Adapter)
    given = [step for step in found if step is not None]
    _, *databases = found.suite().databases
    assert [d for d in given if d in databases] == databases


def test_a_branch_the_schema_rules_out_is_infeasible() -> None:
    """No row makes `b > 1 AND b < 0` TRUE: the abstraction refutes it (§5.1, §6.6)."""
    suite = _suite("SELECT a FROM r WHERE b > 1 AND b < 0")
    (positive,) = [b for b, _ in suite.coverage if b.outcome is Outcome.POSITIVE]
    assert dict(suite.coverage)[positive] is Status.INFEASIBLE


def test_a_branch_an_uninterpreted_function_rules_out_is_infeasible() -> None:
    """The proving encoding leaves `SIGN` an uninterpreted function, one value at one
    argument, so no interpretation makes `SIGN(b) = 1 AND SIGN(b) = 2` TRUE: refuted
    by congruence (§6.6, §7.5)."""
    suite = _suite("SELECT a FROM r WHERE SIGN(b) = 1 AND SIGN(b) = 2")
    (positive,) = [b for b, _ in suite.coverage if b.outcome is Outcome.POSITIVE]
    assert dict(suite.coverage)[positive] is Status.INFEASIBLE


def test_a_search_that_ends_without_rows_proves_nothing() -> None:
    """`b * b = 2` has no integer solution, but a product of two unknowns is an
    uninterpreted function to the abstraction, which refutes nothing; the search
    ends without rows, and its target is missed (§6.5, §11)."""
    suite = _suite("SELECT a FROM r WHERE b * b = 2")
    (positive,) = [b for b, _ in suite.coverage if b.outcome is Outcome.POSITIVE]
    assert dict(suite.coverage)[positive] is Status.MISSED


def test_targets_on_a_path_never_realized_are_unreached() -> None:
    """No search realizes the path that asks `b * b = 2`, which the abstraction does
    not refute; the outcomes of `c > 5` on that path are never proposed (§3.8,
    §5.3)."""
    suite = _suite("SELECT a FROM r WHERE b * b = 2 AND c > 5")
    statuses = {
        status
        for b, status in suite.coverage
        if b.decision.kind is Kind.CONDITION and b.outcome is Outcome.FALSE
    }
    assert Status.UNREACHED in statuses


def test_a_grouping_is_covered_with_one_and_two_groups_of_one_and_two_rows() -> None:
    """GROUP BY: one group and two groups, a group of one row and one of two (§3.2)."""
    suite = _suite("SELECT b, COUNT(*) FROM s GROUP BY b")
    reached = {
        (b.decision.kind, b.outcome)
        for b, status in suite.coverage
        if status is Status.COVERED
    }
    assert {
        (Kind.GROUPS, Outcome.ONE),
        (Kind.GROUPS, Outcome.TWO),
        (Kind.AGGREGATE, Outcome.ONE),
        (Kind.AGGREGATE, Outcome.TWO),
    } <= reached


def test_an_atom_never_null_has_no_unknown_branch() -> None:
    """`v.uy` is NOT NULL, so `v.uy > 2` has no UNKNOWN branch (§3.3)."""
    _, status = _first_database("SELECT v.k FROM v WHERE v.uy > 2")
    assert not [b for b in status if b.outcome is Outcome.UNKNOWN]


def test_a_duplicate_in_a_table_without_a_key_is_one_row_twice() -> None:
    """DISTINCT over every column of `s` sees a duplicate only in one row twice: two
    candidate rows given equal values are one row of multiplicity two (§5.1)."""
    decisions, suite = _searched("SELECT DISTINCT b, c FROM s")
    status = dict(suite.coverage)
    duplicate = [b for b in status if b.outcome is Outcome.DUPLICATE]
    assert duplicate and all(status[b] is Status.COVERED for b in duplicate)
    (database,) = [
        d for d in suite.databases if duplicate[0] in covered(decisions, d, PARAMS)
    ][:1]
    assert any(n >= 2 for n in database[("public", "s")].values())


def test_a_duplicate_over_a_join_is_two_rows_apart_in_each_table() -> None:
    """`GROUP BY r.b` over `t ⋈ r` fixes neither atom: its duplicate is two rows of
    `r` sharing `b`, apart in their keys, each with a `t` row of its own (§3.2)."""
    decisions, suite = _searched("SELECT r.b FROM t JOIN r ON t.r_a = r.a GROUP BY r.b")
    status = dict(suite.coverage)
    (duplicate,) = [b for b in status if b.outcome is Outcome.DUPLICATE]
    assert status[duplicate] is Status.COVERED
    database = next(
        d for d in suite.databases if duplicate in covered(decisions, d, PARAMS)
    )
    joined = {row[1] for row in database[("public", "t")]}
    shared = [
        (x, y)
        for x in database[R]
        for y in database[R]
        if x[0] < y[0] and x[1] == y[1] and {x[0], y[0]} <= joined
    ]
    assert shared


def test_a_count_a_key_holds_to_one_row_is_proved_not_to_reach_two() -> None:
    """`COUNT(*)` of `r` with its key `a = 1` has at most one row: the abstraction's
    key lemma refutes the outcome of two before any proposal (§6.6)."""
    suite = generate(query("SELECT COUNT(*) FROM r WHERE a = 1"), SCHEMA, Z3Adapter)
    status = {(b.decision.kind, b.outcome): s for b, s in suite.coverage}
    assert status[(Kind.AGGREGATE, Outcome.TWO)] is Status.INFEASIBLE


def test_a_tie_at_a_limit_is_two_rows_tied_at_the_top() -> None:
    """`ORDER BY b DESC LIMIT 1` over the rows with a `b` ties at its boundary on two
    rows of `r` sharing the greatest `b`, one shown and one hidden (§3.7)."""
    sql = "SELECT a FROM r WHERE b IS NOT NULL ORDER BY b DESC LIMIT 1"
    suite = generate(query(sql), SCHEMA, Z3Adapter)
    decisions = _decisions(sql)
    status = dict(suite.coverage)
    (tie,) = [
        b for b in status if (b.decision.kind, b.outcome) == (Kind.LIMIT, Outcome.TIE)
    ]
    assert status[tie] is Status.COVERED
    database = next(d for d in suite.databases if tie in covered(decisions, d, PARAMS))
    values = [row[1] for row in database[R] if row[1] is not None]
    assert values.count(max(values)) >= 2


LIMITED = [
    "SELECT b FROM s ORDER BY b LIMIT 1",
    "SELECT b FROM r ORDER BY c LIMIT 1",
    "SELECT b FROM s GROUP BY b ORDER BY COUNT(*) DESC LIMIT 1",
]


@pytest.mark.parametrize("sql", LIMITED)
def test_more_rows_than_a_limit_shows_are_covered(sql: str) -> None:
    """The `beyond` branch counts the rows of an ordered bag, ordering keeping every
    copy (§5.1), and two different rows of the bag it shows, whatever the hidden
    sort key (§3.8)."""
    _, status = _first_database(sql)
    beyond = [b for b in status if b.outcome is Outcome.BEYOND]
    assert beyond and all(status[b] is Status.COVERED for b in beyond)


# ---- the cells solved (design/generate.md §5.1) ----


def _two_rows_of_r(instance: Instance) -> tuple[OpenRows, Attr, Attr]:
    """Two input rows of r(a, b, c), keyed by a, each with a presence, at fresh
    values."""
    problem = OpenRows(instance, 0)
    (x,) = problem.group([SCHEMA.table(R)], 1, [{}])
    (y,) = problem.group([SCHEMA.table(R)], 1, [{}])
    return problem, x, y


def test_only_the_cells_the_branch_reads_are_solved() -> None:
    """Two input rows' keys are kept apart over the key's cells alone (§8.2)."""
    problem, x, y = _two_rows_of_r(Instance(SCHEMA))
    read = frozenset({Attr(x, 0), Attr(x, 1), Attr(y, 0), Attr(y, 1)})
    solved = frozenset().union(*map(variables, problem.schema_requirements(read)))
    assert solved == {Attr(x, 0), Attr(y, 0)}


def test_a_key_no_branch_reads_needs_no_condition() -> None:
    problem, x, y = _two_rows_of_r(Instance(SCHEMA))
    assert problem.schema_requirements(frozenset({Attr(x, 1), Attr(y, 1)})) == []


def test_an_unread_key_that_meets_a_fixed_rows_key_is_solved() -> None:
    instance = Instance(SCHEMA)
    instance.commit(instance.extended({(R, (7, 0, 0)): 1}))
    problem, x, _ = _two_rows_of_r(instance)
    problem.current[Attr(x, 0)] = 7
    solved = frozenset().union(
        *map(variables, problem.schema_requirements(frozenset()))
    )
    assert solved == {Attr(x, 0)}


def test_input_rows_that_agree_on_a_key_are_one_row() -> None:
    problem, x, y = _two_rows_of_r(Instance(SCHEMA))
    problem.current[Attr(x, 0)] = problem.current[Attr(y, 0)] = 7
    rows = problem.made()
    assert list(rows) == [(R, tuple(problem.current[Attr(x, j)] for j in range(3)))]


def test_an_input_rows_key_is_apart_from_every_other_input_rows() -> None:
    """An input row is a row of its own to the run: no merge (§6.5, §8.2)."""
    problem, x, y = _two_rows_of_r(Instance(SCHEMA))
    read = frozenset({Attr(x, 0), Attr(y, 0)})
    found = problem.schema_requirements(read)
    assert not any(isinstance(c, NullSafeEQ) for r in found for c in r.cond.children)
    assert sum(isinstance(r.cond, Or3) for r in found) == 1  # the key apart


def test_a_fresh_value_avoids_the_fixed_cells_and_every_input_given_so_far() -> None:
    """Fresh values are per family and found incrementally (§5.2)."""
    instance = Instance(SCHEMA)
    instance.commit(instance.extended({(R, (1, 2, 3)): 1}))
    problem = OpenRows(instance, 0)
    (x,) = problem.group([SCHEMA.table(R)], 1, [{}])
    first = [problem.current[Attr(x, j)] for j in range(3)]
    assert first == [4, 5, 6]
    problem.assign({Attr(x, 0): 7})
    assert problem.fresh(INT) == 8
    assert problem.fresh(INT, {8, 9}) == 10


def test_an_uninterpreted_aggregate_reads_rows_on_every_productive_database() -> None:
    """`BIT_AND(c)` is an aggregate as `MAX(c)` is: the productive branch asks its
    bag for a row, so `s` has rows wherever the query is productive (§3.6)."""
    decisions, suite = _searched("SELECT a, (SELECT BIT_AND(c) FROM s) FROM r")
    productive = [
        d
        for d in suite.databases[1:]
        if decisions.productive in covered(decisions, d, PARAMS)
    ]
    assert productive and all(d[S] for d in productive)


@pytest.mark.parametrize(
    "sql",
    [
        (
            "SELECT r.a FROM r JOIN s ON r.b = s.b WHERE s.c = 1 "
            "AND r.c = (SELECT b FROM s WHERE c = 1)"
        ),
        "SELECT s.b FROM s WHERE s.b = (SELECT b FROM s WHERE c = 1)",
    ],
    ids=["beside a join", "beside its own table"],
)
def test_no_grown_database_gives_a_scalar_subquery_two_rows(sql: str) -> None:
    """`s` has no key, and the query reads its rows with `c = 1` beside a subquery
    over them, so a database can give the subquery two rows, where SQL fails; the
    search asks for at most one, and the query fails on no database it grows
    (design/generate.md §5.3)."""
    normal = spnf(query(sql), FACTS)
    suite = _suite(sql)
    assert len(suite.databases) > 1
    for database in suite.databases:
        points: list = []
        evaluate(normal, database, parameters(SCHEMA, points))
        assert not any(name.startswith("undefined:") for name, _ in points)


def _inputs(sql: str, table: tuple[str, ...]) -> tuple[OpenRows, list[int]]:
    """The inputs of the query's productive target on the empty database, and those
    of `table`."""
    problem = core_inputs(_productive(sql), Instance(SCHEMA), PARAMS, Z3Adapter)
    rows = [i for i, t in problem.rows.items() if t.name == table]
    return problem, rows


def test_a_count_the_path_compares_with_a_constant_is_a_group_of_its_copies() -> None:
    """A group of `r`'s key reads `COUNT(*)` of its `s` rows as a sub-bag, which `= 3`
    in the productive branch compares with a constant: the core reads it three times,
    one row of `s` and its copies, an input group whose multiplicity reaches three;
    the group's own row of `s` has a presence, so the run may drop it
    (design/generate.md §6.3, §6.5)."""
    sql = "SELECT r.a FROM r JOIN s ON r.b = s.b GROUP BY r.a HAVING COUNT(*) = 3"
    problem, rows = _inputs(sql, S)
    assert sorted(problem.most[i] for i in rows) == [1, 3]


def test_a_count_more_rows_could_change_proves_nothing() -> None:
    """`r.c = (SELECT COUNT(*) FROM s)` with `r.c > 5` needs six rows of `s`; over the
    one the branch opens it is blocked, which proves nothing: the productive branch is
    not infeasible (design/generate.md §8.2)."""
    suite = _suite("SELECT a FROM r WHERE r.c > 5 AND r.c = (SELECT COUNT(*) FROM s)")
    (status,) = [s for b, s in suite.coverage if b.outcome is Outcome.PRODUCTIVE]
    assert status is not Status.INFEASIBLE


# ---- multiplicities and copies ---------------------------------------------------------


def test_a_count_past_a_threshold_is_covered_by_copies_of_one_row() -> None:
    """`HAVING COUNT(t.k) > 5` over `t`'s rows of one `r`: one candidate row of `t`,
    of multiplicity up to six, written as six rows that keep `r_a` and differ in their
    key `k` (design/generate.md §5.1)."""
    sql = "SELECT r.a FROM r JOIN t ON t.r_a = r.a GROUP BY r.a HAVING COUNT(t.k) > 5"
    normal = spnf(query(sql), FACTS)
    assert any(evaluate(normal, d, PARAMS) for d in _suite(sql).databases)
    for database in _suite(sql).databases:
        rows = list(database[T])
        assert len({row[0] for row in rows}) == len(rows)  # the keys differ


def test_copies_differ_in_their_free_key_columns_or_are_one_row_without_a_key() -> None:
    """A candidate of multiplicity three: three rows of `r` with fresh keys and the
    same other values; one row of `s`, which has no key, of multiplicity three (§5.1)."""
    problem = OpenRows(Instance(SCHEMA), 0)
    (x,) = problem.group([SCHEMA.table(R)], 3, [{0: None}])
    (y,) = problem.group([SCHEMA.table(S)], 3, [{}])
    made = problem.made()
    r_rows = [row for (table, row) in made if table == R]
    assert len({row[0] for row in r_rows}) == 3
    assert {row[1:] for row in r_rows} == {
        (problem.current[Attr(x, 1)], problem.current[Attr(x, 2)])
    }
    s_row = (problem.current[Attr(y, 0)], problem.current[Attr(y, 1)])
    assert made[(S, s_row)] == 3


def test_an_atom_whose_key_the_sub_bag_equates_has_no_copies() -> None:
    """`u`'s key `(x, y)` is equated whole with `r`'s columns, the same in every copy:
    no copy of `u`'s row can differ, so the count's second read is an input row of
    its own with a presence, its key fresh, never a multiplicity (§6.3, §6.5)."""
    sql = (
        "SELECT a FROM r WHERE "
        "(SELECT COUNT(*) FROM u WHERE u.x = r.a AND u.y = r.b) = 2"
    )
    problem, rows = _inputs(sql, U)
    assert [problem.most[i] for i in rows] == [1, 1]


def test_a_count_over_a_join_of_keys_is_never_called_infeasible() -> None:
    """`t.k = v.k` reads both keys, so neither table's copies could differ: the count
    opens four rows of each that may differ, and only the count's UNKNOWN, which a
    `COUNT` never takes, and the subquery's empty bag, an aggregate's one row, are
    reported infeasible, since `t = v = {1, 2, 3, 4}` meets the others (§3.6,
    §5.1)."""
    suite = _suite(
        "SELECT a FROM r WHERE (SELECT COUNT(*) FROM t JOIN v ON t.k = v.k) > 3"
    )
    infeasible = [b for b, s in suite.coverage if s is Status.INFEASIBLE]
    assert all(
        b.outcome is Outcome.UNKNOWN
        or (b.decision.kind, b.outcome) == (Kind.SCALAR, Outcome.EMPTY)
        for b in infeasible
    )


def test_copies_never_vary_a_key_column_a_condition_reads() -> None:
    """`t.k IN (…)` reads `t`'s key: no copy of the count's row can differ, so its
    three reads are three rows of `t`, beside the context's own row of `t`, each with
    a presence, and a database of the suite gives the subquery three rows (§6.3,
    §6.5)."""
    sql = "SELECT a FROM r WHERE (SELECT COUNT(*) FROM t WHERE t.k IN (5, 6, 7, 8)) > 2"
    normal = spnf(query(sql), FACTS)
    problem, rows = _inputs(sql, T)
    assert [problem.most[i] for i in rows] == [1, 1, 1, 1]
    assert any(evaluate(normal, d, PARAMS) for d in _suite(sql).databases)


def test_copies_of_a_group_never_meet() -> None:
    """A group of `r` and `w` whose class `r.a = w.r_a` varies, of multiplicity four:
    four copies, each `w` row joining its own `r` row, so the join has four rows, not
    sixteen (design/generate.md §5.1)."""
    problem = OpenRows(Instance(SCHEMA), 0)
    r, w = SCHEMA.table(R), SCHEMA.table(W)
    x, y = problem.group([r, w], 4, [{0: "a"}, {0: None, 1: "a"}])
    problem.assign({Attr(y, 1): problem.current[Attr(x, 0)]})  # as solving joins them
    database: Database = {t.name: {} for t in SCHEMA.tables}
    for (table, row), n in problem.made().items():
        database[table][row] = n
    joined = query("SELECT r.b FROM r JOIN w ON w.r_a = r.a")
    assert sum(evaluate(joined, database, PARAMS).values()) == 4
    assert valid(database, SCHEMA, PARAMS)


def test_a_large_limit_over_a_join_is_covered_by_copies_of_one_group() -> None:
    """`LIMIT 2 OFFSET 30` over `r ⋈ w` on `r`'s key needs 33 joined rows: one group
    of 33 copies covers the `LIMIT` branch (design/generate.md §3.5, §5.1)."""
    sql = "SELECT r.b FROM r JOIN w ON w.r_a = r.a ORDER BY r.c LIMIT 2 OFFSET 30"
    suite = _suite(sql)
    (status,) = [s for b, s in suite.coverage if b.outcome is Outcome.BEYOND]
    assert status is Status.COVERED
    joined = query("SELECT r.b FROM r JOIN w ON w.r_a = r.a")
    grown = suite.databases[-1]
    assert sum(evaluate(joined, grown, PARAMS).values()) >= 33


def test_a_row_of_a_one_column_table_is_read_whole_as_a_row() -> None:
    """`NOT IN` over a table of one column reads an input row whole against the table's
    fixed rows: a key of the row's sort, which a row of one column keeps, not its
    column's (design/generate.md §6.5). The generation ends, every database valid."""
    schema = read_schema("CREATE TABLE mynumbers (num INTEGER);", "mysql")
    sql = (
        "SELECT MAX(num) AS num FROM mynumbers WHERE num NOT IN "
        "(SELECT DISTINCT num FROM mynumbers GROUP BY num HAVING COUNT(*) > 1)"
    )
    suite = generate(translate(sql, schema), schema, Z3Adapter)
    params = parameters(schema)
    assert all(valid(database, schema, params) for database in suite.databases)
