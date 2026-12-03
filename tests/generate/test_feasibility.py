"""The cardinality abstraction of a target's context (design/generate.md §6.6, §11):
targets infeasible by construction are refuted before any proposal, over a nullable
key too; a target a database covers is never refuted, neither among the shared
schema's queries on random databases nor in the cases random databases rarely
reach; and a product of two unknowns, uninterpreted, refutes nothing (§7.5)."""

from __future__ import annotations

import pytest
from rst import SCHEMA, query
from seeded import random_database, seeded_params

from parseval.generate import generate, parameters
from parseval.generate.coverage import covered
from parseval.generate.decisions.outcomes import Branch, Kind, Outcome, Status
from parseval.generate.decisions.walk import Decisions
from parseval.generate.feasibility import Feasibility
from parseval.ir.eval import Database, Row
from parseval.ir.facts import Facts
from parseval.ir.specs import Schema
from parseval.normalize.strategy import spnf
from parseval.solver import Z3Adapter
from parseval.sql import read_schema, translate

# A float column beside a key; and SQLite's text, which it reads as a moment.
FLOATS = read_schema(
    "CREATE TABLE f (k INT PRIMARY KEY, x DOUBLE PRECISION, y DOUBLE PRECISION);",
    "postgres",
)
TEXTS = read_schema("CREATE TABLE m (k INTEGER PRIMARY KEY, t TEXT);", "sqlite")


def _decisions(sql: str, schema: Schema = SCHEMA) -> Decisions:
    facts = Facts(schema)
    return Decisions(spnf(translate(sql, schema), facts), facts)


def _every(decisions: Decisions) -> list[Branch]:
    first = decisions.productive
    return [*([first] if first is not None else []), *decisions.branches]


def _refuted(decisions: Decisions, branch: Branch, schema: Schema = SCHEMA) -> bool:
    feasibility = Feasibility(Facts(schema), Z3Adapter)
    return feasibility.infeasible(decisions.target(branch).condition)


def _database(schema: Schema, rows: dict[str, list[Row]]) -> Database:
    """The database of `schema` whose table named `name` holds `rows[name]`, each
    once."""
    return {t.name: {row: 1 for row in rows.get(t.name[-1], [])} for t in schema.tables}


# ---- infeasible by construction ------------------------------------------------------


HAVING_COUNT = "SELECT b, COUNT(*) FROM s GROUP BY b HAVING COUNT(*) > 1"
HAVING_VALUES = "SELECT b, COUNT(c) FROM s GROUP BY b HAVING COUNT(c) > 1"
BY_KEY = "SELECT a, COUNT(*) FROM r GROUP BY a HAVING COUNT(*) > 1"
COUNTED_KEY = "SELECT b, COUNT(a) FROM r GROUP BY b"
TIED = "SELECT b, COUNT(*) FROM s GROUP BY b ORDER BY b"

# `s.b` and `r.c` are nullable: the group's key may be NULL in the first cases and
# the last two.
CONSTRUCTED = [
    ("group-one-under-count-star", HAVING_COUNT, Kind.SQUASH, Outcome.ONE),
    ("group-one-under-count-of-values", HAVING_VALUES, Kind.SQUASH, Outcome.ONE),
    ("empty-bag-under-count", HAVING_COUNT, Kind.AGGREGATE, Outcome.EMPTY),
    ("group-past-one-on-a-key", BY_KEY, Kind.QUERY, Outcome.PRODUCTIVE),
    ("duplicate-a-key-makes-unique", COUNTED_KEY, Kind.AGGREGATE, Outcome.DUPLICATE),
    ("tie-on-a-group-key", TIED, Kind.ORDER, Outcome.TIE),
    ("tie-on-a-tables-key", "SELECT a, b FROM r ORDER BY a", Kind.ORDER, Outcome.TIE),
    (
        "group-one-over-a-nullable-key",
        "SELECT c, COUNT(*) FROM r GROUP BY c HAVING COUNT(*) > 1",
        Kind.SQUASH,
        Outcome.ONE,
    ),
    (
        "tie-on-a-nullable-group-key",
        "SELECT c, COUNT(*) FROM r GROUP BY c ORDER BY c",
        Kind.ORDER,
        Outcome.TIE,
    ),
]


@pytest.mark.parametrize(
    ("sql", "kind", "outcome"),
    [case[1:] for case in CONSTRUCTED],
    ids=[case[0] for case in CONSTRUCTED],
)
def test_a_target_infeasible_by_construction_is_refuted_before_any_proposal(
    sql: str, kind: Kind, outcome: Outcome
) -> None:
    """Each kind of §3.8: the abstraction refutes the target's context, and the
    generation reports it infeasible."""
    decisions = _decisions(sql)
    found = [
        b for b in _every(decisions) if (b.decision.kind, b.outcome) == (kind, outcome)
    ]
    assert found and all(_refuted(decisions, b) for b in found)
    status = dict(generate(query(sql), SCHEMA, Z3Adapter).coverage)
    assert all(status[b] is Status.INFEASIBLE for b in found)


