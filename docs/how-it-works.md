# How it works

ParSEval tells two queries apart by running them on small databases built to send
each query down every path it can take. It does not guess databases at random. It
reads each query as a term of an algebra, finds in that term every place where
evaluation can go more than one way, and builds rows that make it go each way.

```mermaid
flowchart LR
    sql["SQL query<br/>and schema"] --> term["U-semiring term"]
    term --> nf["normal form"]
    nf --> br["branches"]
    br --> gen["databases that<br/>cover the branches"]
    gen --> cmp{"rows differ?"}
    cmp -- yes --> neq["NEQ, with the<br/>database as INSERTs"]
    cmp -- "no, all searched" --> unk["UNKNOWN"]
```

This page follows one call from SQL to a counterexample. Two pages explain the steps
in detail.

- **[From SQL to the U-semiring](how-it-works/u-semiring.md)** gives the meaning of
  a query as a term, models each SQL operator, and shows why the algebra can prove
  two queries equivalent and where a proof stops.
- **[Branches and coverage](how-it-works/coverage.md)** introduces branches and
  coverage, and shows how ParSEval reads branches off the terms and builds
  databases that cover them.

## A running example

The pages share one schema, with the tables `emp` and `dept`. This call compares
two queries that differ only in `>` and `>=`.

```python
disprove(
    "SELECT dept FROM emp WHERE salary > 90",
    "SELECT dept FROM emp WHERE salary >= 90",
    """CREATE TABLE dept (id INT PRIMARY KEY, title TEXT);
       CREATE TABLE emp (id INT PRIMARY KEY, name TEXT, dept INT, salary INT);""",
    "postgres",
)
```

The queries differ only on an employee paid exactly 90. ParSEval finds that
employee without being told where to look.

## 1. SQL becomes a term

Each query is parsed with [sqlglot](https://github.com/tobymao/sqlglot) in its
dialect, its names are resolved against the schema, and it is translated into a
term of the **U-semiring**. A query's term is a function that takes a row `t` and
says how many times the query returns `t`.

```text
q1 = λt. Σ_e emp(e) · [e.salary > 90]  · [t ≡ (e.dept)]
q2 = λt. Σ_e emp(e) · [e.salary >= 90] · [t ≡ (e.dept)]
```

Read `q1` as follows. For each row `e` of `emp`, count its copies, keep them only
where `e.salary > 90` is true, and only where the output row `t` is `e`'s
department. Sums, products and brackets do the work of `FROM`, `WHERE` and
`SELECT`.

## 2. The term is normalized

Algebraic laws rewrite each term into a **normal form**, a sum of products with
subqueries inlined and conditions split into their atoms. Each law is a theorem of
the algebra, and each rule is tested against a reference evaluator. The normal form
gives every query the same shape, so every branch of it is found the same way.

## 3. Branches are read off the normal form

A **branch** is one way evaluation can go at one place in the term. `q1` has seven.

| Branch | What a database needs |
|---|---|
| query `productive` | a row the query returns |
| summand `positive` | a row its one summand contributes |
| condition `false` | an employee paid 90 or less |
| condition `unknown` | an employee whose salary is NULL |
| condition `threshold` | an employee paid exactly 89, 90 or 91, one branch each |

Each kind of operator has its own branches, such as a join matched and unmatched, a
group of one row or of several, an aggregate over no rows, or a `CASE` arm.

## 4. Databases are built to cover the branches

For each branch not yet covered, ParSEval writes down the condition a database must
meet to take it, solves that condition for rows, and runs the query on the result.
A **reference evaluator** decides what is covered, so coverage is measured, never
assumed. For `q1` the suite holds the empty database and this one, which covers all
seven branches.

```sql
INSERT INTO "public"."emp" ("id", "name", "dept", "salary") VALUES (2, 'a', 1, 91);
INSERT INTO "public"."emp" ("id", "name", "dept", "salary") VALUES (4, 'b', 3, 90);
INSERT INTO "public"."emp" ("id", "name", "dept", "salary") VALUES (6, 'c', 5, 89);
INSERT INTO "public"."emp" ("id", "name", "dept", "salary") VALUES (8, 'd', 7, NULL);
```

## 5. The two queries are compared

`disprove` builds a suite for each query, runs both queries on every database of
both suites, and looks for a difference in the rows they return. On the database
above, `q1` returns department 1 and `q2` returns departments 1 and 3. The
difference is reduced to the one row it needs, an employee paid 90.

```text
NEQ
INSERT INTO "public"."emp" ("id", "name", "dept", "salary") VALUES (1, 'a', 1, 90);
```

With a connection, the database is loaded into the system and both queries are run
there, so a `NEQ` is a difference the system itself shows.

## What this does and does not show

- **A `NEQ` is a fact.** It comes with a database on which the queries return
  different rows, checked by the evaluator and, with a connection, by the system.
- **No difference found is not a proof.** Covering every branch of both queries
  makes a difference likely to show, not certain. Two queries that compute different
  values on the same branches, such as `salary * 2` and `salary * 3`, can pass
  unnoticed.
