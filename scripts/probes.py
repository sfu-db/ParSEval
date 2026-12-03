"""Each query's branches and their probes, with no system (design/coverage.md §6, P9-1):
for every query of BIRD, the PostgreSQL set or LeetCode, each branch with its decision,
its outcome, its context in the IR as the run reads it (`read_context`) and its probe
in the dataset's dialect, or the class that leaves it unprobed; each probe written by
sqlglot in the dialect and read back.

    uv run python scripts/probes.py bird|postgres|leetcode [out]

`out` defaults to the repository's `tmp/probes`, which git ignores. Writes, for each
query once, `<out>/<dataset>/<key>-<side>.sql`, its branches; prints the counts over
the dataset: queries translated, and branches printed, unprobed by reason, and probes
sqlglot cannot read back."""

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from functools import cache
from pathlib import Path

import benchmark
import bird
import leetcode
import postgres
import sqlglot
from sqlglot.errors import ParseError

from parseval.cover import contexts
from parseval.generate.decisions.outcomes import Branch
from parseval.ir.printer import pretty
from parseval.ir.specs import Schema
from parseval.ir.terms import Term
from parseval.sql import QueryError, UnsupportedError, read_schema, translate
from parseval.sql.errors import Unprobed
from parseval.sql.printer import Probes

DATASETS: dict[str, Callable[[], Sequence[benchmark.Pair]]] = {
    "bird": bird.benchmark_pairs,
    "postgres": postgres.benchmark_pairs,
    "leetcode": leetcode.benchmark_pairs,
}
OUT = Path(__file__).parents[1] / "tmp" / "probes"


@cache
def _schema(ddl: str, dialect: str) -> Schema:
    return read_schema(ddl, dialect)


def _queries(pairs: Sequence[benchmark.Pair]) -> Iterator[tuple[str, str, Schema]]:
    """Each query of `pairs` once, by the first pair and side it is in, with its
    schema."""
    seen: set[tuple[str, str]] = set()
    for pair in pairs:
        for side, sql in (("1", pair.q1), ("2", pair.q2)):
            if (sql, pair.schema) in seen:
                continue
            seen.add((sql, pair.schema))
            yield f"{pair.key}-{side}", sql, _schema(pair.schema, pair.dialect)


def _status(context: Term, probes: Probes, schema: Schema) -> tuple[str, str]:
    """What became of the probe of a branch's `context`, and its SQL where it was
    written."""
    try:
        sql = probes.probe(context)
    except Unprobed as unprobed:
        return f"unprobed: {unprobed.term}: {unprobed.detail}", ""
    try:
        sqlglot.parse_one(sql, read=schema.dialect)
    except ParseError:
        return "unread", sql
    return "printed", sql


def _written(branch: Branch, status: str, context: Term, sql: str) -> str:
    """`branch` as the file shows it: its decision, outcome and status, its context
    as comments, and its probe."""
    parts = "".join(
        f" {' '.join(pretty(p).split())}" if isinstance(p, Term) else f" arm {p}"
        for p in branch.part
    )
    head = f"-- {branch.decision.kind.value} {branch.outcome.value}{parts}: {status}"
    commented = "\n".join(f"-- {line}" for line in pretty(context).splitlines())
    return f"{head}\n{commented}\n{sql + ';' if sql else ''}"


def main() -> None:
    dataset = sys.argv[1]
    out = (Path(sys.argv[2]) if len(sys.argv) > 2 else OUT) / dataset
    out.mkdir(parents=True, exist_ok=True)
    queries: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    for key, sql, schema in _queries(DATASETS[dataset]()):
        try:
            query = translate(sql, schema)
        except (QueryError, UnsupportedError):
            queries["untranslated"] += 1
            continue
        queries["translated"] += 1
        probes = Probes(schema)
        blocks = []
        for branch, context in contexts(query, schema):
            status, probed = _status(context, probes, schema)
            statuses[status.split(" (")[0]] += 1
            blocks.append(_written(branch, status, context, probed))
        (out / f"{key}.sql").write_text(
            f"{sql.strip()}\n\n" + "\n\n".join(blocks) + "\n"
        )
    print(f"queries: {dict(queries)}")
    total = sum(statuses.values())
    for status, n in statuses.most_common():
        print(f"{n:7} {100 * n / total:5.1f}%  {status}")
    print(f"in {out}")


if __name__ == "__main__":
    main()