def test_the_feasible_targets_beside_them_are_not_refuted() -> None:
    """Beside the refuted ones, the same query's feasible targets stay feasible:
    `COUNT(*) <= 1` FALSE on a group, and a group of two rows."""
    decisions = _decisions(HAVING_COUNT)
    found = {(b.decision.kind, b.outcome): b for b in _every(decisions)}
    for key in [(Kind.SQUASH, Outcome.DUPLICATE), (Kind.AGGREGATE, Outcome.TWO)]:
        assert not _refuted(decisions, found[key])


def test_a_tie_on_a_column_no_key_holds_is_not_refuted() -> None:
    """Two rows of `r` may share `b`, which no key holds: the tie stays feasible
    beside the tie on the key `a`, which a key's witness rows being one refutes."""
    decisions = _decisions("SELECT a, b FROM r ORDER BY b")
    (tie,) = [b for b in _every(decisions) if b.outcome is Outcome.TIE]
    assert not _refuted(decisions, tie)


@pytest.mark.parametrize(
    ("sql", "refuted"),
    [
        ("SELECT k FROM m WHERE t = 'b' AND t = 'c'", True),
        ("SELECT k FROM m WHERE t < 'b' AND t > 'c'", False),
        ("SELECT k FROM m WHERE t LIKE 'b%' AND t LIKE 'c%'", False),
    ],
    ids=["equalities", "orders", "patterns"],
)
def test_text_enters_the_abstraction_by_equality_alone(sql: str, refuted: bool) -> None:
    """Two equalities of a text with different constants are refuted; two orders or
    two patterns no text meets are not: each is an uninterpreted function of its
    operands, which states less than the order, so the abstraction stays sound and
    out of the string theory, and the search decides them (design/generate.md §6.6)."""
    decisions = _decisions(sql, TEXTS)
    assert decisions.productive is not None
    assert _refuted(decisions, decisions.productive, TEXTS) is refuted


TENNIS = read_schema(
    "CREATE TABLE players (player_id INTEGER PRIMARY KEY, player_name VARCHAR(30));"
    "CREATE TABLE championships (year INTEGER PRIMARY KEY, wimbledon INTEGER,"
    " fr_open INTEGER);",
    "mysql",
)


def test_an_unknown_is_a_function_of_the_cells_its_normal_form_reads() -> None:
    """A correlated `SUM` read where its bag normalizes to read no outer cell, and
    where it reads one: one function, named by the normal form, of the cells that
    form reads, the same at every read; not of every cell abstracted before
    normalizing, which gave one name two arities (design/generate.md §6.6)."""
    sql = (
        "WITH c AS (SELECT p.player_id, (SELECT SUM(IF(wimbledon = p.player_id, 1, 0)"
        " + IF(fr_open = p.player_id, 1, 0)) FROM championships) AS n FROM players p)"
        " SELECT * FROM c WHERE n <> 0"
    )
    decisions = _decisions(sql, TENNIS)
    feasibility = Feasibility(Facts(TENNIS), Z3Adapter)
    for branch in _every(decisions):
        feasibility.infeasible(decisions.target(branch).condition)


# ---- soundness -----------------------------------------------------------------------


AVG_OVER_MIN = "SELECT a FROM r WHERE (SELECT AVG(b) FROM s) > (SELECT MIN(b) FROM s)"
UNREACHED_FAILURE = (
    "SELECT a FROM r WHERE r.b > 5 AND (SELECT s.c FROM s WHERE s.b = r.a) = 0"
    " AND (SELECT COUNT(*) FROM s WHERE s.b = r.a) >= 2"
)

# Each with a database that covers the target named, which random databases rarely
# reach: every branch the database covers is never refuted.
COVERED = [
    (
        "avg-above-min",
        SCHEMA,
        AVG_OVER_MIN,
        {"r": [(1, 1, 1)], "s": [(1, 0), (3, 0)]},
        (Kind.SUMMAND, Outcome.POSITIVE),
    ),
    (
        "avg-not-above-min",
        SCHEMA,
        AVG_OVER_MIN,
        {"r": [(1, 1, 1)], "s": [(1, 0)]},
        (Kind.CONDITION, Outcome.FALSE),
    ),
    (
        "float-avg-above-max",
        FLOATS,
        "SELECT k FROM f WHERE (SELECT AVG(x) FROM f) > (SELECT MAX(x) FROM f)",
        {"f": [(1, 0.1, 0.0), (2, 0.1, 0.0), (3, 0.1, 0.0)]},
        (Kind.SUMMAND, Outcome.POSITIVE),
    ),
    (
        "float-sum-rounds",
        FLOATS,
        "SELECT k FROM f WHERE (x + y) - y <> x",
        {"f": [(1, 0.1, 0.2)]},
        (Kind.SUMMAND, Outcome.POSITIVE),
    ),
    (
        "failure-never-reached",
        SCHEMA,
        UNREACHED_FAILURE,
        {"r": [(1, 3, 0)], "s": [(1, 1), (1, 2)]},
        (Kind.CONDITION, Outcome.FALSE),
    ),
    (
        "text-sqlite-reads-as-a-moment",
        TEXTS,
        "SELECT k FROM m WHERE strftime('%Y', t) = '2012' AND t LIKE '%T%'",
        {"m": [(1, "2012-03-04T05:06:07")]},
        (Kind.SUMMAND, Outcome.POSITIVE),
    ),
]


