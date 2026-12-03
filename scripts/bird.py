"""The BIRD dev set in `example/sqlite`: for each question, the gold query
(`dev.json`) and the query DAIL-SQL predicted for it (`dail.txt`, one per line, in
the questions' order), over eleven SQLite databases whose DDL is in
`dev_schema.json`. The pairs carry no label: given SQLite's connection, `disprove`
decides a counterexample by running both queries on it there (design/api.md §5).
`suites.py` reads its queries.

    uv run python scripts/bird.py disprove [--limit 0] [--workers 4] [--seconds 30]
        [--shard K/N] [--connection sqlite://]
    uv run python scripts/bird.py summary results/bird-*.jsonl
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import benchmark

from parseval.ir.specs import Schema
from parseval.ir.terms import Term
from parseval.sql import QueryError, UnsupportedError, read_schema, translate

ROOT = Path(__file__).parents[1] / "example" / "sqlite"
DIALECT = "sqlite"


@dataclass(frozen=True, slots=True)
class Pair:
    """A question's gold query and the predicted one, on the database `db`."""

    db: str
    id: int
    gold: str
    predicted: str

    @property
    def key(self) -> str:
        return f"{self.db}-{self.id}"


def _pairs() -> list[Pair]:
    questions = json.loads((ROOT / "dev.json").read_text())
    predicted = (ROOT / "dail.txt").read_text().splitlines()
    return [
        Pair(q["db_id"], q["question_id"], q["SQL"], p)
        for q, p in zip(questions, predicted, strict=True)
    ]


PAIRS = _pairs()


@cache
def ddl(db: str) -> str:
    """The `CREATE TABLE` statements of `db`, as SQLite runs them."""
    statements = json.loads((ROOT / "dev_schema.json").read_text())[db]
    return ";\n".join(s.strip().rstrip(";") for s in statements) + ";"


@cache
def schema(db: str) -> Schema:
    return read_schema(ddl(db), DIALECT)


@cache
def translation(sql: str, db: str) -> Term | Exception:
    """The term of `sql` on `db`, or the error of a query parseval does not
    translate; any other exception is a bug, and propagates."""
    try:
        return translate(sql, schema(db))
    except (QueryError, UnsupportedError) as error:
        return error


def benchmark_pairs() -> list[benchmark.Pair]:
    """Each gold query against its prediction, on SQLite."""
    return [
        benchmark.Pair(p.key, p.gold, p.predicted, ddl(p.db), DIALECT) for p in PAIRS
    ]


if __name__ == "__main__":
    parser, _ = benchmark.command_line("bird", benchmark_pairs, __doc__ or "")
    arguments = parser.parse_args()
    arguments.run(arguments)
