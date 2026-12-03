"""What the benchmarks share (design/api.md): one call in a process of its own, stopped
after a time limit (`limited`), so that one query that does not end holds up no
other; and a dataset's command line (`command_line`): `disprove` over its pairs, each
pair's verdict and seconds written as it ends, then the count of each verdict, and
`summary`, the count over the records of a run's shards. `bird.py`, `postgres.py` and
`leetcode.py` give their pairs; `suites.py` runs its queries by `limited`."""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing as mp
import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from queue import Empty
from typing import Any

from parseval import disprove

Record = dict[str, Any]
Commands = argparse._SubParsersAction  # the subcommands of a command line


# ---- a time limit -----------------------------------------------------------------


def limited(
    target: Callable[..., Record], args: tuple[Any, ...], seconds: float
) -> Record:
    """`target(*args)`'s record, run in a process of its own; `{"result":
    "timeout"}` when it runs past `seconds`, `{"result": "error"}` when the process
    ends without one; each with the seconds it took."""
    queue: mp.Queue = mp.Queue()
    start = time.monotonic()
    process = mp.Process(target=_put, args=(target, args, queue))
    process.start()
    # The record, read before joining: a child that put it waits for the reader.
    try:
        found = queue.get(timeout=seconds)
    except Empty:
        found = {"result": "timeout" if process.is_alive() else "error"}
    process.kill()
    process.join()
    return {**found, "seconds": round(time.monotonic() - start, 2)}


def _put(target: Callable[..., Record], args: tuple[Any, ...], queue: mp.Queue) -> None:
    queue.put(target(*args))


# ---- disprove over a dataset ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Pair:
    """Two queries over the DDL `schema`, read in `dialect`."""

    key: str
    q1: str
    q2: str
    schema: str
    dialect: str


def command_line(
    name: str, pairs: Callable[[], Sequence[Pair]], description: str
) -> tuple[argparse.ArgumentParser, Commands]:
    """The command line of the dataset `name`: `disprove` over its `pairs`, written
    to `results/<name>.jsonl` and summed up in `results/<name>.summary.md`, and
    `summary` of the records of a run's shards; a dataset adds its own commands to
    the subcommands it returns. A command runs by `args.run(args)`."""
    parser = argparse.ArgumentParser(
        description=description, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(required=True)
    run = commands.add_parser("disprove", help=f"disprove over {name}'s pairs")
    run.add_argument("--limit", type=int, default=0, help="pairs, evenly spread; 0 all")
    run.add_argument("--workers", type=int, default=4)
    run.add_argument("--seconds", type=float, default=30.0)
    run.add_argument(
        "--shard", default="0/1", help="K/N: the K-th of N shards of the pairs, from 0"
    )
    run.add_argument("--out", type=Path, default=Path(f"results/{name}.jsonl"))
    run.add_argument(
        "--connection",
        help="a database system's URL, which decides each counterexample (api.md §5)",
    )
    run.set_defaults(run=lambda args: _disproved_all(name, pairs(), args))
    shards = commands.add_parser("summary", help="count the verdicts of shards")
    shards.add_argument("paths", type=Path, nargs="+")
    shards.set_defaults(run=lambda args: print(summary(name, _read(args.paths))))
    return parser, commands


def _disproved_all(name: str, pairs: Sequence[Pair], args: argparse.Namespace) -> None:
    """Run `disprove` over `pairs` as `args` asks; write each pair's record to
    `args.out` as it ends, one line each, so a run stopped early keeps the pairs it
    ended; then the summary beside it."""
    chosen = list(pairs)
    if 0 < args.limit < len(chosen):
        step = len(chosen) / args.limit
        chosen = [chosen[int(i * step)] for i in range(args.limit)]
    shard, shards = (int(n) for n in args.shard.split("/"))
    chosen = chosen[shard::shards]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w") as out, ThreadPoolExecutor(args.workers) as pool:
        runs = {
            pool.submit(limited, _disproved, (p, args.connection), args.seconds): p
            for p in chosen
        }
        for run in as_completed(runs):
            record = {"key": runs[run].key, **run.result()}
            out.write(json.dumps(record) + "\n")
            out.flush()
    text = summary(name, _read([args.out]))
    args.out.with_suffix(".summary.md").write_text(text + "\n")
    print(text)


def _disproved(pair: Pair, connection: str | None) -> Record:
    result = disprove(pair.q1, pair.q2, pair.schema, pair.dialect, connection)
    return {"verdict": result.verdict, "error": (result.error or "")[:300]}


def _verdict(record: Record) -> str:
    """A pair's verdict (design/api.md §3); TIMEOUT or ERROR where its process gave
    none (`limited`)."""
    if "verdict" not in record:
        return str(record["result"]).upper()
    return str(record["verdict"])


def summary(name: str, records: dict[str, Record]) -> str:
    """The count of each verdict and the seconds of the pairs, as a Markdown table."""
    verdicts = Counter(_verdict(r) for r in records.values())
    seconds = sorted(r["seconds"] for r in records.values())
    lines = [
        f"### {name}: {len(records)} pairs",
        "",
        "| Verdict | Pairs |",
        "|---|---:|",
        *(f"| {v} | {n} |" for v, n in verdicts.most_common()),
        "",
    ]
    if seconds:
        lines.append(
            f"Seconds a pair: median {_rank(seconds, 0.5)}, "
            f"90th percentile {_rank(seconds, 0.9)}, "
            f"total {round(sum(seconds))}"
        )
    return "\n".join(lines)


def _rank(ordered: Sequence[float], p: float) -> float:
    """The `p` quantile of `ordered` by nearest rank: its `⌈p·n⌉`-th value."""
    return ordered[math.ceil(p * len(ordered)) - 1]


def _read(paths: Sequence[Path]) -> dict[str, Record]:
    """The records of the JSON Lines files `paths`, by pair."""
    records: dict[str, Record] = {}
    for path in paths:
        for line in path.read_text().splitlines():
            record = json.loads(line)
            records[record.pop("key")] = record
    return records
