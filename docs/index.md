# ![ParSEval](assets/wordmark-light.svg#only-light){ width="240" } ![ParSEval](assets/wordmark-dark.svg#only-dark){ width="240" }

ParSEval generates minimal test database instances that exercise all execution
branches of a SQL query's logical plan. It uses branch-coverage-driven symbolic
reasoning, speculative data generation, and SMT solving (Z3) to produce databases that
make queries return non-empty, distinguishing results.

```python
from parseval import disprove

result = disprove(
    "SELECT name FROM users WHERE age > 25",
    "SELECT name FROM users WHERE age >= 25",
    "CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)",
    "sqlite",
)
print(result.verdict)         # NEQ
print(result.proof.inserts)   # INSERT INTO "main"."users" ... VALUES (1, 'a', 25);
```

## What you can do with it

- **Tell two queries apart.** [`disprove`](guide/disprove.md) searches for a database
  on which two queries return different rows, and gives it back as `INSERT`
  statements.
- **Generate test databases.** [`instantiate_db`](guide/databases.md) builds a small
  suite of databases that covers the branches of one query.
- **Measure coverage.** [`coverage`](guide/coverage.md) reports how many branches of a
  query an existing database covers, by asking the database system itself.

Queries and schemas are read in SQLite, PostgreSQL or MySQL, and a counterexample
can be checked on a live database system of the same dialect.

## Get started

```bash
pip install https://github.com/sfu-db/ParSEval/releases/download/v1.1.0/parseval-1.1.0-py3-none-any.whl
```

Then follow [Getting started](getting-started.md). The papers behind ParSEval are
listed under [Publications](publications.md).
