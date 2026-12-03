# Tell two queries apart with `disprove()`

```python
disprove(q1, q2, schema, dialect, connection=None, functions=()) -> RunResult
```

The function `disprove()` looks for a database on which `q1` and `q2` return
different rows. Both queries and the schema are read in `dialect`. It is called in
three ways:

1. **`disprove(q1, q2, schema, dialect)`** searches for a counterexample and judges
   it by ParSEval's own evaluation of the dialect.
2. **`disprove(q1, q2, schema, dialect, connection)`** also runs both queries on the
   database system at `connection`, which rejects a query it does not accept and
   decides each counterexample (see [Database systems](systems.md)).
3. **`disprove(q1, q2, schema, dialect, functions=fs)`** gives your own SQL functions
   their meanings (see [Your own dialects and functions](extending.md)).

The following shows an example of the first:

```python
from parseval import disprove

result = disprove(
    "SELECT name FROM users WHERE age > 25",
    "SELECT name FROM users WHERE age >= 25",
    "CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)",
    "sqlite",
)

>>> result.verdict
'NEQ'
>>> result.proof.tables
{'users': [(1, 'a', 25)]}
```

## Verdicts

A verdict is a plain string.

| Verdict | Meaning | `error` | `proof` |
|---|---|---|---|
| `NEQ` | A database on which the queries return different rows | — | the counterexample |
| `UNKNOWN` | No counterexample was found, or a query uses SQL that ParSEval does not translate | why, in words | the database, where one was found but not settled |
| `SYNTAX_ERROR` | A query does not parse, is not one statement, or names a table or column the schema lacks; with a connection, a query the system rejects on an empty database | the parser's or the system's message | — |

`UNKNOWN` is not a proof of equivalence. A proving verdict, `EQ`, is coming with
ParSEval EQ.

```python
from parseval import disprove

result = disprove(q1, q2, ddl, "postgres")
match result.verdict:
    case "NEQ":
        print(result.proof.inserts)
    case "UNKNOWN" | "SYNTAX_ERROR":
        print(result.error)
```

## The counterexample

`result.proof` is a `Counterexample`:

- **`tables`**: each table's rows, by the table's name as the schema writes it, a
  row listed once per copy.
- **`results`**: the rows each query returns on it, as a pair of lists.
- **`inserts`**: the database as `INSERT` statements in the schema's dialect, ready
  to load after the DDL.

```python
>>> result.proof.tables
{'users': [(1, 'a', 25)]}
>>> result.proof.results
([], [('a',)])
```

## What counts as a difference

- **Rows are compared as bags.** Two queries differ when they return different rows
  or the same rows a different number of times. Where both queries order their
  rows, the order counts too.
- **A shared `ORDER BY` and `LIMIT` is set aside.** Where both queries end in the
  same `ORDER BY`, `LIMIT` and `OFFSET`, they are compared without them, by the rows
  they rank.
- **Ties and unknown functions are not guessed.** Without a connection, a difference
  that depends on how ties in an `ORDER BY` are broken, or on the value of a function
  ParSEval does not model, is reported as `UNKNOWN` with the database in `proof`.
  With a connection, the system runs both queries on it and decides.

## Limits

- **No time limit.** `disprove` runs until it finds a counterexample or exhausts its
  search. To bound it, run it in a process you can stop.
- **Branches, not values.** The search targets the branches of each query:
  conditions, joins, groups, aggregates, `CASE`, orders and limits. Two queries that
  differ only in a value they compute, as `SELECT age * 2` against `SELECT age * 3`,
  may be reported `UNKNOWN`.
