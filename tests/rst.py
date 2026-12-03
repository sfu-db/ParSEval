"""The schema the IR and normalization tests share: r(a, b, c) with primary key a,
s(b, c) without a key, t(k, r_a, v, d) with primary key k and a foreign key
r_a → r.a, u(x, y) with primary key (x, y), and v(k, uy, ux) with primary key k and a
foreign key (uy, ux) → u(y, x) that names the key's columns in another order, and
w(k, r_a) with primary key k and a NOT NULL foreign key r_a → r.a; and `query`,
the term of a query over it."""

from __future__ import annotations

from parseval.ir.facts import Facts
from parseval.ir.specs import Schema, Table
from parseval.ir.terms import Term
from parseval.sql import read_schema, translate

# r and s alone: the evaluator's tests load them into SQLite, which cannot store
# the values of t's DECIMAL column.
RS_DDL = """
CREATE TABLE r (a INT PRIMARY KEY, b INT, c INT);
CREATE TABLE s (b INT, c INT);
"""
DDL = (
    RS_DDL
    + """
CREATE TABLE t (k INT PRIMARY KEY, r_a INT REFERENCES r (a), v VARCHAR(3), d DECIMAL(5, 2));
CREATE TABLE u (x INT, y INT, PRIMARY KEY (x, y));
CREATE TABLE v (
  k INT PRIMARY KEY, uy INT NOT NULL, ux INT NOT NULL,
  FOREIGN KEY (uy, ux) REFERENCES u (y, x)
);
CREATE TABLE w (k INT PRIMARY KEY, r_a INT NOT NULL REFERENCES r (a));
"""
)
SCHEMA = read_schema(DDL, "postgres")
FACTS = Facts(SCHEMA)
R, S = ("public", "r"), ("public", "s")

# The hand-built examples of `examples.py` name r and s at ("r",) and ("s",).
EXAMPLE_SCHEMA = Schema(
    tuple(
        Table((t.name[-1],), t.columns, t.primary_key)
        for t in SCHEMA.tables
        if t.name in (R, S)
    )
)
EXAMPLE_FACTS = Facts(EXAMPLE_SCHEMA)


def query(sql: str) -> Term:
    """The term of the PostgreSQL query `sql` over SCHEMA (design/uexpr.md §9)."""
    return translate(sql, SCHEMA)
