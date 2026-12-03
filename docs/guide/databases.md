# Generate test databases with `instantiate_db()`

```python
instantiate_db(sql, schema, dialect, connection=None, functions=()) -> GenerationResult
```

The function `instantiate_db()` builds a small suite of databases for one query,
chosen to cover the query's branches: each condition true, false and unknown, a join
matched and unmatched, a group of one row and of several, an aggregate over no rows,
and so on. It is called in three ways:

1. **`instantiate_db(sql, schema, dialect)`** generates the suite and reports what
   became of each branch.
2. **`instantiate_db(sql, schema, dialect, connection)`** also runs the query on each
   database in the system at `connection`, and returns its rows (see
   [On a database system](#on-a-database-system)).
3. **`instantiate_db(sql, schema, dialect, functions=fs)`** gives your own SQL
   functions their meanings (see [Your own dialects and functions](extending.md)).

The following shows an example of the first:

```python
from parseval import instantiate_db

ddl = "CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)"
suite = instantiate_db("SELECT name FROM users WHERE age > 25", ddl, "sqlite")

>>> len(suite.databases)
2
>>> print(suite.inserts[-1])
INSERT INTO "main"."users" ("id", "name", "age") VALUES (1, 'a', 26);
INSERT INTO "main"."users" ("id", "name", "age") VALUES (2, 'b', 25);
INSERT INTO "main"."users" ("id", "name", "age") VALUES (3, 'c', 24);
INSERT INTO "main"."users" ("id", "name", "age") VALUES (4, 'd', NULL);
```

The four rows put `age` above, at and below the constant 25, and leave it NULL, so the
condition `age > 25` is true, false and unknown.

## The result

A `GenerationResult` holds:

- **`databases`**: the suite, the empty database first, each as a dict from table
  name to rows.
- **`inserts`**: each database's `INSERT` statements.
- **`coverage`**: one `BranchStatus` per branch of the query.
- **`results`**: with a connection, the query's rows on each database, or the
  system's error message where it rejects the query there.

## Branches

Each `BranchStatus` names a branch by its `decision` (what in the query decides it)
and its `outcome`, and says what became of it in `status`:

```python
>>> for branch in suite.coverage:
...     print(branch.decision, branch.outcome, branch.status)
query productive covered
summand positive covered
condition false covered
condition unknown covered
condition threshold covered
...
```

| `decision` | What it is | Its outcomes |
|---|---|---|
| `query` | the query as a whole | `productive`: it returns rows |
| `summand` | one part of the query's rows, as an arm of a `UNION ALL` | `positive`: it contributes rows |
| `condition` | an atom of a condition | `true`, `false`, `unknown`; `threshold`: a value at or beside a constant it is compared with |
| `join` | an atom of a join condition | `unmatched`: a row the other side does not join; `unknown`: a pair compared on NULL |
| `squash`, `groups` | a `DISTINCT`, `GROUP BY` or `EXISTS` | `one`, `duplicate`: a group of one row or of several; `one`, `two`: one group or several |
| `negation` | a `NOT EXISTS` or `NOT IN` | `nonempty`: the subquery has a row |
| `difference` | an `EXCEPT` or `INTERSECT` | `greater`, `equal`, `less`: how often a row is on each side |
| `aggregate` | an aggregate | `empty`, `one`, `two`, `null`, `duplicate`: the rows it reads |
| `scalar subquery` | a scalar subquery | `empty`, `one` |
| `case` | a `CASE` | `arm`: each arm taken, and the default |
| `order`, `limit` | an `ORDER BY`, a `LIMIT` | `tie`: two rows tie on every key; `beyond`: more rows than the limit shows |

| `status` | Meaning |
|---|---|
| `covered` | a database of the suite covers it |
| `infeasible` | no database can cover it under the schema |
| `unproductive` | only a database on which the query returns no rows covers it |
| `undecided` | the solver could not tell |
| `missed` | it was targeted, and no database found covered it |
| `unreached` | it was never targeted |

## On a database system

With a `connection`, each database of the suite is loaded into the system and the
query is run there; `results` holds its rows on each. The suite is generated under
the system's clock, so a query that reads the current date is tested as the system
reads it.
