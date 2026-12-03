"""The LeetCode set in `example/mysql`: for each of 53 problems, pairs of MySQL
answers over the problem's schema (`leetcode.jsonlines`, one pair per line). The
pairs carry no label: given MySQL's connection, `disprove` decides a counterexample
by running both queries on it there (design/api.md §5, design/dialects.md §6).

    uv run python scripts/leetcode.py disprove [--limit 0] [--workers 4]
        [--seconds 30] [--shard K/N] [--connection "$PARSEVAL_MYSQL"]
    uv run python scripts/leetcode.py summary results/leetcode-*.jsonl
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import benchmark

ROOT = Path(__file__).parents[1] / "example" / "mysql"
DIALECT = "mysql"


@dataclass(frozen=True, slots=True)
class Pair:
    """Two answers to the problem `db`, the `id`-th pair of its answers."""

    db: str
    id: int
    first: str
    second: str

    @property
    def key(self) -> str:
        return f"{self.db}-{self.id}"


def _load() -> tuple[list[Pair], dict[str, str]]:
    pairs, ddls = [], {}
    for line in (ROOT / "leetcode.jsonlines").read_text().splitlines():
        row = json.loads(line)
        db = Path(row["benchmark"]).stem
        ddls[db] = row["schema"]
        first, second = row["pair"]
        pairs.append(Pair(db, row["index"], first, second))
    return pairs, ddls


PAIRS, DDLS = _load()


def ddl(db: str) -> str:
    """The `CREATE TABLE` statements of the problem `db`."""
    return DDLS[db]


def benchmark_pairs() -> list[benchmark.Pair]:
    """Each pair of answers to a problem, on MySQL."""
    return [benchmark.Pair(p.key, p.first, p.second, ddl(p.db), DIALECT) for p in PAIRS]


if __name__ == "__main__":
    parser, _ = benchmark.command_line("leetcode", benchmark_pairs, __doc__ or "")
    arguments = parser.parse_args()
    arguments.run(arguments)
