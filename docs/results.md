# Results

ParSEval is measured on three benchmarks of query pairs. Each pair is checked by
`disprove`, and every counterexample is confirmed by the database system the queries
were written for.

| Benchmark | Pairs | System |
|---|---|---|
| **BIRD** | BIRD dev: each gold query against the query DAIL-SQL predicted for the same question | SQLite |
| **LeetCode** | 21,955 pairs of answers to 53 LeetCode database problems | MySQL 8.0 |
| **PostgreSQL set** | queries of TPC-H, TPC-DS, DSB, the Join Order Benchmark and Stack Overflow, each against an LLM's rewrite of it | PostgreSQL 14 |

The datasets ship in the repository's
[`example/`](https://github.com/sfu-db/ParSEval/tree/parseval-main/example) folder.

## Runs

Each benchmark runs as a GitHub Actions workflow, split into shards that run side by
side, with its database system started beside each shard:

- [BIRD](https://github.com/sfu-db/ParSEval/actions/workflows/bird.yml)
- [LeetCode](https://github.com/sfu-db/ParSEval/actions/workflows/leetcode.yml)
- [PostgreSQL set](https://github.com/sfu-db/ParSEval/actions/workflows/postgres.yml)

A run's summary page shows the count of each verdict and the seconds a pair takes,
and the records of every pair are in the run's Artifacts.

## Running a benchmark yourself

```bash
uv run python scripts/bird.py disprove --workers 8 --seconds 30
uv run python scripts/leetcode.py disprove --workers 8 \
  --connection mysql://root:mysql@127.0.0.1:3306/db
uv run python scripts/postgres.py disprove --workers 8 \
  --connection postgresql://postgres:postgres@127.0.0.1:5432/postgres
```

Each writes one JSON record per pair and a summary of the verdicts. `--limit N` takes
N pairs spread evenly over the dataset, and `--shard K/N` runs one shard of N.
