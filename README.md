# ParSEval

ParSEval generates minimal test database instances that exercise all execution branches of a SQL query's logical plan. It uses branch-coverage-driven symbolic reasoning, speculative data generation, and SMT solving (Z3) to produce databases that make queries return non-empty, distinguishing results.

Documentation: https://sfu-db.github.io/ParSEval/

## Quick start

```bash
uv sync
uv run pytest -m "not dataset"
uv pip install -e .
```

```python
from parseval import disprove

ddl = "CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)"
result = disprove(
    "SELECT name FROM users WHERE age > 25",
    "SELECT name FROM users WHERE age >= 25",
    ddl,
    "sqlite",
)
assert result.verdict == "NEQ"
print(result.proof.inserts)   # INSERT INTO "main"."users" ... VALUES (1, 'a', 25);
print(result.proof.results)   # each query's rows on it: ([], [('a',)])
```

`disprove(q1, q2, schema, dialect, connection=None, functions=())` gives a verdict:

- `NEQ`: a counterexample, in `result.proof`: its tables, its `INSERT` statements,
  and each query's rows on it.
- `UNKNOWN`: no counterexample was found, which is not a proof of equivalence, or
  a query uses SQL that ParSEval does not translate. `result.error` says which.
- `SYNTAX_ERROR`: a query does not parse, is not one statement, or names a table
  or column the schema lacks.

A final `ORDER BY` and `LIMIT` that both queries share is stripped before they are
compared. There are no time limits. A caller that needs one runs `disprove` in a
process it can stop.

## Generating databases

`instantiate_db` generates the databases for one query: a suite that covers its
branches, the empty database first, each with its `INSERT` statements, and what
became of each branch.

```python
from parseval import instantiate_db

suite = instantiate_db("SELECT name FROM users WHERE age > 25", ddl, "sqlite")
print(suite.inserts[-1])
for branch in suite.coverage:
    print(branch.decision, branch.outcome, branch.status)
# query productive covered
# summand positive covered
# condition false covered
# condition unknown covered
# ...
```

A branch is `covered`, `infeasible` (no database can cover it under the schema),
`unproductive`, `undecided` (the solver could not tell), `missed` or `unreached`.

## Measuring coverage on a database

`coverage` counts how many branches of a query an existing database covers, as it
is. Each branch is printed as a SQL probe, `SELECT EXISTS(...)`, and the database
system answers it, so the rows are never loaded into Python. The database is only
read.

```python
from parseval import coverage

found = coverage(
    "SELECT name FROM users WHERE age > 25", ddl, "sqlite", "sqlite:///users.db"
)
print(found.covered, "of", found.branches, "branches covered")
for branch in found.statuses:
    print(branch.decision, branch.outcome, branch.status, branch.probe)
```

A branch is `covered`, `not covered`, `unprobed` (no SQL states it, such as one that
reads `ROW_NUMBER`'s ties), or `rejected` (the system rejects its probe).

## Database systems

Dialects are `sqlite`, `postgres` and `mysql`. A `connection` is the URL of a
database system of the same dialect:

- `sqlite://` (in memory) or `sqlite:///path/to/file.db`
- `postgresql://user:password@host:5432/db`
- `mysql://user:password@host:3306/db`

With a connection, `disprove` loads each counterexample into the system and keeps it
only where the system gives the two queries different rows. It also reads the system's
clock for `CURRENT_DATE` and asks the system for the values of functions ParSEval
does not model. `instantiate_db` loads each database and runs the query there.
`coverage` needs a connection, and reads the database at it as it is.

## Schema input

The schema is a string of DDL statements in the given dialect. Three statement forms
are read:

- `CREATE TABLE` with explicit columns: types, `NOT NULL`, `CHECK`, and column or
  table `PRIMARY KEY`, `UNIQUE` and `FOREIGN KEY` constraints. `DEFAULT`,
  auto-increment, identity and comments are accepted and ignored.
- `ALTER TABLE ... ADD [CONSTRAINT name]` for keys, foreign keys and `CHECK`
  constraints on a table created earlier in the string.
- `CREATE FUNCTION`, for the signature of a function that is not `VOLATILE`. Its
  body is not read.

Any other statement raises `SchemaError`, and a schema the system rejects raises
`DDLError`. A caller can also give a function its meaning in Python:

```python
from parseval import UserFunction, disprove

double = UserFunction("double_it", ("INT",), "INT", lambda x: 2 * x)
result = disprove(
    "SELECT name FROM users WHERE double_it(age) > 50",
    "SELECT name FROM users WHERE age > 20",
    ddl,
    "postgres",
    functions=(double,),
)
assert result.verdict == "NEQ"   # a user aged 21 tells them apart
```

## What is new

- **An extended U-semiring IR.** We extend and implement the U-semiring IR: bags,
  squash, negation and difference, with aggregates, scalar subqueries, `CASE`,
  NULLs and three-valued logic, ordering, `LIMIT`, window functions and set
  operations, typed by the schema.
- **User-defined functions.** A caller gives a function its meaning in Python
  (`UserFunction`), so queries that call it are generated for and compared by what
  it computes. With a connection, the database system gives the values of a function
  no one defines.
- **Optimized dialect support.** SQLite, MySQL and PostgreSQL each read SQL as their
  system does, with each dialect's built-in functions, casts and rounding. SQLite
  keeps dates as text and compares by type affinity. MySQL has its own division,
  decimal precision and string comparison. Both read Booleans as integers, and text
  as a number or a date where their systems do.
- **Coverage on existing databases.** Branches printed as SQL probes, in any of the
  three dialects.
- **Centralized errors.** Every fault in the input raises one of a few defined
  errors, all subclasses of `ParsevalError`, each with a message that names the
  fault. `SchemaError` is a schema ParSEval cannot read, `DDLError` a schema the
  system rejects, `QueryError` a query that is no query, and `UnsupportedError` a
  query ParSEval does not translate. A caller catches `ParsevalError` to tell a fault
  in the input from a bug.
- **ParSEval EQ, coming soon.** Proving two queries equivalent, with an `EQ`
  verdict beside `NEQ`.

## Experimental results

The workflows **BIRD**, **LeetCode** and **PostgreSQL set** run the benchmarks on
GitHub Actions, each split into shards with its database system started beside it.
Open the repository's Actions tab, choose a workflow, and select its latest
successful run. The run's summary page shows the count of each verdict, and the
records of every pair are in the run's Artifacts. **CI** runs the linters, the type
checker and the tests.

## Citation

If you use ParSEval in your research, please cite:

```bibtex
@article{chen2025parseval,
  title={ParSEval: Plan-aware Test Database Generation for SQL Equivalence Evaluation},
  author={Chen, Chunyu and Miao, Zhengjie and Zhang, Yong and Wang, Jiannan},
  journal={Proceedings of the VLDB Endowment},
  volume={18},
  number={11},
  pages={4750--4762},
  year={2025},
  publisher={VLDB Endowment}
}

@article{chen2026parseval,
  title={ParSEval: Interactive Counterexample-Driven Evaluation for Text-to-SQL},
  author={Chen, Chunyu and Miao, Zhengjie and Zhang, Yong and Wang, Jiannan},
  journal={Proceedings of the VLDB Endowment},
  volume={19},
  number={12},
  pages={4846--4849},
  year={2026},
  publisher={VLDB Endowment}
}
```
