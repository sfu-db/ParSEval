# Branches and coverage

[From SQL to the U-semiring](u-semiring.md) ended with two queries that a proof
could not relate, and a database that told them apart. ParSEval finds such
databases. It does not guess them at random. It reads each query's term, lists
every way the query's evaluation can go, and builds databases that make it go each
way. This page explains the two ideas behind that, branches and coverage, and how
ParSEval puts them to work.

The page continues the running example, with the tables `emp` and `dept`, and the
running query `SELECT dept FROM emp WHERE salary > 90`. Every result shown was
produced by ParSEval.

## 1. Branches and coverage

### 1.1 In software testing

A program **branches** wherever its control can go more than one way, as each `if`
has a true and a false branch. A test suite **covers** a branch when some test
takes it, and **branch coverage** is the share of branches the suite covers. A bug
hidden behind a branch no test takes is never seen, so coverage measures how much of
a program a suite has actually exercised.

Conditions refine this. In `if a > 1 and b < 5`, covering the true and false
branches does not show that each part matters. **Condition coverage** asks for each
atomic condition true and false, and **MC/DC** asks for each to be shown to decide
the outcome on its own, with the other held fixed.

### 1.2 In a query

A query has no `if`, but its evaluation still branches. A row passes a `WHERE`
condition or does not, or the condition is UNKNOWN on a NULL; a row of a join finds
a match or none; a group has one row or several; an aggregate reads no rows; a
`CASE` takes one arm or another. Each of these is a **branch** of the query, and a
database **covers** a branch when evaluating the query on it takes that branch.

Testing SQL by coverage has a history. SQLFpc (Tuya, Suárez-Cabal and de la Riva,
2010) brought MC/DC to SQL conditions, with NULLs; ParSEval (Chen, Miao, Zhang and
Wang, PVLDB 2025) defines coverage over every operator of a query plan.

### 1.3 The running query's branches

`SELECT dept FROM emp WHERE salary > 90` has seven branches.

| Branch | What a database needs |
|---|---|
| query `productive` | a row the query returns |
| summand `positive` | a row the summand contributes; the query has one summand |
| condition `false` | an employee paid 90 or less |
| condition `unknown` | an employee whose salary is NULL |
| condition `threshold` | an employee paid exactly 89 |
| condition `threshold` | an employee paid exactly 90 |
| condition `threshold` | an employee paid exactly 91 |

The **thresholds** put a value at and beside each constant a condition compares
with. They are there to catch off-by-one mistakes, which are among the most common
differences between two queries.

### 1.4 Why coverage matters

The running database covers three of the seven branches.

| Branch | Covered by the running database |
|---|---|
| query `productive` | yes, ann and bob |
| summand `positive` | yes |
| condition `false` | yes, cy and dee |
| condition `unknown` | no, as no salary is NULL |
| condition `threshold` 89, 90, 91 | no, as no salary is near 90 |

Now compare the running query with `SELECT dept FROM emp WHERE salary >= 90`. On
the running database, both return `(10)` twice. The two queries differ only on an
employee paid exactly 90, which is the uncovered threshold branch. A database that
covers it tells them apart at once. That is the idea of the whole approach. A
difference between two queries hides behind some branch, so databases that cover
every branch are the ones most likely to show it.

## 2. How ParSEval translates SQL to branches

The U-semiring gives the meaning of a query. ParSEval goes from a query's SQL to its
branches in three parts. It translates the SQL into a term, rewrites the term into a
normal form, and judges every database with a reference evaluator. §3 then reads
the branches off the normal form.

### 2.1 Translation

