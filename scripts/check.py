"""The check of the probes against the run (design/coverage.md §4, P9-2): for each query
of a dataset, its suite generated under the system's moment, each database of it
loaded into the dataset's system, and each branch's probe there compared with whether
one run of the query on the evaluator covers the branch (`covered`). A disagreement is
`generate`'s where the context differs from the run (design/generate.md §4.2); where the
probe differs from its context's value on the evaluator, it is the order's where the
context reads a `LIMIT` or a tie-break, which the system takes in its scan order and the
evaluator in `τ`, the moment's where it reads `now`, and the printer's otherwise.

    uv run python scripts/check.py bird|postgres|leetcode [--connection URL]
        [--limit 0] [--seconds 60] [--workers 16] [--out results/check-<dataset>.jsonl]

`--connection` defaults to `sqlite://`; the PostgreSQL set and LeetCode are checked in
their systems, `$PARSEVAL_POSTGRES` and `$PARSEVAL_MYSQL`. `--limit N` takes N pairs
evenly spread. Writes one record per query as it ends, then prints the counts: branch
and database pairs that agree, that disagree by generate, the order, the moment or the
printer, unprobed
and rejected; queries checked, not translated, past their time; and each
disagreement, its probe and its branch."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import benchmark
import bird
import leetcode
import postgres

from parseval.cover import contexts
from parseval.db_manager import DatabaseManager, Rejected
from parseval.generate import generate, parameters
from parseval.generate.coverage import covered
from parseval.ir.eval import Database, evaluate_value
from parseval.ir.terms import Limit, Now, Term, TieBreak
from parseval.main import given_by
from parseval.solver import Z3Adapter
from parseval.sql import QueryError, UnsupportedError, read_schema, translate
from parseval.sql.errors import Unprobed
from parseval.sql.printer import Probes

WHOSE = ("agree", "generate", "order", "moment", "printer", "unprobed", "rejected")
DATASETS: dict[str, Callable[[], Sequence[benchmark.Pair]]] = {
    "bird": bird.benchmark_pairs,
    "postgres": postgres.benchmark_pairs,
    "leetcode": leetcode.benchmark_pairs,
}


def _checked(sql: str, ddl: str, dialect: str, connection: str) -> benchmark.Record:
    """The probes of `sql`'s branches against the run, on each database of its suite
    loaded into the system at `connection`."""
    schema = read_schema(ddl, dialect)
    try:
        query = translate(sql, schema)
    except (QueryError, UnsupportedError) as error:
        return {"result": "untranslated", "error": str(error)[:200]}
    branches = contexts(query, schema)
    probes = Probes(schema)
    printed: dict[int, str] = {}
    unprobed = 0
    for i, (_, context) in enumerate(branches):
        try:
            printed[i] = probes.probe(context)
        except Unprobed:
            unprobed += 1
    counts: Counter[str] = Counter()
    disagreements: list[dict[str, object]] = []
    with DatabaseManager(connection, ddl, schema) as manager:
        given = given_by(manager, schema)
        suite = generate(query, schema, Z3Adapter, given)
        params = parameters(schema, given=given)
        for k, database in enumerate(suite.databases):
            taken = covered(suite.decisions, database, params)
            answers, rejected = _answers(manager, database, printed)
            counts["rejected"] += len(rejected)
            for i, answer in answers.items():
                branch, context = branches[i]
                run = branch in taken
                if answer == run:
                    counts["agree"] += 1
                    continue
                holds = evaluate_value(context, database, params) == 1
                whose = "generate" if answer == holds else _unfixed(context)
                counts[whose] += 1
                disagreements.append(
                    {
                        "by": whose,
                        "database": k,
                        "branch": f"{branch.decision.kind.value} {branch.outcome.value}",
                        "run": run,
                        "probe": printed[i][:2000],
                    }
                )
    return {
        "result": "checked",
        "databases": len(suite.databases),
        "branches": len(branches),
        "unprobed": unprobed,
        **counts,
        "disagreements": sorted(disagreements, key=lambda d: d["by"] != "printer")[:5],
    }


def _unfixed(context: Term) -> str:
    """What fixes `context`'s value apart from the rows: the order, for a `LIMIT` or a
    tie-break; the moment, for `now`; else nothing, and a disagreement is the printer's."""
    kinds = {type(node) for node in _nodes(context)}
    if kinds & {Limit, TieBreak}:
        return "order"
    if Now in kinds:
        return "moment"
    return "printer"


def _nodes(term: Term) -> set[Term]:
    """Every distinct node of `term`."""
    found: set[Term] = set()
    pending = [term]
    while pending:
        node = pending.pop()
        if node not in found:
            found.add(node)
            pending.extend(node.children)
    return found


def _answers(
    manager: DatabaseManager, database: Database, printed: dict[int, str]
) -> tuple[dict[int, bool], list[int]]:
    """Each probe's answer on `database`, loaded once for all of them; a probe the
    system rejects is left out, and the others asked again without it."""
    pending = dict(printed)
    rejected: list[int] = []
    while pending:
        order = list(pending)
        try:
            found = manager.run(database, [pending[i] for i in order])
        except Rejected as error:
            (i,) = [i for i in order if pending[i] == error.statement]
            rejected.append(i)
            del pending[i]
            continue
        return {i: _true(rows) for i, rows in zip(order, found, strict=True)}, rejected
    return {}, rejected


def _true(rows: list[tuple[object, ...]]) -> bool:
    """A probe's answer: its one value, never NULL (design/coverage.md §3.2)."""
    ((answer,),) = rows
    if answer is None:
        raise ValueError("a probe answered NULL")
    return bool(answer)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", choices=DATASETS)
    parser.add_argument("--connection", default="sqlite://")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    pairs = list(DATASETS[args.dataset]())
    if 0 < args.limit < len(pairs):
        step = len(pairs) / args.limit
        pairs = [pairs[int(i * step)] for i in range(args.limit)]
    jobs: dict[tuple[str, str], tuple[str, str, str, str]] = {}
    for pair in pairs:
        for side, sql in (("1", pair.q1), ("2", pair.q2)):
            jobs.setdefault(
                (sql, pair.schema),
                (f"{pair.key}-{side}", sql, pair.schema, pair.dialect),
            )
    out = args.out or Path(f"results/check-{args.dataset}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    totals: Counter[str] = Counter()
    results: Counter[str] = Counter()
    shown: list[str] = []
    with out.open("w") as file, ThreadPoolExecutor(args.workers) as pool:
        runs = {
            pool.submit(
                benchmark.limited,
                _checked,
                (sql, ddl, dialect, args.connection),
                args.seconds,
            ): key
            for key, sql, ddl, dialect in jobs.values()
        }
        for run in as_completed(runs):
            record = {"key": runs[run], **run.result()}
            file.write(json.dumps(record, default=str) + "\n")
            file.flush()
            results[record["result"]] += 1
            for name in WHOSE:
                totals[name] += record.get(name, 0)
            for d in record.get("disagreements", []):
                at = f"{record['key']} db{d['database']} {d['branch']}"
                shown.append(f"{d['by']}: {at}")
    print(f"queries: {dict(results)}")
    print(f"branch-database pairs: {dict(totals)}")
    for line in shown[:40]:
        print("  disagree:", line)
    print(f"in {out}")


if __name__ == "__main__":
    main()
