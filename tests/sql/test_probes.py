"""The printer of probes (design/coverage.md §3): every branch of a query over the shared
schema printed as `SELECT EXISTS (…)` that sqlglot reads back in the dialect; a closed
bag a query's probes read written once; an aggregate of a group read at the group's
key; a dialect's own SQL for a class it means otherwise; a term with no SQL of its
meaning unprobed."""

from __future__ import annotations

import re

import pytest
import sqlglot
from rst import SCHEMA, query

from parseval.cover import contexts
from parseval.generate.decisions.walk import Decisions
from parseval.ir.facts import Facts
from parseval.ir.sorts import INT
from parseval.ir.terms import (
    GT3,
    Attr,
    BVar,
    Const,
    Div,
    Indicator,
    Lam,
    Limit,
    Not3,
    NullSafeEQ,
    Rel,
    Sigma,
    Squash,
    Tuple,
    UMul,
)
from parseval.normalize.strategy import spnf
from parseval.sql import read_schema, translate
from parseval.sql.errors import Unprobed
from parseval.sql.printer import Probes

QUERIES = [
    "SELECT a FROM r WHERE b > 1 AND c < 3",
    "SELECT r.a FROM r JOIN s ON r.b = s.b WHERE s.c IS NULL",
    "SELECT r.a FROM r LEFT JOIN s ON r.b = s.b",
    "SELECT b, COUNT(*) FROM s GROUP BY b HAVING COUNT(*) > 1",
    "SELECT DISTINCT b FROM s",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    "SELECT a FROM r WHERE b IN (SELECT b FROM s)",
    "SELECT a FROM r WHERE b = (SELECT MAX(b) FROM s)",
    "SELECT a FROM r ORDER BY b LIMIT 2",
    "SELECT b FROM r UNION SELECT b FROM s",
    "SELECT b FROM r EXCEPT ALL SELECT b FROM s",
    "SELECT AVG(d) FROM t WHERE v LIKE 'a%'",
    "SELECT a, CASE WHEN b > 1 THEN 'x' ELSE 'y' END FROM r",
]


def _probes(sql: str) -> list[str]:
    """The probe of every branch of `sql` over the shared schema."""
    probes = Probes(SCHEMA)
    return [probes.probe(context) for _, context in contexts(query(sql), SCHEMA)]


@pytest.mark.parametrize("sql", QUERIES, ids=QUERIES)
def test_every_branch_prints_a_probe_its_dialect_reads_back(sql: str) -> None:
    for text in _probes(sql):
        sqlglot.parse_one(text, read="postgres")


def test_an_aggregate_of_a_group_reads_the_group_once_at_its_key() -> None:
    """`HAVING AVG(c) > 1`: the group's rows with their key are a `WITH`, which the
    aggregate reads at the outer row's key, not a correlated join of its own
    (§3.2)."""
    texts = _probes("SELECT b FROM s GROUP BY b HAVING AVG(c) > 1")
    keyed = [t for t in texts if "AVG(" in t]
    assert keyed
    for text in keyed:
        assert text.startswith("WITH b")
        assert "IS NOT DISTINCT FROM" in text


def test_a_closed_bag_a_query_s_probes_read_is_written_once() -> None:
    """Every probe that reads the group's keyed rows lists the one `WITH` the
    query's printer wrote, its aliases alike: written again, they would be new."""
    texts = _probes("SELECT b FROM s GROUP BY b HAVING AVG(c) > 1")
    keyed = [t for t in texts if "AVG(" in t]
    assert len(keyed) > 1
    bodies = {
        re.match(r"WITH b1 AS \((.*?)\)(, b\d+ AS \(| SELECT )", t) for t in keyed
    }
    assert None not in bodies
    assert len({b.group(1) for b in bodies if b is not None}) == 1


def test_a_positional_window_leaves_its_branches_unprobed() -> None:
    """`ROW_NUMBER` numbers rows by the tie-breaker τ and copy ranges, which no
    system states (§3.4)."""
    sql = (
        "SELECT a FROM (SELECT a, ROW_NUMBER() OVER (ORDER BY b) AS n FROM r) q "
        "WHERE n <= 2"
    )
    with pytest.raises(Unprobed):
        _probes(sql)


def test_mysql_divides_integers_by_div() -> None:
    """MySQL's `/` of integers is no integer division: the IR's `Div` of integers is
    MySQL's `DIV` (§3.3)."""
    schema = read_schema("CREATE TABLE r (a INT PRIMARY KEY, b INT);", "mysql")
    (table,) = schema.tables
    x = BVar(0, table.row_sort)
    half = Div(Attr(x, 1), Const(2, INT))
    condition = Squash(
        Sigma(
            Lam(
                table.row_sort,
                UMul((Rel(table.name, x), Indicator(GT3(half, Const(1, INT))))),
            )
        )
    )
    assert " DIV " in Probes(schema).probe(condition)


def test_sqlite_reads_text_as_a_number_by_its_cast() -> None:
    """SQLite reads text as the number its prefix spells, as its `CAST` does (§3.3)."""
    schema = read_schema("CREATE TABLE r (a INT PRIMARY KEY, b TEXT);", "sqlite")
    facts = Facts(schema)
    decisions = Decisions(
        spnf(translate("SELECT a FROM r WHERE CAST(b AS INTEGER) > 1", schema), facts),
        facts,
    )
    probes = Probes(schema)
    texts = [probes.probe(decisions.target(b).condition) for b in decisions.branches]
    assert any("CAST(" in t and "AS INTEGER)" in t for t in texts)


def test_a_limit_of_a_limited_bag_keeps_both() -> None:
    """`Limit(Limit(B, 5), 3)`: the outer limit reads the inner's rows, never takes
    its place."""
    (table,) = [t for t in SCHEMA.tables if t.name == ("public", "r")]
    row = table.row_sort
    bag = Lam(row, Rel(table.name, BVar(0, row)))
    five, three, none = Const(5, INT), Const(3, INT), Const(0, INT)
    condition = Squash(Sigma(Limit(Limit(bag, five, none), three, none)))
    text = Probes(SCHEMA).probe(condition)
    assert "LIMIT 5" in text and "LIMIT 3" in text


def test_a_negated_conjunction_keeps_its_parentheses() -> None:
    """`NOT (a ≡ b AND c ≡ d)`: sqlglot counts `AND` a function, but it binds more
    loosely than `NOT`."""
    (table,) = [t for t in SCHEMA.tables if t.name == ("public", "r")]
    row = table.row_sort
    x, y = BVar(1, row), BVar(0, row)
    apart = Not3(
        NullSafeEQ(Tuple((Attr(x, 1), Attr(x, 2))), Tuple((Attr(y, 1), Attr(y, 2))))
    )
    body = UMul((Rel(table.name, x), Rel(table.name, y), Indicator(apart)))
    condition = Squash(Sigma(Lam(row, Sigma(Lam(row, body)))))
    text = Probes(SCHEMA).probe(condition)
    assert "NOT (" in text
    sqlglot.parse_one(text, read="postgres")
