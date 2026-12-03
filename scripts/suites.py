"""Generate the suite of databases for each BIRD query and dump it (design/generate.md
§2, §9): for each pair, the gold and the predicted query each get `generate`'s
suite, one SQLite `INSERT` script per database of the suite, checked by loading it into
SQLite with the schema and running the query on it.

    uv run python scripts/suites.py [out] [seconds] [workers]

`out` defaults to the repository's `tmp/suites`, which git ignores; each query has
`seconds` (60) in a process of its own, `workers` (16) at a time. Writes, per query,
`<out>/<db>-<id>/<side>/`:

- `query.sql`, the query;
- `db<k>.sql`, the `k`-th database of the suite as `INSERT` statements, from 1 (the empty
  database, `0`, is every suite's first and is not written);
- `db<k>.result.json`, what SQLite gives running the query on it without its final
  `LIMIT` and `OFFSET`, so that every row the order ranks shows: the SQL run, its
  rows, or the error;
- `coverage.json`, each branch's decision, outcome and status;
- `branches.ir`, the same with which outcome of its decision each branch is and its
  context, the path condition along the decision's shortest path, pretty-printed
  (design/generate.md §3.2, §6.1);

and `<out>/summary.json`, each query's result: its databases, whether each loads
into SQLite and how many rows the query without its final `LIMIT` returns on it, or
why there is none (untranslated, timeout, error)."""

from __future__ import annotations

import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import sqlglot
from benchmark import Record, limited
from bird import PAIRS, ddl, schema, translation

from parseval.db_manager import DatabaseManager, Rejected
from parseval.generate import Suite, generate
from parseval.ir.eval import Database
from parseval.ir.printer import pretty
from parseval.ir.terms import Term
from parseval.solver import Z3Adapter
from parseval.sql.dump import dump

OUT = Path(__file__).parents[1] / "tmp" / "suites"
SIDES = ("gold", "predicted")


def _unlimited(sql: str) -> str:
    """`sql` without its final `LIMIT` and `OFFSET`; a subquery keeps its own."""
    tree = sqlglot.parse_one(sql, read="sqlite")
    tree.set("limit", None)
    tree.set("offset", None)
    return tree.sql("sqlite")


def _executed(sql: str, db: str, database: Database) -> dict[str, Any]:
    """`database` loaded into SQLite with `db`'s schema, and what `sql` returns on it:
    its rows, or the error SQLite gives (design/api.md §5)."""
    try:
        with DatabaseManager("sqlite://", ddl(db), schema(db)) as system:
            (rows,) = system.run(database, (sql,))
    except Rejected as rejected:
        return {"sql": sql, "error": rejected.error}
    return {"sql": sql, "rows": [list(r) for r in rows]}


def _branches(suite: Suite) -> str:
    """Each branch of `suite` with its status, which outcome of its decision it is,
    and its context, the path condition along the decision's shortest path
    (design/generate.md §6.1)."""
    return "\n\n".join(
        f"-- {b.decision.kind.value} {b.outcome.value}: {status.value}"
        + "".join(f"\n-- at {_part(p)}" for p in b.part)
        + f"\n{pretty(suite.decisions.target(b).condition)}"
        for b, status in suite.coverage
    )


def _part(p: Term | int) -> str:
    return " ".join(pretty(p).split()) if isinstance(p, Term) else f"arm {p}"


def _one(db: str, sql: str, folder: Path) -> Record:
    """The suite of `sql`, written to `folder`, and its summary."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "query.sql").write_text(sql.strip() + "\n")
    query = translation(sql, db)
    if not isinstance(query, Term):
        return {"result": "untranslated", "error": str(query)}
    found = schema(db)
    suite = generate(query, found, Z3Adapter)
    databases = []
    for k, database in enumerate(suite.databases[1:], start=1):
        script = dump(database, found)
        (folder / f"db{k}.sql").write_text(script + "\n")
        executed = _executed(_unlimited(sql), db, database)
        text = json.dumps(executed, indent=1, default=repr)
        (folder / f"db{k}.result.json").write_text(text + "\n")
        size = sum(n for table in database.values() for n in table.values())
        returned = {"error": executed["error"]} if "error" in executed else {}
        if not returned:
            returned = {"rows returned": len(executed["rows"])}
        databases.append({"db": k, "rows in tables": size, **returned})
    coverage = [
        {
            "decision": b.decision.kind.value,
            "outcome": b.outcome.value,
            "status": status.value,
        }
        for b, status in suite.coverage
    ]
    (folder / "coverage.json").write_text(json.dumps(coverage, indent=1) + "\n")
    (folder / "branches.ir").write_text(_branches(suite) + "\n")
    statuses = Counter(item["status"] for item in coverage)
    return {"result": "generated", "databases": databases, "statuses": statuses}


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else OUT
    limit = float(sys.argv[2]) if len(sys.argv) > 2 else 60.0
    workers = int(sys.argv[3]) if len(sys.argv) > 3 else 16
    jobs = [
        (pair.db, sql, out / pair.key / side, f"{pair.key}/{side}")
        for pair in PAIRS
        for side, sql in zip(SIDES, (pair.gold, pair.predicted), strict=True)
    ]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(
            pool.map(lambda j: (j[3], limited(_one, (j[0], j[1], j[2]), limit)), jobs)
        )
    summary = dict(results)
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    kinds = Counter(r["result"] for r in summary.values())
    generated = [r for r in summary.values() if r["result"] == "generated"]
    written = sum(len(r["databases"]) for r in generated)
    failed = sum(1 for r in generated for d in r["databases"] if "error" in d)
    print(f"queries {len(summary)}: {dict(kinds)}")
    print(f"databases written {written}, rejected by SQLite {failed}; in {out}")


if __name__ == "__main__":
    main()
