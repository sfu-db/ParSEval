# Getting started

## Install

ParSEval needs Python 3.11 or later. Install a release from GitHub:

```bash
pip install https://github.com/sfu-db/ParSEval/releases/download/v1.1.0/parseval-1.1.0-py3-none-any.whl
```

or the latest source:

```bash
pip install "git+https://github.com/sfu-db/ParSEval@parseval-main"
```

To work on ParSEval itself, clone the repository and use [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/sfu-db/ParSEval
cd ParSEval
uv sync
uv run pytest -m "not dataset"
```

## Your first comparison

Give `disprove` two queries, the schema as DDL, and the dialect both are written in:

```python
from parseval import disprove

ddl = "CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)"
result = disprove(
    "SELECT name FROM users WHERE age > 25",
    "SELECT name FROM users WHERE age >= 25",
    ddl,
    "sqlite",
)
```

The queries differ for a user aged exactly 25, and ParSEval finds that database:

```python
>>> result.verdict
'NEQ'
>>> result.proof.tables
{'users': [(1, 'a', 25)]}
>>> result.proof.results     # each query's rows on it
([], [('a',)])
>>> print(result.proof.inserts)
INSERT INTO "main"."users" ("id", "name", "age") VALUES (1, 'a', 25);
```

When no database tells the queries apart, the verdict is `UNKNOWN`:

```python
>>> disprove(
...     "SELECT name FROM users WHERE age > 25",
...     "SELECT name FROM users WHERE 25 < age",
...     ddl,
...     "sqlite",
... )
RunResult(verdict='UNKNOWN', error='no counterexample found', proof=None)
```

`UNKNOWN` is not a proof that the queries are equivalent. See
[Checking two queries](guide/disprove.md) for every verdict.

## Next

- Check counterexamples on a real database system:
  [Database systems and dialects](guide/systems.md).
- Generate test databases for one query: [Generating databases](guide/databases.md).
- Measure how much of a query an existing database exercises:
  [Coverage on a database](guide/coverage.md).
