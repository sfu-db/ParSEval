# Measure coverage with `coverage()`

```python
coverage(sql, schema, dialect, connection, functions=()) -> CoverageResult
```

The function `coverage()` measures how thoroughly a database you already have tests a
query. It lists the query's **branches**, every way its evaluation can go, and asks
the database's own system which of them the data exercises. The database is only
read. It is called in two ways:

1. **`coverage(sql, schema, dialect, connection)`** measures the database at
   `connection` (see [A first measurement](#a-first-measurement)).
2. **`coverage(sql, schema, dialect, connection, functions=fs)`** gives your own SQL
   functions their meanings (see [Your own dialects and functions](extending.md)).

## Why measure coverage

A query is usually tested by running it on a database and checking its rows. That
test is only as good as the database, and three pain points recur.

- **A test passes on a database that cannot fail it.** Text-to-SQL benchmarks
  judge a predicted query by whether it returns the same rows as the reference on
  one database, and SQL unit tests compare a query's rows with expected ones. Both
  catch only the mistakes the data exercises. On the database below,
  `salary > 90` and `salary >= 90` return the same rows, so a query written with
  the wrong operator passes.
- **Size is not coverage.** A large sample of production data exercises the common
  paths many times and the edge cases never. A NULL in a compared column, a value
  at a boundary, a group of one row, a department without employees and an
  aggregate over no rows are where queries differ, and where real data is thin.
- **Fixtures go stale.** A hand-written fixture was built for one version of a
  query. After the query changes, nobody knows what the fixture still tests.

Coverage replaces "do I trust this database?" with a list of what it tests and what
it does not. Each gap comes with the SQL that describes the rows that would fill it.

## Why it is hard

Code coverage tools count lines and `if` statements. A query has neither, and
measuring it raises problems of its own.

- **A query's branches are in its semantics, not its syntax.** A condition can be
  TRUE, FALSE or UNKNOWN; a join row can find no match; a group can have one row or
  several; an aggregate can read nothing; rows can tie under `ORDER BY`. None of
  these is visible in the SQL text, and criteria that read the text miss most of
  them.
- **A branch is a property of several rows.** A row that fails a `WHERE` is one row.
  An unmatched join, a group of two rows, a duplicate, an empty aggregate and a tie
  are relations between rows, so no check of one row at a time finds them.
- **A branch counts only where the query reaches it.** A NULL salary exercises
  `salary > 90` only in a row the query reads that far, one that passes the joins
  before it and belongs to a group the query keeps.
- **The data lives in a system.** A production database is too large to copy into a
  test tool, may not be copied at all, and must not be written to.
- **Each system reads its data its own way.** Types, NULL comparisons, string
  comparison and dates differ between SQLite, PostgreSQL and MySQL. A measure that
  evaluates the rows by other rules can be wrong about what the system does.

## How ParSEval measures it

```mermaid
flowchart LR
    q["query and schema"] --> br["branches and<br/>their contexts"]
    br --> pr["one probe per branch<br/>SELECT EXISTS(...)"]
    pr --> sys[("the database's<br/>own system")]
    sys --> ans["one true or false<br/>per branch"]
    ans --> rep["CoverageResult"]
```

1. **Branches from the query's meaning.** The query is translated into an algebra
   in which every branch is a term, as
   [Branches and coverage](../how-it-works/coverage.md) explains. Each branch has a
   **context**, the condition a database must meet for the query to take it. The
   context includes the path to the branch, so a branch the query never reaches is
   not counted.
2. **One probe per branch.** Each context is printed as one SQL query, a **probe**,
   of the form `SELECT EXISTS(...)`, in the database's own dialect. The inner query
   binds every row the branch needs, the two rows of a duplicate or the row a join
   leaves unmatched, so a branch over several rows is one query.
3. **The system answers.** Every probe runs on one connection, in a read-only
   transaction, and a SQLite file is opened read only. The system's planner and
   indexes do the work, the answer follows the system's own semantics, and one
   Boolean per branch is all that leaves the database.

The probes are built to be cheap and trustworthy.

- **`EXISTS` stops at the first witness.** The system does not build or send the
  rows a branch matches, only whether one exists.
- **Shared parts are written once.** A part of the query that many branches read is
  a `WITH` clause, and an aggregate the query correlates with each group is
  computed once for all groups, as a database's optimizer would unnest it.
- **A probe answers as ParSEval's evaluator does.** ParSEval's tests check, on SQLite
  files, that each probe is true exactly where ParSEval's own evaluation of the
  query on the same rows takes the branch.
- **No guessing.** A branch whose meaning the dialect cannot state in SQL is
  `unprobed`, and a probe the system rejects is `rejected` with its message. Neither
  is ever reported as `not covered`.

## A first measurement

The examples use the database of [How it works](../how-it-works.md), in a SQLite
file `emp.db`.

```python
import sqlite3

DDL = """CREATE TABLE dept (id INT PRIMARY KEY, title TEXT);
CREATE TABLE emp (id INT PRIMARY KEY, name TEXT, dept INT, salary INT);"""

with sqlite3.connect("emp.db") as db:
    db.executescript(DDL + """
        INSERT INTO dept VALUES (10, 'sales'), (30, 'hr');
        INSERT INTO emp VALUES (1, 'ann', 10, 100), (2, 'bob', 10, 200),
                               (3, 'cy', 20, 50), (4, 'dee', NULL, 80);""")
```

Measure the query from the first section.

```python
from parseval import coverage

found = coverage("SELECT dept FROM emp WHERE salary > 90", DDL, "sqlite",
                 "sqlite:///emp.db")

>>> print(found.covered, "of", found.branches, "branches covered")
3 of 7 branches covered
>>> for branch in found.statuses:
...     print(branch.decision, branch.outcome, branch.status)
query productive covered
summand positive covered
condition false covered
condition unknown not covered
condition threshold not covered
condition threshold not covered
condition threshold not covered
```

| Branch | Status | Why |
|---|---|---|
| query `productive` | covered | `ann` and `bob` are paid more than 90 |
| summand `positive` | covered | the same rows |
| condition `false` | covered | `cy` and `dee` are paid 90 or less |
| condition `unknown` | not covered | no salary is NULL |
| condition `threshold`, 90 | not covered | nobody is paid exactly 90 |
| condition `threshold`, 89 | not covered | nobody is paid exactly 89 |
| condition `threshold`, 91 | not covered | nobody is paid exactly 91 |

The thresholds are the gap that matters here. They put a salary at and beside the
constant 90, which is exactly where `> 90` and `>= 90` part ways.

## Reading the report

A `CoverageResult` counts the branches and lists each one.

| Field | Meaning |
|---|---|
| `branches` | every branch of the query, the productive one included |
| `covered` | those whose probe the system answered true |
| `unprobed` | those with no SQL in the dialect |
| `rejected` | those whose probe the system rejected |
| `statuses` | one `BranchCoverage` per branch, the productive one first |

Each `BranchCoverage` names the branch by its `decision` and `outcome`, the names of
the [branch table](databases.md#branches), and gives its `status`, its `probe` and,
where it has one, an `error`.

| `status` | Meaning |
|---|---|
| `covered` | the database covers the branch |
| `not covered` | it does not |
| `unprobed` | no SQL states the branch, as one that reads how `ROW_NUMBER` numbers tied rows; `error` says why |
| `rejected` | the system rejects the probe, as a function it lacks; `error` holds its message |

This lists the gaps with the SQL that describes them.

```python
>>> for branch in found.statuses:
...     if branch.status == "not covered":
...         print(branch.outcome, branch.probe)
unknown SELECT EXISTS(SELECT 1 FROM "main"."emp" AS x3 WHERE (90 < "x3"."salary") IS NULL)
threshold SELECT EXISTS(SELECT 1 FROM "main"."emp" AS x4 WHERE "x4"."salary" = 90)
threshold SELECT EXISTS(SELECT 1 FROM "main"."emp" AS x5 WHERE "x5"."salary" = 89)
threshold SELECT EXISTS(SELECT 1 FROM "main"."emp" AS x6 WHERE "x6"."salary" = 91)
```

Each probe is plain SQL in the database's dialect, so you can run it yourself, or
turn its `EXISTS` into a `SELECT` to see the rows that cover a covered branch.

A share of coverage is best taken over the branches that were measured,
`covered / (branches - unprobed - rejected)`, and read beside the infeasible
branches below.

## A larger query

A grouped join has far more branches.

```python
sql = """SELECT d.title, COUNT(*) FROM emp e JOIN dept d ON e.dept = d.id
         WHERE e.salary > 90 GROUP BY d.title HAVING COUNT(*) > 1"""
found = coverage(sql, DDL, "sqlite", "sqlite:///emp.db")

>>> print(found.covered, "of", found.branches)
7 of 21
```

| Decision | Covered | What the database lacks |
|---|---|---|
| query, summands | 4 of 4 | nothing, as `sales` has two employees paid over 90 |
| conditions | 1 of 10 | a group that fails `HAVING`, a group of one; in a kept group, a salary of 90 or less, a NULL, a value near 90 |
| join | 1 of 2 | an employee paid over 90 in no listed department |
| `squash`, the groups | 0 of 2 | a group built from one row; one built from two departments with the same title |
| aggregate | 1 of 3 | a `COUNT` over no rows, over one row |

The table shows the third challenge at work. `dee`'s salary is not NULL, and even a
NULL salary in `hr` would not help, since no group of `hr` passes `HAVING`, so the
condition is never reached there.

## Closing the gaps

There are two ways to fill a gap.

**By hand, from the probes.** Each probe describes the rows a branch needs. Adding
four employees, paid 90, 89 and 91 and one with a NULL salary,

```sql
INSERT INTO emp VALUES (5, 'eve', 10, 90), (6, 'fay', 10, 89),
                       (7, 'gus', 20, 91), (8, 'hal', 30, NULL);
```

covers all 7 branches of the first query, and takes the grouped query from 7 to 11
of 21. `hal`'s NULL salary is in `hr`, where the grouped query never reaches its
condition, so it does not count there.

**By generation.** [`instantiate_db`](databases.md) builds a suite for the query
from its branches, and decides which branches no database can cover. For the
grouped query, it covers 17 branches and proves 4 **infeasible**.

| Branch | Why no database covers it |
|---|---|
| `HAVING` count equal to 0 | a group has at least one row |
| a group built from one row | `HAVING COUNT(*) > 1` keeps only groups of two or more |
| `COUNT` over no rows | the same |
| `COUNT` over one row | the same |

So the measures compare as follows.

| Database | `salary > 90` | the grouped query |
|---|---|---|
| `emp.db` | 3 of 7 | 7 of 21 |
| `emp.db` and four rows | 7 of 7 | 11 of 21 |
| the suite of `instantiate_db` | 7 of 7 | 17 of 21, 4 infeasible |

## Connections and schemas

- **The connection** is the URL of the database, as in
  [Database systems and dialects](systems.md#connections), such as `sqlite:///path/to/file.db`,
  `postgresql://user:password@host:5432/db` or `mysql://user:password@host:3306/db`.
- **The schema** is DDL that describes the database's tables, with their names and
  columns as the database has them. Keys, `NOT NULL` and `CHECK` constraints in it
  are taken as true of the data.
- **The dialect** is the system's, so the query and the probes mean what the system
  computes.
- **`functions`** gives meanings to your own SQL functions, as in
  [Your own dialects and functions](extending.md#functions-of-your-own).

## What coverage does not tell you

- **Which gaps can be filled.** `coverage` reports an infeasible branch as
  `not covered`, since only the data is asked. `instantiate_db` tells the two
  apart.
- **That the query is right.** A database that covers every branch makes a wrong
  query likely to show, not certain to. Two queries that compute different values
  on the same branches, as `salary * 2` and `salary * 3`, need data that tells the
  values apart, not more branches.
- **Anything beyond the data as it is now.** The measure is of the database at the
  moment of the call.

## Errors

A schema ParSEval cannot read raises `SchemaError`, a query that is no query
`QueryError`, and one that uses SQL ParSEval does not translate `UnsupportedError`.
A branch that cannot be probed, or whose probe the system rejects, does not raise.
It is counted as `unprobed` or `rejected`, and the other branches are measured. See
[Errors](errors.md).