@pytest.mark.parametrize(
    ("schema", "sql", "rows", "named"),
    [case[1:] for case in COVERED],
    ids=[case[0] for case in COVERED],
)
def test_a_target_a_database_covers_is_never_refuted(
    schema: Schema,
    sql: str,
    rows: dict[str, list[Row]],
    named: tuple[Kind, Outcome],
) -> None:
    decisions = _decisions(sql, schema)
    taken = covered(decisions, _database(schema, rows), parameters(schema))
    assert named in {(b.decision.kind, b.outcome) for b in taken}
    assert not [b for b in taken if _refuted(decisions, b, schema)]


QUERIES = [
    "SELECT a FROM r WHERE b > 1 AND c < 2",
    "SELECT a FROM r WHERE b > 1 OR c IS NULL",
    "SELECT b, COUNT(*) FROM s GROUP BY b HAVING COUNT(*) > 1",
    "SELECT b, COUNT(c) FROM s GROUP BY b HAVING COUNT(c) > 1",
    "SELECT b, AVG(c), SUM(c) FROM s GROUP BY b HAVING AVG(c) > MIN(c)",
    "SELECT a, COUNT(*) FROM r GROUP BY a HAVING COUNT(*) > 1",
    "SELECT DISTINCT b FROM s",
    "SELECT DISTINCT r.a FROM r JOIN s ON r.b = s.b",
    "SELECT r.b, COUNT(*) FROM t JOIN r ON t.r_a = r.a GROUP BY r.b",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    "SELECT a FROM r WHERE b IN (SELECT b FROM s WHERE s.c > 0)",
    "SELECT a FROM r WHERE (SELECT COUNT(*) FROM s WHERE s.b = r.a) >= 2",
    UNREACHED_FAILURE,
    "SELECT b FROM r EXCEPT ALL SELECT b FROM s",
    "SELECT b FROM r INTERSECT SELECT b FROM s",
    "SELECT b, COUNT(*) FROM s GROUP BY b ORDER BY b",
    "SELECT a, b FROM r ORDER BY b DESC LIMIT 1",
    "SELECT CASE WHEN b > 1 THEN a ELSE c END FROM r",
    "SELECT a FROM r WHERE b * c > 2 AND b + c < 3",
    "SELECT a FROM r WHERE SIGN(b) = 1 AND c > 0",
    "SELECT t.k FROM t JOIN v ON t.k = v.k WHERE t.v LIKE 'a%'",
    "SELECT u.x FROM u JOIN v ON v.ux = u.x AND v.uy = u.y GROUP BY u.x",
]


# An aggregate's NULL element, the outcome `x IS NULL` of the bag's `[NOT x IS NULL]`,
# which SPNF once copied beside the squash under the bag (design/normalize.md §5).
NULL_ELEMENTS = [
    "SELECT b, COUNT(DISTINCT c), MIN(c), MAX(c) FROM s GROUP BY b",
    "SELECT a, (SELECT MAX(c) FROM s WHERE s.b = r.b) FROM r",
    AVG_OVER_MIN,
]


@pytest.mark.parametrize("sql", [*QUERIES, *NULL_ELEMENTS])
def test_a_target_the_abstraction_refutes_is_covered_by_no_random_database(
    sql: str,
) -> None:
    decisions = _decisions(sql)
    refuted = [b for b in _every(decisions) if _refuted(decisions, b)]
    for seed in range(8):
        database = random_database(SCHEMA, seed, size=4)
        taken = covered(decisions, database, seeded_params(seed))
        assert not [(b.decision.kind, b.outcome) for b in refuted if b in taken], seed


def test_a_product_of_two_unknowns_refutes_nothing() -> None:
    """`b * b = 2` has no integer solution, but the abstraction reads a product of
    two unknowns as an uninterpreted function, which keeps it linear (§6.6)."""
    decisions = _decisions("SELECT a FROM r WHERE b * b = 2")
    (positive,) = [b for b in _every(decisions) if b.outcome is Outcome.POSITIVE]
    assert not _refuted(decisions, positive)
