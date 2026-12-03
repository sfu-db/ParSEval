"""Translate the PostgreSQL set's query pairs in `example/postgres/GPT-5.4 (1).csv`.

Each row pairs a benchmark query (DSB, TPC-DS, TPC-H, JOB, Stack Overflow) with
an LLM rewrite, labelled `equiv` when both returned the same result on
PostgreSQL 16. The labels are not trusted, so these tests check what translation
alone can (design/uexpr.md §9): the DDL keeps every key, and every query translates
into a term with one column per SELECT item (a query that does not fails with its
error, e.g. the feature of an `UnsupportedError`).
"""

from __future__ import annotations

import pytest
import sqlglot
from postgres import (
    CASES,
    DDL_FILES,
    DIALECT,
    Case,
    ddl,
    schema,
    translation,
)
from sqlglot import exp

from parseval.ir.sorts import FnSort, TupleSort
from parseval.ir.terms import Term

pytestmark = pytest.mark.dataset

# Rows whose SQL does not fit the schema, so no translator could accept them.
BAD_DATA = {
    ("dsb", "28"): "customer has c_last_review_date, not c_last_review_date_sk",
}


def row_sort(term: Term) -> TupleSort:
    sort = term.sort
    assert isinstance(sort, FnSort) and isinstance(sort.param, TupleSort), sort
    return sort.param


def _case_param(case: Case) -> object:
    reason = BAD_DATA.get((case.db, case.id))
    marks = [pytest.mark.skip(reason=reason)] if reason else []
    return pytest.param(case, id=case.key, marks=marks)


CASE_PARAMS = [_case_param(case) for case in CASES]


@pytest.mark.parametrize("db", sorted(DDL_FILES))
def test_ddl_keeps_every_key(db: str) -> None:
    """The schema has as many primary and foreign keys as the DDL declares, in
    CREATE TABLE or by ALTER TABLE."""
    statements = ddl(db)
    trees = [
        tree for tree in sqlglot.parse(statements, read=DIALECT) if tree is not None
    ]
    nodes = [node for tree in trees for node in tree.walk()]
    primary_keys = sum(
        isinstance(node, (exp.PrimaryKey, exp.PrimaryKeyColumnConstraint))
        for node in nodes
    )
    foreign_keys = sum(
        isinstance(node, exp.ForeignKey)
        or (
            isinstance(node, exp.Reference)
            and isinstance(node.parent, exp.ColumnConstraint)
        )
        for node in nodes
    )
    tables = schema(db).tables
    assert sum(bool(table.primary_key) for table in tables) == primary_keys
    assert sum(len(table.foreign_keys) for table in tables) == foreign_keys


@pytest.mark.parametrize("case", CASE_PARAMS)
def test_each_query_translates_with_one_column_per_select_item(case: Case) -> None:
    result = translation(case)
    if isinstance(result, Exception):
        raise result
    query = sqlglot.parse_one(case.sql, read=DIALECT)
    assert isinstance(query, exp.Query)
    if not any(select.is_star for select in query.selects):
        assert len(row_sort(result).columns) == len(query.selects)
    assert str(result)
