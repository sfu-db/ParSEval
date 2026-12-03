"""The PostgreSQL set in `example/postgres`: query pairs of benchmark queries
(DSB, TPC-DS, TPC-H, JOB, Stack Overflow) and their LLM rewrites, labelled `equiv`
when both returned the same result on PostgreSQL 16, with the schemas they run on.
`tests/sql/test_postgres_set.py` translates it.

    uv run python scripts/postgres.py disprove [--limit 0] [--workers 4]
        [--seconds 30] [--shard K/N] [--connection "$PARSEVAL_POSTGRES"]
    uv run python scripts/postgres.py summary results/postgres-*.jsonl
    uv run python scripts/postgres.py terms

`terms` writes each row's SQL and pretty-printed IR terms, as translated and in
sum-product normal form, or the translation's error, to one folder per row of
`example/postgres/<pairs>.terms/`.
"""

from __future__ import annotations

import csv
import json
import shutil
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import benchmark

from parseval.ir.facts import Facts
from parseval.ir.printer import pretty
from parseval.ir.specs import Schema
from parseval.ir.terms import Term
from parseval.normalize.strategy import spnf
from parseval.sql import QueryError, UnsupportedError, read_schema, translate

ROOT = Path(__file__).parents[1] / "example" / "postgres"
PAIRS_FILE = ROOT / "GPT-5.4 (1).csv"
TERMS = ROOT / f"{PAIRS_FILE.stem}.terms"
DIALECT = "postgres"
# DDL files of each database: the tables, then (when present) the `_ri` file with
# their keys and foreign keys.
DDL_FILES = {
    "dsb": ("dsb.sql", "dsb_ri.sql"),
    "imdb_job": ("imdb_job.sql",),
    "so": ("so.sql",),
    "tpcds": ("tpcds.sql", "tpcds_ri.sql"),
    "tpch": ("dss.sql", "dss_ri.sql"),
}
SIDES = ("original", "rewritten")


@dataclass(frozen=True, slots=True)
class Case:
    db: str
    id: str
    side: str
    sql: str

    @property
    def key(self) -> str:
        return f"{self.db}-{self.id}-{self.side}"


@dataclass(frozen=True, slots=True)
class Pair:
    db: str
    id: str
    original: Case
    rewritten: Case
    equiv: bool

    @property
    def cases(self) -> tuple[Case, Case]:
        return self.original, self.rewritten


def _pair(row: dict[str, str]) -> Pair:
    original, rewritten = (
        Case(row["db_id"], row["val_id"], side, row[f"{side}_sql"]) for side in SIDES
    )
    return Pair(
        row["db_id"], row["val_id"], original, rewritten, row["equiv"] == "True"
    )


def _pairs() -> list[Pair]:
    with PAIRS_FILE.open(newline="") as file:
        return [_pair(row) for row in csv.DictReader(file)]


PAIRS = _pairs()
CASES = [case for pair in PAIRS for case in pair.cases]


def ddl(db: str) -> str:
    return "\n".join((ROOT / "schema" / name).read_text() for name in DDL_FILES[db])


@cache
def schema(db: str) -> Schema:
    """The tables of `db`, with their keys and foreign keys."""
    return read_schema(ddl(db), DIALECT)


def translation(case: Case) -> Term | Exception:
    """The term of `case`, or the error translating it."""
    return translated(case.sql, case.db)


@cache
def translated(sql: str, db: str) -> Term | Exception:
    """The term of `sql` on `db`, or the error of a query parseval does not
    translate; any other exception is a bug, and propagates."""
    try:
        return translate(sql, schema(db))
    except (QueryError, UnsupportedError) as error:
        return error


# ---- terms ---------------------------------------------------------------------------


def terms(root: Path = TERMS) -> None:
    """Write each row to `root/<db>-<id>/`: `row.json` with its label, and per side
    the SQL (`.sql`) and the pretty-printed term (`.ir`), its `spnf` result
    (`.spnf.ir`), or the error (`.error`)."""
    shutil.rmtree(root, ignore_errors=True)
    for pair in PAIRS:
        folder = root / f"{pair.db}-{pair.id}"
        folder.mkdir(parents=True)
        label = {"db_id": pair.db, "val_id": pair.id, "equiv": pair.equiv}
        (folder / "row.json").write_text(json.dumps(label, indent=2) + "\n")
        for case in pair.cases:
            (folder / f"{case.side}.sql").write_text(case.sql.rstrip() + "\n")
            result = translation(case)
            if isinstance(result, UnsupportedError):
                text = f"UnsupportedError ({result.feature.name}): {result.detail}"
                (folder / f"{case.side}.error").write_text(text + "\n")
            elif isinstance(result, Exception):
                text = f"{type(result).__name__}: {result}"
                (folder / f"{case.side}.error").write_text(text + "\n")
            else:
                (folder / f"{case.side}.ir").write_text(pretty(result) + "\n")
                normal = spnf(result, Facts(schema(case.db)))
                (folder / f"{case.side}.spnf.ir").write_text(pretty(normal) + "\n")
    print(f"wrote {len(PAIRS)} rows to {root}")


# ---- the command line -----------------------------------------------------------------


def benchmark_pairs() -> list[benchmark.Pair]:
    """Each query against its rewrite, on PostgreSQL."""
    return [
        benchmark.Pair(
            f"{p.db}-{p.id}", p.original.sql, p.rewritten.sql, ddl(p.db), DIALECT
        )
        for p in PAIRS
    ]


def main() -> None:
    parser, commands = benchmark.command_line(
        "postgres", benchmark_pairs, __doc__ or ""
    )
    dumped = commands.add_parser("terms", help="write each row's IR terms")
    dumped.set_defaults(run=lambda args: terms())
    arguments = parser.parse_args()
    arguments.run(arguments)


if __name__ == "__main__":
    main()