Each query is parsed by [sqlglot](https://github.com/tobymao/sqlglot) in its
dialect, and its names are resolved against the schema, with `*` expanded, every column
qualified, `USING` written as `ON`. Spellings that mean the same thing are then
written one way, so each construct is handled once. `JOIN … ON p` and
`FROM a, b WHERE p` give the same term, and `BETWEEN`, `IN (list)`, `COALESCE` and
`NULLIF` become comparisons and `CASE`.

A `SELECT` is translated in SQL's logical order.

```text
FROM → WHERE → GROUP BY → HAVING → windows → SELECT → DISTINCT → ORDER BY → LIMIT
```

Each stage is built once and later stages refer to it, and CTEs, derived tables and
views are inlined where they are used. The terms follow the
[operators](u-semiring.md#6-sqls-operators) of the U-semiring, with the
dialect's meanings.

- **Implicit conversions are made explicit.** Where the dialect converts a value,
  the term has a cast. A string literal beside a typed value is read as that type,
  so `d = '2024-01-31'` compares `d` with a date, not a string.
- **Arithmetic and casts follow the dialect.** Integer division, rounding in a cast
  and division by zero are what the dialect's system computes. See
  [Database systems and dialects](../guide/systems.md).
- **Dates and times** are shifted, truncated and compared with the dialect's rules;
  `NOW()` and `CURRENT_DATE` are one moment shared by both queries.
- **`LIKE`, `SUBSTR` and date formatting** have exact meanings, so ParSEval can aim
  values at them, such as a string that matches a pattern or one that does not.
- **Other functions** are evaluated by their meaning in the dialect where ParSEval
  has one, by your own definition for a function you declare (see
  [Your own dialects and functions](../guide/extending.md)), and are otherwise uninterpreted.
- **What is not translated raises `UnsupportedError`**, and `disprove` reports
  `UNKNOWN` rather than guessing. Among them are recursive CTEs, `LATERAL`, volatile functions such
  as `RANDOM()`, `FETCH … WITH TIES`, and some window frames. See
  [Errors](../guide/errors.md).

### 2.2 A normal form

ParSEval orients the laws of [§7.2](u-semiring.md#72-the-laws) into rewrite rules
and applies them until none applies, which gives each query the sum-of-products
shape of [§7.5](u-semiring.md#75-normal-forms). Every rule instantiates a law, and
every rule is tested against the evaluator below, so normalizing never changes what
a query means. ParSEval uses the normal form to find branches. Every query has the
same shape, so every branch is found the same way.

??? example "The running query, as ParSEval prints it"

    ParSEval numbers bound variables `x0, x1, …` by depth and columns by position, so
    `x1.2` is `dept` and `x1.3` is `salary`. The translation applies the stage of
    `FROM` and `WHERE`; the normal form flattens it, as
    [§7.3](u-semiring.md#73-flattening-a-derived-table) does by hand.

    ```text
    translated:
    λx0. Σx1.
      (λx2. Σx3. public.emp(x3) · [x3.3 > 90] · [x2 ≡ (x3.0, x3.1, x3.2, x3.3)])(x1)
      · [x0 ≡ (x1.2)]

    normal form:
    λx0. Σx1. [90 < x1.3] · [x0 ≡ (x1.2)] · public.emp(x1)
    ```

### 2.3 A reference evaluator

The **reference evaluator** computes a term on a database, as
[§4](u-semiring.md#4-evaluating-a-term) does by hand. It decides everything that
counts, which branches a database covers and whether two queries differ on it.
Solvers and heuristics only propose rows; the evaluator judges them.

## 3. Decisions come from the terms

In the normal form, every place where evaluation can go more than one way is a
**decision**, and each of its outcomes is a branch. The running query has one
condition, `[e.salary > 90]`.

```mermaid
flowchart LR
    q["λt. Σ_e emp(e) · [e.salary > 90] · [t ≡ (e.dept)]"] --> d{"[e.salary > 90]"}
    d -- false --> b2["salary ≤ 90"]
    d -- unknown --> b3["salary NULL"]
    d -- threshold --> b4["salary 89, 90 or 91"]
    q --> p["productive, some e passes"]
```

Each kind of term decides something, so each SQL operator has its own branches. The
decision is a property of the term, not of the SQL text. A `LEFT JOIN`, a
`NOT EXISTS` and a `NOT IN` all contain `UNot(B)` and share its branches.

| Term | SQL behind it | Branches |
|---|---|---|
| the whole query | the query | `productive`, it returns a row |
| a summand `Σ_x …` | an arm of a `UNION ALL`, the padded arm of an outer join | `positive`, it contributes a row |
| a condition `[φ]` | `WHERE`, `ON`, `HAVING` | each atom `true`, `false` and `unknown`; a value at and beside each constant it is compared with |
| a join atom between two tables | a join's condition | a row of either side `unmatched`; a pair `unknown` on it |
| `‖B‖` | `DISTINCT`, `GROUP BY`, `EXISTS` | a group of `one` row and a `duplicate`; `one` group and `two` |
| `UNot(B)` | `NOT EXISTS`, `NOT IN`, an outer join's padding | `B` `nonempty` |
| `B₁ ∸ B₂`, `min(B₁, B₂)` | `EXCEPT`, `INTERSECT` | a row more often on one side, as often on both, less often |
| an aggregate over `B` | `COUNT`, `SUM`, … | `B` `empty`, with `one` row, `two`, a `null` value, a `duplicate` value |
| `Scalar(B)` | a scalar subquery | `B` `empty`, with `one` row |
| `CASE` | `CASE`, `COALESCE`, `NULLIF` | each arm taken, and the default |
| `OrderBy`, `Limit` | `ORDER BY`, `LIMIT` | two rows that `tie` on every key; more rows than the limit shows, `beyond` it |

These are the `decision` and `outcome` names that
[`instantiate_db`](../guide/databases.md#branches) reports.

- **Atoms, not whole conditions.** In `WHERE a > 1 AND b < 5`, each atom gets its
  three outcomes where it decides the condition. `a > 1` is made false while `b < 5`
  is true, so the row is filtered for that reason alone. This is MC/DC, extended to
  three values.
- **One context, one branch.** Where a condition is the only one of its summand, its
  `true` outcome asks for the same rows as the summand's `positive` branch, so the
  running query lists it once.
- **Duplicates differ in every key.** A group of two rows is made of two rows that
  differ in every key they do not share by the query. Such a group tells `GROUP BY a`
  from `GROUP BY a, b` for every column `b` at once.
- **One decision per term.** Terms are shared, so a CTE read twice is one set of
  decisions, not two.

## 4. Covering a branch

A branch's **context** is the condition on a database under which the query takes
it. It asks the factors around the decision to be positive, and the decision to
take that outcome. Each
context is itself a term, and ParSEval prints it back as SQL, a **probe** that asks
whether a database holds such rows. For the running query, with the probes written
without ParSEval's quoting and aliases.

| Branch | Context | Probe |
|---|---|---|
| condition `false` | `‖Σ_t Σ_e emp(e) · [t ≡ (e.dept)] · [NOT (e.salary > 90)]‖` | `SELECT EXISTS(SELECT 1 FROM emp WHERE NOT (90 < salary))` |
| condition `unknown` | `‖Σ_t Σ_e emp(e) · [t ≡ (e.dept)] · [(e.salary > 90) IS NULL]‖` | `SELECT EXISTS(SELECT 1 FROM emp WHERE (90 < salary) IS NULL)` |
| condition `threshold` | `‖Σ_t Σ_e emp(e) · [t ≡ (e.dept)] · [e.salary = 90]‖` | `SELECT EXISTS(SELECT 1 FROM emp WHERE salary = 90)` |

A branch is **covered** by a database when the evaluator, running the query on it,
takes the branch. A branch counts only where the query reaches it. In
`R JOIN S ON … WHERE R.a > 30`, a row of `R` that joins nothing never meets
`R.a > 30`, so it covers none of that condition's branches.

## 5. Building a suite

`instantiate_db` grows a **suite** of databases, starting from the empty one, and
takes the branches not yet covered one at a time.

```mermaid
flowchart TD
    start["the empty database"] --> pick{"a branch<br/>not yet covered?"}
    pick -- none left --> done["the suite"]
    pick -- yes --> feas{"possible under<br/>the schema?"}
    feas -- "no, proved" --> inf["infeasible"] --> pick
    feas -- maybe --> rows["rows from its context"]
    rows --> solve["values from a solver"]
    solve --> run["run the query<br/>on the rows added"]
    run --> keep{"target covered,<br/>nothing lost?"}
    keep -- yes --> kept["keep the database"] --> pick
    keep -- no --> again["search again, or<br/>leave it missed"] --> pick
```

1. **The productive branch first.** A database on which the query returns nothing
   shows only what the empty database shows.
2. **Is the branch possible at all?** Many branches contradict their own context, such as a
   group of one row under `HAVING COUNT(*) > 1`, or a duplicate of rows a key makes
   unique. An abstraction of the context that counts rows, sound for every database
   of the schema, proves such a branch **infeasible**, and no search is spent on it.
3. **Rows from the context.** Each variable `Σ_x R(x)` of the context becomes a row
   of `R`, each definition `[x.c ≡ v]` fills a column, and each condition constrains
   the values. The rows form the smallest database the context describes.
4. **Values from a solver.** Simple constraints are solved by a small constraint
   solver, the rest by the Z3 SMT solver. Where a value flows through joins, groups
   or aggregates, the query is run on the rows with their cells as symbols, and the
   conditions it meets are solved again, as concolic testing does. Values the query
   never reads are filled with fresh values.
5. **Keep it if it helps.** The rows are added to the current database and the
   query is run. They are kept when the run covers the target and loses nothing the
   suite covered before.

For the running query, the suite is the empty database and one more, which covers
all seven branches.

```sql
INSERT INTO "public"."emp" ("id", "name", "dept", "salary") VALUES (2, 'a', 1, 91);   -- productive, threshold 91
INSERT INTO "public"."emp" ("id", "name", "dept", "salary") VALUES (4, 'b', 3, 90);   -- false, threshold 90
INSERT INTO "public"."emp" ("id", "name", "dept", "salary") VALUES (6, 'c', 5, 89);   -- false, threshold 89
INSERT INTO "public"."emp" ("id", "name", "dept", "salary") VALUES (8, 'd', 7, NULL); -- unknown
```

Every database meets the schema, so NOT NULL, keys, foreign keys and `CHECK`
constraints hold. A database on which the query fails, as on a scalar subquery with
two rows, is not kept, since it says nothing about equivalence. Each branch ends with one
of the statuses `covered`, `infeasible`, `unproductive` (only a database on which the query
returns nothing covers it), `undecided`, `missed` (the search ended without rows,
which proves nothing) or `unreached`.

## 6. Telling two queries apart

`disprove` builds a suite for each query, one step of each in turn, so neither
query's search holds up the other, and runs both queries on each new database.

```mermaid
flowchart LR
    q1["q1"] --> s1["q1's suite"]
    q2["q2"] --> s2["q2's suite"]
    s1 --> db["each database<br/>of either suite"]
    s2 --> db
    db --> r1["q1's rows"]
    db --> r2["q2's rows"]
    r1 --> cmp{"equal?"}
    r2 --> cmp
    cmp -- no --> red["reduce the database,<br/>confirm on the system"] --> neq["NEQ"]
    cmp -- "yes, on every database" --> unk["UNKNOWN"]
```

The table shows the two pairs of this page and the last.

| Pair | Counterexample | Rows returned |
|---|---|---|
| `salary > 90` and `salary >= 90` | `emp` holds `(1, 'a', 1, 90)` | `[]` and `[(1)]` |
| `Q1` and `Q4` of [§7.6](u-semiring.md#76-where-a-proof-stops) | `emp` holds `(1, 'a', 1, 1)` and `(4, 'a', 1, 91)` | `[(1)]` and `[(1), (1)]` |

The second counterexample is the one §7.6 built by hand, an employee paid little,
in the department of one paid more than 90.

- **A difference is checked.** Where the rows differ, as bags or, where both queries
  are ordered, as lists, the evaluator confirms the difference.
- **The database is reduced** to the rows the difference needs, so the
  counterexample is small enough to read.
- **A system settles what the evaluator cannot.** With a connection, the database is
  loaded into the system and both queries are run there; the pair is `NEQ` only if
  the system returns different rows. This settles differences that depend on how
  ties are broken or on a function ParSEval does not model. Without one, such a
  difference is `UNKNOWN`, with the database in `proof`.
- **A shared `ORDER BY` and `LIMIT` is set aside.** Two queries that end in the same
  ordering and limit are compared without them, by the rows they rank.
- **No difference found is not a proof.** The suites aim at coverage of each query
  alone, and covering every branch makes a difference likely to show, not certain.

## 7. Coverage on an existing database

`coverage` measures a database you already have, which may be too large to read
into Python and must not be written to. It never evaluates the rows itself. Each
branch's context (§4) is printed as SQL, a **probe**, and the database's own system
answers it. On the running database, it reports the three of seven of §1.4. The
[guide](../guide/coverage.md) shows how to use it; this section shows how a probe is
made.

### 7.1 From a context to a probe

A context is a closed term `‖Σ_x f₁ · … · fₖ‖`, true exactly where the database
covers the branch. Its probe is `SELECT EXISTS(SELECT 1 FROM … WHERE …)`, built one
factor at a time.

| In the context | In the probe |
|---|---|
| `Σ_x R(x)` | `FROM R AS x` |
| `[φ]` | `WHERE φ`; both keep a row only where `φ` is TRUE |
| `[x ≡ v]`, `x` no table row | `x` replaced by `v` |
| `‖B‖`, `UNot(B)` | `EXISTS (B)`, `NOT EXISTS (B)` |
| `‖B ∸ n‖` | `(SELECT COUNT(*) FROM B) > n` |
| `B₁ ∸ B₂`, `min(B₁, B₂)` at a row | the two counts compared |
| an aggregate, a scalar subquery | a subquery |
| `OrderBy`, `Limit` | `ORDER BY`, `LIMIT … OFFSET …` |

Here is the `unknown` branch of the running query.

```text
context:  ‖Σ_t Σ_e emp(e) · [t ≡ (e.dept)] · [(e.salary > 90) IS NULL]‖
probe:    SELECT EXISTS(SELECT 1 FROM "main"."emp" AS x3
                        WHERE (90 < "x3"."salary") IS NULL)
```

The output row `t` is bound by a definition nothing else reads, so it is dropped;
a branch never needs the query's output columns.

For the grouped query of the guide, the branch "an employee paid more than 90 whose
department is not listed" is one row of `emp` and the absence of a row of `dept`.

```text
SELECT EXISTS(SELECT 1 FROM "main"."emp" AS x39 CROSS JOIN "main"."dept" AS x40
              WHERE 90 < "x39"."salary"
                AND NOT EXISTS(SELECT 1 FROM b6 AS x41 WHERE x41.c0 IS "x39"."dept"))
```

where `b6` is a `WITH` clause holding the department ids.

### 7.2 Why a probe is the context

SQLFpc measures coverage by rewriting the query's `WHERE` for each condition outcome
and asking whether the rewritten query returns a row. That works for conditions but
not for branches that need more rows than the query returns, such as the two rows of a
duplicate, the shown and hidden rows of a `LIMIT`'s tie, a join row with no match,
an aggregate over nothing. A context binds exactly the rows its branch needs, so the
probe is the context, not the query with a changed `WHERE`.

`EXISTS` makes the system stop at the first binding that witnesses the branch, and
return one Boolean. A projection would make it build and send every binding, which on
a large database can be millions of rows for one join.

### 7.3 The system's semantics

A probe states each term's meaning in the dialect the query was read in. ParSEval
builds a [sqlglot](https://github.com/tobymao/sqlglot) tree for each term and lets
sqlglot write it, so a meaning that differs between systems is written as each one
needs.

| Term | SQLite | PostgreSQL | MySQL |
|---|---|---|---|
| `a ≡ b` | `a IS b` | `a IS NOT DISTINCT FROM b` | `a <=> b` |

A dialect overrides a term only where its own SQL for that meaning differs, as MySQL
writes integer division as `DIV`. Where a condition's truth alone is read and one
side is never NULL, `≡` is written as `=`, so the system can use an index.

### 7.4 Large queries, cheap probes

A query's probes share one printer, so a part that many branches read is a `WITH`
clause, written once and read by name. An aggregate the query correlates with each
group is computed once for all groups and looked up by the group's keys, as a
database's optimizer unnests a correlated subquery. A value the query computes from a
row in many places becomes one column of that row. Without these, the largest probe
of one query of the PostgreSQL benchmark was 1.3 MB of SQL; with them, 80 KB.

### 7.5 Trust

- **A probe answers as the evaluator does.** ParSEval's tests load databases into
  SQLite files and check that every probe is true exactly where the evaluator, run
  on the same rows, takes the branch.
- **No approximation.** A term the dialect has no SQL for leaves its branch
  `unprobed`, and a probe the system rejects is `rejected` with its message. Neither
  is counted as `not covered`, so one bad probe does not change the others'
  answers.
- **Read only.** Every probe runs in a read-only transaction on one connection, and a
  SQLite file is opened read only.
- **No feasibility.** A probe asks the data, not the schema, so a branch no database
  can cover is `not covered`. `instantiate_db` proves such branches infeasible
  (§5).

## 8. Further reading

- C. Chen, Z. Miao, Y. Zhang, J. Wang. *ParSEval: Plan-aware Test Database Generation
  for SQL Equivalence Evaluation.* PVLDB 18(11), 2025.
- J. Tuya, M. J. Suárez-Cabal, C. de la Riva. *Full predicate coverage for testing
  SQL database queries.* Software Testing, Verification and Reliability, 2010.
- P. Godefroid, N. Klarlund, K. Sen. *DART: Directed Automated Random Testing.*
  PLDI 2005.
