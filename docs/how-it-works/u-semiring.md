# From SQL to the U-semiring

To decide whether two SQL queries are equivalent, we need to say exactly what a
query means, and to reason about all databases at once. This page builds that
meaning step by step, through bags as functions, K-relations and the U-semiring, to
how each SQL operator becomes a term of it. It ends with why this algebra lets us prove two
queries equivalent, and where a proof stops.

## The running example

One small database runs through the whole page.

=== "emp"

    | `id` | `name` | `dept` | `salary` |
    |---|---|---|---|
    | 1 | ann | 10 | 100 |
    | 2 | bob | 10 | 200 |
    | 3 | cy | 20 | 50 |
    | 4 | dee | NULL | 80 |

=== "dept"

    | `id` | `title` |
    |---|---|
    | 10 | sales |
    | 30 | hr |

=== "schema"

    ```sql
    CREATE TABLE dept (id INT PRIMARY KEY, title TEXT);
    CREATE TABLE emp (id INT PRIMARY KEY, name TEXT, dept INT, salary INT);
    ```

`cy` works in department 20, which `dept` does not list; `dee`'s department is
NULL; and `hr` has no employees. The running query asks for the departments of the
employees paid more than 90.

```sql
SELECT dept FROM emp WHERE salary > 90
```

It returns `(10)` twice, once for `ann` and once for `bob`, since SQL keeps duplicates.

## 1. A bag is a function to ℕ

SQL tables and query results are **bags**. A row can occur more than once, and order
does not count unless the query asks for it. A bag is the same as a function from
rows to natural numbers that says how often each row occurs.

| `emp` as rows | `emp` as a function |
|---|---|
| `(1, ann, 10, 100)` | `emp((1, ann, 10, 100)) = 1` |
| `(2, bob, 10, 200)` | `emp((2, bob, 10, 200)) = 1` |
| `(3, cy, 20, 50)` | `emp((3, cy, 20, 50)) = 1` |
| `(4, dee, NULL, 80)` | `emp((4, dee, NULL, 80)) = 1` |
| | `emp(t) = 0` for every other row `t` |

A query is then a function of the same kind. The running query is the function
`Q` with `Q((10)) = 2` and `Q(t) = 0` for every other row `t`. Two queries are equal
on a database exactly when the two functions agree at every row.

## 2. K-relations

Sets and bags are two answers to one question. What does a database say about each
row? A set says whether the row is there; a bag says how many times. Other uses need
other answers. A probabilistic database says how likely a row is, and a provenance
system says which source rows it was derived from. Green, Karvounarakis and Tannen
showed that one algebra covers all of them (*Provenance Semirings*, PODS 2007).

### 2.1 Semirings

A **commutative semiring** `(K, +, ·, 0, 1)` is a set `K` with two operations such
that these laws hold.

- **`+` and `·` are associative and commutative**, with units `0` and `1`;
- **`·` distributes over `+`**, `a · (b + c) = a·b + a·c`;
- **`0` annihilates**, `0 · a = 0`.

These are the laws of arithmetic on natural numbers without subtraction or
division, and many structures satisfy them.

| `K` | `+` | `·` | `0`, `1` | A row's annotation says |
|---|---|---|---|---|
| `𝔹 = {false, true}` | `∨` | `∧` | false, true | whether it is in the result (sets) |
| `ℕ` | `+` | `×` | 0, 1 | how many times (bags) |
| `ℕ[X]`, polynomials | `+` | `×` | 0, 1 | how it was derived from the source rows |
| `ℕ ∪ {∞}`, tropical | `min` | `+` | ∞, 0 | the cost of its cheapest derivation |

### 2.2 Relations annotated by a semiring

A **K-relation** maps every row to an element of `K`, nonzero for finitely many
rows. A row mapped to `0` is not in the relation. The positive relational algebra,
selection, projection, join and union, is then defined once for every `K`.

| Relational algebra | On K-relations | Why |
|---|---|---|
| union `R ∪ S` | `(R ∪ S)(t) = R(t) + S(t)` | a row is in the union in either way |
| join `R ⋈ S` | `(R ⋈ S)(r, s) = R(r) · S(s)` | a joined row needs both of its parts |
| selection `σ_p R` | `(σ_p R)(t) = R(t) · [p(t)]` | multiply by `1` where `p` holds, by `0` elsewhere |
| projection `π_A R` | `(π_A R)(t) = Σ_r R(r) · [t = r.A]` | a row is projected from any one of the rows that map to it |

The semiring laws are exactly the laws these operators need. Union is commutative
because `+` is; a join distributes over a union because `·` distributes over `+`; a
join with an empty relation is empty because `0` annihilates.

### 2.3 The running example over polynomials

Annotate each row of `emp` with a variable that stands for it, the initial of its
employee.

| `emp` | annotation |
|---|---|
| `(1, ann, 10, 100)` | `a` |
| `(2, bob, 10, 200)` | `b` |
| `(3, cy, 20, 50)` | `c` |
| `(4, dee, NULL, 80)` | `d` |

Now evaluate the running query in the polynomials `ℕ[a, b, c, d]`, one operator at a
time.

1. **Selection** `salary > 90` multiplies each annotation by `1` or `0`, giving `a · 1`,
   `b · 1`, `c · 0`, `d · 0`.
2. **Projection** on `dept` adds up the rows with one department, so `(10)` gets
   `a + b`, and `(20)` and `(NULL)` get `0`.

So `Q((10)) = a + b`, and the row `(10)` is derived from `ann` or from `bob`.

```mermaid
flowchart LR
    subgraph emp["emp, annotated"]
        ra["ann, 10, 100 : a"]
        rb["bob, 10, 200 : b"]
        rc["cy, 20, 50 : c"]
        rd["dee, NULL, 80 : d"]
    end
    ra --> sel["WHERE salary > 90<br/>multiply by [salary > 90]"]
    rb --> sel
    rc --> sel
    rd --> sel
    sel -- "a · 1, b · 1, c · 0, d · 0" --> proj["SELECT dept<br/>add up rows with one dept"]
    proj --> res["(10) : a + b"]
    res -- "a, b ↦ 1 in ℕ" --> bag["(10) : 2<br/>a bag"]
    res -- "a, b ↦ true in 𝔹" --> set["(10) : true<br/>a set"]
```

The polynomial records how each result row was made. Replace each variable by `1`
and compute in `ℕ`, and `(10)` is returned twice, which is what SQL returns. Compute in
`𝔹` instead and it is returned once, which is the set answer.

A join multiplies. The self-join `SELECT e.dept FROM emp e, emp f WHERE e.dept =
f.dept` pairs every employee with every colleague of the same department.

| Row | Annotation | In `ℕ` |
|---|---|---|
| `(10)` | `a·a + a·b + b·a + b·b = (a + b)²` | 4 |
| `(20)` | `c·c` | 1 |
| `(NULL)` | `d · d · [NULL = NULL] = 0` | 0, as `NULL = NULL` is not TRUE |

### 2.4 Homomorphisms

That substitution works for every query because of the central theorem of
K-relations. A **semiring homomorphism** `h : K → K'`, a map that preserves `+`, `·`,
`0` and `1`, commutes with every query of the positive algebra. Evaluating in `K` and
then applying `h` gives the same result as applying `h` to the tables and then
evaluating in `K'`. For the running query, with `h` the map that sends each variable
to `1`, both paths below end at the same row.

```mermaid
flowchart LR
    pk["emp in ℕ[a, b, c, d]"] -- "evaluate the query" --> rk["(10) : a + b"]
    pk -- "h: a, b, c, d ↦ 1" --> nk["emp in ℕ<br/>each row once"]
    rk -- "h: a, b ↦ 1" --> rn["(10) : 2"]
    nk -- "evaluate the query" --> rn
```

A query can therefore be evaluated once over polynomials and read in any
semiring.

One homomorphism matters most here. The map `ℕ → 𝔹` that sends `0` to false and
every other number to true is a homomorphism, so a query's set answer is the support
of its bag answer. In the U-semiring that map is the squash `‖·‖`, and it is how
`DISTINCT`, `UNION` and `EXISTS` are written. `SELECT DISTINCT dept FROM emp WHERE
salary > 90` returns `‖2‖ = 1` copy of `(10)`.

### 2.5 Beyond the positive algebra

The positive algebra has no difference, no negation and no aggregation, and SQL has
all three. `EXCEPT` needs a subtraction, which `ℕ` provides as truncated
subtraction `a ∸ b = max(0, a − b)` (Geerts and Poggi studied such "monus"
semirings). Aggregates need values beside multiplicities (Amsterdamer, Deutch and
Tannen, PODS 2011). These extensions are where the U-semiring comes in.

## 3. The U-semiring

### 3.1 From an algebra to a calculus

K-relations explain what a query means. To reason about SQL, and so to rewrite one
query into another, Chu et al. needed a language in which SQL's queries, with their
subqueries and correlation, are terms and their rewrites are equations. They wrote
queries in the **U-semiring**, first in HoTTSQL (PLDI 2017) and then in UDP (VLDB
2018), a procedure that decides the equivalence of many SQL queries.

The step is from an algebra of operators to a calculus of variables.

- **A query is a function of its output row.** `SELECT … FROM …` becomes `λt. e`,
  where `e` is an expression in `ℕ` that counts the copies of `t`.
- **A table in `FROM` is a variable.** `FROM emp e` becomes a sum `Σ_e emp(e)` over
  every row `e`, so a correlated subquery simply reads the outer variable.
- **Projection is a sum with an equality.** There is no projection operator. The
  output row is bound by `[t ≡ (e.dept)]`, and the sum adds up every `e` that gives
  `t`.
- **Conditions are brackets.** `[b]` is `1` or `0`, so a condition is a factor of a
  product.

Each clause of the running query becomes one factor. The term multiplies them in
SQL's logical order, `FROM`, `WHERE`, `SELECT`.

<figure>
<svg viewBox="0 0 680 240" width="680" style="max-width: 100%; height: auto; font-size: 13px" role="img" aria-label="SELECT e.dept becomes [t ≡ (e.dept)]; FROM emp e becomes Σ_e emp(e); WHERE e.salary > 90 becomes [e.salary > 90]. The term is λt. Σ_e emp(e) · [e.salary > 90] · [t ≡ (e.dept)].">
<g style="fill: var(--md-default-fg-color--light)">
<text x="20" y="22">SQL</text><text x="296" y="22">factor</text><text x="470" y="22">meaning</text>
</g>
<g style="stroke-width: 1.5">
<rect x="14" y="38" width="200" height="30" rx="4" style="fill: #10b981; fill-opacity: 0.15; stroke: #10b981"/>
<rect x="14" y="78" width="200" height="30" rx="4" style="fill: #3b82f6; fill-opacity: 0.15; stroke: #3b82f6"/>
<rect x="14" y="118" width="200" height="30" rx="4" style="fill: #f59e0b; fill-opacity: 0.15; stroke: #f59e0b"/>
<rect x="296" y="38" width="160" height="30" rx="4" style="fill: #10b981; fill-opacity: 0.15; stroke: #10b981"/>
<rect x="296" y="78" width="160" height="30" rx="4" style="fill: #3b82f6; fill-opacity: 0.15; stroke: #3b82f6"/>
<rect x="296" y="118" width="160" height="30" rx="4" style="fill: #f59e0b; fill-opacity: 0.15; stroke: #f59e0b"/>
</g>
<g style="font-family: var(--md-code-font-family, monospace); font-size: 15px; fill: var(--md-default-fg-color)">
<text x="24" y="58"><tspan style="font-weight: bold">SELECT</tspan><tspan x="90">e.dept</tspan></text>
<text x="24" y="98"><tspan style="font-weight: bold">FROM</tspan><tspan x="90">emp e</tspan></text>
<text x="24" y="138"><tspan style="font-weight: bold">WHERE</tspan><tspan x="90">e.salary &gt; 90</tspan></text>
<text x="306" y="58">[t ≡ (e.dept)]</text>
<text x="306" y="98">Σ_e emp(e)</text>
<text x="306" y="138">[e.salary &gt; 90]</text>
</g>
<g style="stroke-width: 2; fill: none">
<path d="M222 53 H280" style="stroke: #10b981"/><path d="M222 93 H280" style="stroke: #3b82f6"/><path d="M222 133 H280" style="stroke: #f59e0b"/>
</g>
<path d="M290 53 l-9 -5 v10 z" style="fill: #10b981"/><path d="M290 93 l-9 -5 v10 z" style="fill: #3b82f6"/><path d="M290 133 l-9 -5 v10 z" style="fill: #f59e0b"/>
<g style="fill: var(--md-default-fg-color)">
<text x="470" y="58">1 where t is e's output</text>
<text x="470" y="98">each row e, with its copies</text>
<text x="470" y="138">1 where the condition is TRUE</text>
</g>
<text x="20" y="182" style="fill: var(--md-default-fg-color--light)">the term</text>
<g style="stroke-width: 1.5">
<rect x="55" y="194" width="106" height="30" rx="4" style="fill: #3b82f6; fill-opacity: 0.15; stroke: #3b82f6"/>
<rect x="180" y="194" width="151" height="30" rx="4" style="fill: #f59e0b; fill-opacity: 0.15; stroke: #f59e0b"/>
<rect x="350" y="194" width="142" height="30" rx="4" style="fill: #10b981; fill-opacity: 0.15; stroke: #10b981"/>
</g>
<g style="font-family: var(--md-code-font-family, monospace); font-size: 15px; fill: var(--md-default-fg-color)">
<text x="20" y="214">λt.</text>
<text x="63" y="214">Σ_e emp(e)</text>
<text x="166" y="214">·</text>
<text x="188" y="214">[e.salary &gt; 90]</text>
<text x="336" y="214">·</text>
<text x="358" y="214">[t ≡ (e.dept)]</text>
</g>
</svg>
</figure>

### 3.2 Its operators

A U-semiring is a commutative semiring with three more operations, a sum over all
rows `Σ`, the squash `‖·‖` and its complement `UNot`. The table gives their meaning
in `ℕ`.

| Term | Meaning | SQL it serves |
|---|---|---|
| `R(t)` | the number of copies of row `t` in table `R` | a table in `FROM` |
| `e₁ + e₂` | sum | `UNION ALL`, the arms of an outer join |
| `e₁ · e₂` | product | joins, conditions on a row |
| `Σ_x e` | sum over every row `x` | a variable ranging over a table |
| `[b]` | 1 if the condition `b` is TRUE, else 0 | `WHERE`, `ON`, `HAVING` |
| `[a ≡ b]` | 1 if `a` and `b` are the same value, NULL included | the output row, grouping |
| `‖e‖` | squash, `min(e, 1)`, so 1 if `e > 0` | `DISTINCT`, `EXISTS`, `UNION` |
| `UNot(e)` | 1 if `e = 0`, else 0 | `NOT EXISTS`, the unmatched rows of an outer join |
| `min(e₁, e₂)` | the smaller | `INTERSECT ALL` |
| `e₁ ∸ e₂` | `max(0, e₁ − e₂)` | `EXCEPT ALL` |

A sum `Σ_x` ranges over every possible row of `x`'s type, not only the rows in a
table. It stays finite through a factor such as `R(x)`, which is `0` for every row
not in `R`. Summing over all rows, rather than over one table, is what lets sums
move freely through products and lets equalities be substituted.

### 3.3 Its axioms

The U-semiring is defined by equations, and every one of them holds in `ℕ`.

- **Squash** keeps only whether a count is positive, with `‖0‖ = 0`, `‖1 + x‖ = 1`,
  `‖x · y‖ = ‖x‖ · ‖y‖`, `‖x + y‖ = ‖‖x‖ + y‖`, and `x · ‖x‖ = x`.
- **`UNot`** is its complement, with `UNot(0) = 1`, `UNot(x + y) = UNot(x) · UNot(y)`,
  `UNot(‖x‖) = UNot(x)`, and `‖x‖ + UNot(x) = 1`.
- **Sums are linear and commute**, with `Σ_x (f + g) = Σ_x f + Σ_x g`,
  `c · Σ_x f = Σ_x c · f` for `c` that does not read `x`, and
  `Σ_x Σ_y f = Σ_y Σ_x f`; and `‖Σ_x ‖f‖‖ = ‖Σ_x f‖`.
- **Equality substitutes**, with `Σ_x [x ≡ s] · f(x) = f(s)`, the one-point law, and
  `[a ≡ b] · f(a) = [a ≡ b] · f(b)`.

§7 uses them to prove queries equivalent.

## 4. Evaluating a term

The running query is the term

```text
λt. Σ_e emp(e) · [e.salary > 90] · [t ≡ (e.dept)]
```

To evaluate it at a row `t`, add up the product over every row `e` of `emp`. At
`t = (10)`, the table lists each product.

| `e` | `emp(e)` | `[e.salary > 90]` | `[(10) ≡ (e.dept)]` | product |
|---|---|---|---|---|
| `(1, ann, 10, 100)` | 1 | 1 | 1 | **1** |
| `(2, bob, 10, 200)` | 1 | 1 | 1 | **1** |
| `(3, cy, 20, 50)` | 1 | 0 | 0 | 0 |
| `(4, dee, NULL, 80)` | 1 | 0 | 0 | 0 |
| | | | `Q((10))` | **2** |

At `t = (20)`, `cy`'s row has `[(20) ≡ (20)] = 1` but `[50 > 90] = 0`, so
`Q((20)) = 0`. The result is the bag `{(10) ↦ 2}`.

## 5. NULL and three-valued logic

SQL's conditions are three-valued, TRUE, FALSE or UNKNOWN, the last whenever a NULL
is compared. The original U-semiring maps conditions straight into `ℕ`, which is
unsound with NULLs. A faithful model keeps conditions three-valued and maps them into
`ℕ` only at the bracket.

`dee`'s department is NULL. The table shows what three conditions on it give for each
employee.

| `e` | `e.dept = 10` | `[e.dept = 10]` | `[NOT (e.dept = 10)]` | `UNot([e.dept = 10])` |
|---|---|---|---|---|
| ann | TRUE | 1 | 0 | 0 |
| bob | TRUE | 1 | 0 | 0 |
| cy | FALSE | 0 | 1 | 1 |
| dee | UNKNOWN | 0 | **0** | **1** |

`WHERE dept = 10` returns `ann` and `bob`, and `WHERE NOT (dept = 10)` returns only
`cy`, since `dee` passes neither, as in SQL. Writing the negation as `UNot([e.dept = 10])`
would wrongly return `dee` too.

- **A bracket keeps only TRUE.** `[b]` is 1 when `b` is TRUE, and 0 when it is FALSE
  or UNKNOWN. So `[b] + [NOT b] + [b IS UNKNOWN] = 1`, and `[NOT b]` is not
  `UNot([b])`.
- **Two equalities.** `a = b` is SQL's comparison, UNKNOWN when either side is NULL.
  `a ≡ b` is `IS NOT DISTINCT FROM`, TRUE when both are NULL. Output rows, `GROUP
  BY`, `DISTINCT` and set operations compare rows with `≡`, so `SELECT DISTINCT dept
  FROM emp` returns one `(NULL)`; conditions use `=`. The two are related by
  `[a = b] = [a ≡ b] · [a IS NOT NULL]`, so `[e.dept = 10] = [e.dept ≡ 10]` because the
  constant is never NULL.
- **Aggregates skip NULLs.** `Sum`, `Avg`, `Min` and `Max` ignore NULL values and
  are NULL over no values; `Count` of no values is 0.

## 6. SQL's operators

This section models each SQL construct as a term, and computes the term by hand on
the running database. Every term is written in its simplest form, after the laws of
§7 have flattened it.

### 6.1 Joins

An **inner join** is a product, with one variable per table, and the `ON` condition as a
bracket.

```sql
SELECT e.name, d.title FROM emp e JOIN dept d ON e.dept = d.id
```

```text
λt. Σ_e Σ_d emp(e) · dept(d) · [d.id ≡ e.dept] · [t ≡ (e.name, d.title)]
```

The `=` of the `ON` is `≡` here, because `d.id` is a primary key and never NULL, so the two
equalities agree. Each pair `(e, d)` contributes `[d.id ≡ e.dept]` copies.

| `e` \ `d` | `(10, sales)` | `(30, hr)` |
|---|---|---|
| ann, 10 | 1, `(ann, sales)` | 0 |
| bob, 10 | 1, `(bob, sales)` | 0 |
| cy, 20 | 0 | 0 |
| dee, NULL | 0 | 0 |

The result is `{(ann, sales) ↦ 1, (bob, sales) ↦ 1}`.

An **outer join** adds the rows that found no match, padded with NULLs. It is a sum
of two summands, the matched pairs and each row for which the sum of matches is 0,
which `UNot` detects.

```sql
SELECT e.name, d.title FROM emp e LEFT JOIN dept d ON e.dept = d.id
```

```text
λt. Σ_e Σ_d emp(e) · dept(d) · [d.id ≡ e.dept] · [t ≡ (e.name, d.title)]
  + Σ_e emp(e) · UNot(Σ_d dept(d) · [d.id ≡ e.dept]) · [t ≡ (e.name, NULL)]
```

| `e` | matches `Σ_d dept(d) · [d.id ≡ e.dept]` | first summand | `UNot(matches)` | second summand |
|---|---|---|---|---|
| ann, 10 | 1 | `(ann, sales)` | 0 | nothing |
| bob, 10 | 1 | `(bob, sales)` | 0 | nothing |
| cy, 20 | 0 | nothing | 1 | `(cy, NULL)` |
| dee, NULL | 0 | nothing | 1 | `(dee, NULL)` |

```mermaid
flowchart LR
    d1["dept (10, sales)"] --> m
    e1["emp ann, dept 10"] --> m["matched summand<br/>emp(e) · dept(d) · [d.id ≡ e.dept]"]
    e2["emp bob, dept 10"] --> m
    e3["emp cy, dept 20"] --> u["unmatched summand<br/>emp(e) · UNot(Σ_d dept(d) · [d.id ≡ e.dept])"]
    e4["emp dee, dept NULL"] --> u
    m --> row1["(ann, sales)"]
    m --> row2["(bob, sales)"]
    u --> row3["(cy, NULL)"]
    u --> row4["(dee, NULL)"]
```

`RIGHT JOIN` pads the left side instead, and `FULL JOIN` adds both unmatched parts.

### 6.2 DISTINCT

`DISTINCT` squashes each row's count to at most 1.

```sql
SELECT DISTINCT dept FROM emp
```

```text
λt. ‖Σ_e emp(e) · [t ≡ (e.dept)]‖
```

| `t` | `Σ_e emp(e) · [t ≡ (e.dept)]` | `‖·‖` |
|---|---|---|
| `(10)` | 2 (ann, bob) | 1 |
| `(20)` | 1 (cy) | 1 |
| `(NULL)` | 1 (dee) | 1 |

`≡` treats NULL as a value, so `(NULL)` is one row of the result, as in SQL.

### 6.3 GROUP BY and aggregates

A grouped query has one row per group. Each row of the input builds the row of its
group, keys and aggregates; the squash keeps each group row once.

```sql
SELECT dept, SUM(salary), COUNT(*) FROM emp GROUP BY dept
```

```text
λt. ‖Σ_e emp(e) · [t ≡ (e.dept, Sum(S_e), Count(C_e))]‖

S_e = λv. Σ_y emp(y) · [y.dept ≡ e.dept] · [y.salary ≡ v] · [v IS NOT NULL]
C_e = λy. emp(y) · [y.dept ≡ e.dept]
```

- **An aggregate takes a bag of values.** `S_e` holds the salaries of the rows in
  `e`'s group, each as often as it occurs; `Sum` adds them. NULL values are left out
  of the bag, so they never count.
- **Keys are compared with `≡`**, so the NULL keys form one group.

| `e` | its group, `y.dept ≡ e.dept` | `S_e` | `Sum` | `Count` | group row |
|---|---|---|---|---|---|
| ann | ann, bob | `{100, 200}` | 300 | 2 | `(10, 300, 2)` |
| bob | ann, bob | `{100, 200}` | 300 | 2 | `(10, 300, 2)` |
| cy | cy | `{50}` | 50 | 1 | `(20, 50, 1)` |
| dee | dee | `{80}` | 80 | 1 | `(NULL, 80, 1)` |

`ann` and `bob` build the same group row, so the sum inside `‖·‖` is 2 there, and
the squash returns it once. The result is `{(10, 300, 2), (20, 50, 1), (NULL, 80, 1)}`,
each once.

**`HAVING`** is a condition on the group row `g`.

```sql
SELECT dept, SUM(salary) FROM emp GROUP BY dept HAVING COUNT(*) > 1
```

```text
λt. Σ_g G(g) · [g.count > 1] · [t ≡ (g.dept, g.sum)]
```

where `G` is the bag of group rows above. Only `(10, 300, 2)` passes.

```mermaid
flowchart LR
    a["ann, 10, 100"] --> g1["(10, 300, 2)"]
    b["bob, 10, 200"] --> g1b["(10, 300, 2)"]
    c["cy, 20, 50"] --> g2["(20, 50, 1)"]
    d["dee, NULL, 80"] --> g3["(NULL, 80, 1)"]
    g1 --> s1["‖·‖ keeps (10, 300, 2) once"]
    g1b --> s1
    g2 --> s2["‖·‖ keeps (20, 50, 1) once"]
    g3 --> s3["‖·‖ keeps (NULL, 80, 1) once"]
    s1 -- "HAVING, 2 > 1" --> kept["(10, 300)"]
    s2 -. "HAVING, 1 > 1 is false" .-> dropped["no row"]
    s3 -. "HAVING, 1 > 1 is false" .-> dropped
```

**Without `GROUP BY`**, an aggregate query has exactly one row, even when no row
qualifies.

```sql
SELECT COUNT(*) FROM emp WHERE salary > 1000
```

```text
λt. [t ≡ (Count(λy. emp(y) · [y.salary > 1000]))]
```

No salary exceeds 1000, so the bag of `Count` is empty and the result is
`{(0) ↦ 1}`. There is no `Σ` outside the bracket, so the row exists whatever the
table holds.

- **`DISTINCT` inside an aggregate** squashes its bag; `FILTER (WHERE f)` adds
  `[f(y)]` to it.
- **`ROLLUP`, `CUBE` and `GROUPING SETS`** give one bag of group rows per grouping
  set, added together, with NULL for the keys a set leaves out.

### 6.4 Subqueries

**`EXISTS`** asks whether a bag has a row; it is never UNKNOWN. A correlated
subquery reads the outer variable directly, and `[EXISTS(B)] = ‖Σ_d B(d)‖`.

```sql
SELECT name FROM emp e WHERE EXISTS (SELECT * FROM dept d WHERE d.id = e.dept)
```

```text
λt. Σ_e emp(e) · ‖Σ_d dept(d) · [d.id = e.dept]‖ · [t ≡ (e.name)]
```

The subquery's `SELECT` list, `DISTINCT` and `ORDER BY` do not change whether it
has a row, so they are dropped. An aggregate, `HAVING` or `LIMIT` does change it and
is kept, since `EXISTS (SELECT COUNT(*) FROM dept WHERE FALSE)` is TRUE. Here `ann` and
`bob` have a matching department, so the result is `{(ann) ↦ 1, (bob) ↦ 1}`.

**`NOT EXISTS`** is `UNot` of the number of matches.

```sql
SELECT title FROM dept d WHERE NOT EXISTS (SELECT * FROM emp e WHERE e.dept = d.id)
```

```text
λt. Σ_d dept(d) · UNot(Σ_e emp(e) · [e.dept = d.id]) · [t ≡ (d.title)]
```

| `d` | matches `Σ_e emp(e) · [e.dept = d.id]` | `UNot(matches)` |
|---|---|---|
| 10, sales | 2 (ann, bob) | 0 |
| 30, hr | 0 | 1 |

The result is `{(hr) ↦ 1}`.

**`IN` and `NOT IN`.** `x IN (Q)` is TRUE if `x` equals some row of `Q`, UNKNOWN if
no row is equal but some comparison is UNKNOWN, and FALSE otherwise. `NOT IN` is its
negation, so it is TRUE only when every row of `Q` is known to differ from `x`.

```text
[x IN Q]      = ‖Σ_u Q(u) · [x = u]‖
[x NOT IN Q]  = UNot(Σ_u Q(u) · UNot([x <> u]))
```

`UNot([x <> u])` counts the rows `u` that are not known to differ from `x`. Asking
for the departments without employees with `NOT IN` gives a different answer from
`NOT EXISTS`.

```sql
SELECT title FROM dept WHERE id NOT IN (SELECT dept FROM emp)
```

For `hr`, `x = 30`, and `Q` holds `10, 10, 20, NULL`.

| `u` | `30 <> u` | `[30 <> u]` | `UNot([30 <> u])` |
|---|---|---|---|
| 10 (ann) | TRUE | 1 | 0 |
| 10 (bob) | TRUE | 1 | 0 |
| 20 (cy) | TRUE | 1 | 0 |
| NULL (dee) | UNKNOWN | 0 | **1** |
| | | sum | 1, so `UNot(1) = 0` |

`dee`'s NULL makes `30 NOT IN Q` UNKNOWN, so `hr` is not returned, and neither is
`sales`. The result is empty, where `NOT EXISTS` returned `hr`. This is the classic NULL
trap of `NOT IN`, stated exactly by the term. `x op ANY (Q)` and `x op ALL (Q)` are
built the same way.

**Scalar subqueries.** A subquery used as a value is `Scalar(B)` over its bag of
one-column rows. **No row** gives NULL, **one row** gives its value, and **several
rows** is an error in most systems.

```sql
SELECT name FROM emp WHERE salary = (SELECT MAX(salary) FROM emp)
```

```text
λt. Σ_e emp(e) · [e.salary = Scalar(S)] · [t ≡ (e.name)]

S = λu. [u ≡ (Max(λv. ‖Σ_y emp(y) · [y.salary ≡ v] · [v IS NOT NULL]‖))]
```

`Max` does not count duplicates, so its bag is squashed. Its values are
`{100, 200, 50, 80}`, the maximum is 200, and `S` is the one row `(200)`, so
`Scalar(S) = 200`. Only `bob` has `[e.salary = 200] = 1`, so the result is
`{(bob) ↦ 1}`.

### 6.5 Set operations

Both sides are applied to the same output row `t`. Take `Q1 = SELECT dept FROM emp`
and `Q2 = SELECT id FROM dept`, and compute each operation at every row either
returns.

| SQL | Term | `(10)` | `(20)` | `(NULL)` | `(30)` |
|---|---|---|---|---|---|
| `Q1` | | 2 | 1 | 1 | 0 |
| `Q2` | | 1 | 0 | 0 | 1 |
| `Q1 UNION ALL Q2` | `λt. Q1(t) + Q2(t)` | 3 | 1 | 1 | 1 |
| `Q1 UNION Q2` | `λt. ‖Q1(t) + Q2(t)‖` | 1 | 1 | 1 | 1 |
| `Q1 INTERSECT ALL Q2` | `λt. min(Q1(t), Q2(t))` | 1 | 0 | 0 | 0 |
| `Q1 INTERSECT Q2` | `λt. ‖Q1(t) · Q2(t)‖` | 1 | 0 | 0 | 0 |
| `Q1 EXCEPT ALL Q2` | `λt. Q1(t) ∸ Q2(t)` | 1 | 1 | 1 | 0 |
| `Q1 EXCEPT Q2` | `λt. ‖Q1(t)‖ · UNot(Q2(t))` | 0 | 1 | 1 | 0 |

Rows are compared with `≡`, so `(NULL)` is a row like any other, as SQL's set
operations require.

### 6.6 ORDER BY and LIMIT

A query with `ORDER BY` returns a list, not a bag. Its term keeps the bag and the
sort keys apart.

```sql
SELECT name, salary FROM emp ORDER BY salary DESC LIMIT 2
```

```text
Limit(OrderBy(B, salary DESC NULLS FIRST), 2, 0)

B = λw. Σ_e emp(e) · [w ≡ (e.name, e.salary)]
```

`LIMIT` keeps a window of the ordered rows. With `before(w)` the number of copies
sorted strictly before `w`, the copies of `w` kept are those that fall between
`offset` and `offset + count`.

```text
before(w) = Σ_s B(s) · [s ≺ w]
win(w)    = max(0, min(before(w) + B(w), offset + count) − max(before(w), offset))
```

The table computes it with `count = 2` and `offset = 0`.

| `w` | `B(w)` | `before(w)` | `win(w)` |
|---|---|---|---|
| `(bob, 200)` | 1 | 0 | `min(1, 2) − max(0, 0) = 1` |
| `(ann, 100)` | 1 | 1 | `min(2, 2) − max(1, 0) = 1` |
| `(dee, 80)` | 1 | 2 | `min(3, 2) − max(2, 0) < 0`, so 0 |
| `(cy, 50)` | 1 | 3 | 0 |

The result is the list `(bob, 200), (ann, 100)`.

Rows that tie on every key are ordered by a **tie-breaker `τ`**, an order on rows
left open. Two queries compared on one database break their ties the same way, and
equivalence must hold for every `τ`.

The window counts copies, so a row that occurs several times can be cut by the
window. The figure shows a bag with rows `a`, `b`, `c` and `d`, once, twice, three times
and once, under `LIMIT 3 OFFSET 2`.

<figure>
<svg viewBox="0 0 590 200" width="590" style="max-width: 100%; height: auto; font-size: 13px" role="img" aria-label="Seven ordered copies a, b, b, c, c, c, d; OFFSET 2 skips the first two, LIMIT 3 keeps positions 3 to 5: one copy of b and two of c.">
<g style="fill: var(--md-default-fg-color--light)" text-anchor="middle">
<text x="55" y="24">1</text><text x="135" y="24">2</text><text x="215" y="24">3</text><text x="295" y="24">4</text><text x="375" y="24">5</text><text x="455" y="24">6</text><text x="535" y="24">7</text>
</g>
<g style="fill: none; stroke: var(--md-default-fg-color--light)">
<rect x="20" y="34" width="70" height="44" rx="4"/><rect x="100" y="34" width="70" height="44" rx="4"/><rect x="420" y="34" width="70" height="44" rx="4"/><rect x="500" y="34" width="70" height="44" rx="4"/>
</g>
<g style="fill: var(--md-primary-fg-color); fill-opacity: 0.2; stroke: var(--md-primary-fg-color); stroke-width: 2">
<rect x="180" y="34" width="70" height="44" rx="4"/><rect x="260" y="34" width="70" height="44" rx="4"/><rect x="340" y="34" width="70" height="44" rx="4"/>
</g>
<g style="fill: var(--md-default-fg-color); font-size: 16px" text-anchor="middle">
<text x="55" y="61">a</text><text x="135" y="61">b</text><text x="215" y="61">b</text><text x="295" y="61">c</text><text x="375" y="61">c</text><text x="455" y="61">c</text><text x="535" y="61">d</text>
</g>
<g style="fill: none; stroke: var(--md-default-fg-color--light)">
<path d="M20 90 v6 h70 v-6"/><path d="M100 90 v6 h150 v-6"/><path d="M260 90 v6 h230 v-6"/><path d="M500 90 v6 h70 v-6"/>
</g>
<g style="fill: var(--md-default-fg-color--light)" text-anchor="middle">
<text x="55" y="114">B(a) = 1</text><text x="175" y="114">B(b) = 2</text><text x="375" y="114">B(c) = 3</text><text x="535" y="114">B(d) = 1</text>
</g>
<g style="fill: none; stroke: var(--md-default-fg-color); stroke-width: 1.5">
<path d="M20 128 v8 h150 v-8"/><path d="M420 128 v8 h150 v-8"/>
</g>
<path d="M180 128 v8 h230 v-8" style="fill: none; stroke: var(--md-primary-fg-color); stroke-width: 2"/>
<g text-anchor="middle">
<text x="95" y="154" style="fill: var(--md-default-fg-color)">OFFSET 2: skipped</text>
<text x="295" y="154" style="fill: var(--md-primary-fg-color); font-weight: bold">LIMIT 3: returned</text>
<text x="495" y="154" style="fill: var(--md-default-fg-color)">hidden</text>
</g>
<text x="295" y="186" text-anchor="middle" style="fill: var(--md-default-fg-color)">win(a) = 0   win(b) = 1   win(c) = 2   win(d) = 0</text>
</svg>
<figcaption>Copies in order, numbered by position. Row b starts after before(b) = 1 copy, so one of its two copies falls past the offset; c starts after 3, and two of its copies fit before offset + count = 5.</figcaption>
</figure>

### 6.7 Window functions

A window function is a value of each row, computed from the rows of its partition.
An **aggregate over a partition** is the aggregate of §6.3 without the squash, so every
row gives one output row, with its partition's total.

```sql
SELECT name, SUM(salary) OVER (PARTITION BY dept) FROM emp
```

```text
λt. Σ_e emp(e) · [t ≡ (e.name, Sum(λv. Σ_y emp(y) · [y.dept ≡ e.dept] · [y.salary ≡ v] · [v IS NOT NULL]))]
```

| `e` | partition, `y.dept ≡ e.dept` | `Sum` | output |
|---|---|---|---|
| ann | ann, bob | 300 | `(ann, 300)` |
| bob | ann, bob | 300 | `(bob, 300)` |
| cy | cy | 50 | `(cy, 50)` |
| dee | dee | 80 | `(dee, 80)` |

**`RANK()`** counts the rows that sort strictly before, and adds 1.

```sql
SELECT name, RANK() OVER (ORDER BY salary DESC) FROM emp
```

```text
λt. Σ_e emp(e) · [t ≡ (e.name, Count(λy. emp(y) · [y ≺ e]) + 1)]

y ≺ e  =  (y.salary IS NULL AND e.salary IS NOT NULL) OR y.salary > e.salary
```

| `e` | rows before, `y ≺ e` | `RANK()` |
|---|---|---|
| bob, 200 | none | 1 |
| ann, 100 | bob | 2 |
| dee, 80 | bob, ann | 3 |
| cy, 50 | bob, ann, dee | 4 |

With an `ORDER BY` in the window, an aggregate's default frame adds the condition
that `y` sorts before `e` or ties with it, which gives a running total.
**Positional functions** such as `ROW_NUMBER` and `LAG` give two copies of one row
different values, so their query ranges over the copies `c = 1, …, m` of each row.

### 6.8 Values

```sql
SELECT name, CASE WHEN salary >= 100 THEN 'high' ELSE 'low' END FROM emp
```

```text
λt. Σ_e emp(e) · [t ≡ (e.name, CASE WHEN e.salary >= 100 THEN 'high' ELSE 'low' END)]
```

A `CASE` is a value inside the term, which each row computes, giving `(ann, high)`,
`(bob, high)`, `(cy, low)`, `(dee, low)`. Arithmetic, casts, string and date
functions are values in the same way. A function given no meaning is
**uninterpreted**. It is a function of its arguments, and nothing more is assumed
of it.

## 7. Why the algebra proves equivalence

### 7.1 Equivalence

Two queries `Q1` and `Q2` are **equivalent** when, on every database `D` that
meets the schema, they return the same bag.

```text
Q1 ≡ Q2   iff   for every D and every row t,   Q1_D(t) = Q2_D(t)
```

There are infinitely many databases, so no amount of testing proves this. A test
shows equality on one database; a proof must cover them all.

The algebra makes a proof possible. A term is a formula over the tables, which are
variables `emp(·)`, `dept(·)`. An equation between terms derived by laws that hold
for **every** value of those variables holds on every database. Proving
equivalence becomes rewriting one term into the other.

### 7.2 The laws

The laws are those of the semiring `ℕ` (§2.1) and the U-semiring's axioms (§3.3),
with what SQL adds.

- **0/1 values form a Boolean algebra**, with `[b]·[b] = [b]`, and `[a AND b] = [a]·[b]`.
  Negation follows the three-valued rules of §5.
- **Aggregates respect sums.** `Count`, `Sum`, `Min` and `Max` of `B₁ + B₂` combine
  their values on `B₁` and on `B₂`, as `Count` adds them and `Max` takes the
  greater; for `Sum`, `Min` and `Max` the NULL of an empty bag is the unit. `Avg`
  does not combine so.
- **The schema's constraints hold on every database.** A key `K` of `R` makes rows
  unique, `R(x) · R(y) · [x.K = y.K] = R(x) · [x ≡ y]` for a key never NULL, and so
  `R(x)` is 0 or 1; NOT NULL makes `R(x) · [x.c IS NULL] = 0`; foreign keys and
  `CHECK`s hold likewise.

### 7.3 Flattening a derived table

```sql
Q1:  SELECT dept FROM emp WHERE salary > 90
Q2:  SELECT dept FROM (SELECT * FROM emp WHERE salary > 90) v
```

`Q2` reads its rows from a nested query `F`.

```text
F  = λx. Σ_e emp(e) · [e.salary > 90] · [x ≡ e]
Q2 = λt. Σ_x F(x) · [t ≡ (x.dept)]
```

| Step | Law | Term |
|---|---|---|
| `Q2` | | `λt. Σ_x F(x) · [t ≡ (x.dept)]` |
| apply `F` to `x` | the meaning of `λ` | `λt. Σ_x (Σ_e emp(e) · [e.salary > 90] · [x ≡ e]) · [t ≡ (x.dept)]` |
| pull `Σ_e` out | sums are linear | `λt. Σ_x Σ_e emp(e) · [e.salary > 90] · [x ≡ e] · [t ≡ (x.dept)]` |
| replace `x` by `e` | sums commute; one point | `λt. Σ_e emp(e) · [e.salary > 90] · [t ≡ (e.dept)]` |

The last term is `Q1`, so `Q1 ≡ Q2` on every database. The variable `x` was bound
to exactly one value, `e`, so its sum disappeared. The same steps flatten every
derived table, CTE and view.

### 7.4 A proof that needs a key

```sql
Q1:  SELECT dept FROM emp WHERE salary > 90
Q3:  SELECT e.dept FROM emp e
     WHERE e.id IN (SELECT f.id FROM emp f WHERE f.salary > 90)
```

The first term follows from §6.4 and the one-point law on the subquery's output row.

| Step | Law | Term |
|---|---|---|
| `Q3` | | `λt. Σ_e emp(e) · ‖Σ_f emp(f) · [f.salary > 90] · [e.id = f.id]‖ · [t ≡ (e.dept)]` |
| move `emp(e)` inside | `emp(e)` is 0 or 1, and `a · ‖s‖ = ‖a · s‖` for such `a` | `λt. Σ_e ‖Σ_f emp(e) · emp(f) · [e.id = f.id] · [f.salary > 90]‖ · [t ≡ (e.dept)]` |
| `f` is `e` | `id` is a key | `λt. Σ_e ‖Σ_f emp(e) · [e ≡ f] · [f.salary > 90]‖ · [t ≡ (e.dept)]` |
| remove `Σ_f` | one point | `λt. Σ_e ‖emp(e) · [e.salary > 90]‖ · [t ≡ (e.dept)]` |
| remove `‖·‖` | `‖x‖ = x` for `x` 0 or 1 | `λt. Σ_e emp(e) · [e.salary > 90] · [t ≡ (e.dept)]` |

Again the last term is `Q1`. The proof used the schema. Without the key on `id`,
the third step has no law to stand on.

### 7.5 Normal forms

The proofs above follow one pattern. They push sums and `+` outward, substitute
equalities, and remove bound variables. Done systematically, these laws rewrite every
term into a **normal form**, a sum of products.

```text
λt. P₁ + P₂ + … + Pₙ        each Pᵢ = Σ_x f₁ · f₂ · … · fₖ
```

```mermaid
flowchart TD
    bag["λt. P₁ + … + Pₙ<br/>a sum of summands"] --> P1["P₁ = Σ_x f₁ · … · fₖ<br/>a sum over variables of a product"]
    bag --> Pn["Pₙ"]
    P1 --> atom["table atom<br/>R(x)"]
    P1 --> cond["condition<br/>[φ]"]
    P1 --> def["definition<br/>[x.c ≡ v]"]
    P1 --> sub["term over a sub-bag B<br/>‖B‖, UNot(B), ∸, min,<br/>aggregate, scalar subquery"]
    sub --> B["B: a normal form again"]
```

UDP decides equivalence by bringing both queries to this form and matching their
summands one to one, up to a renaming of the variables and the schema's
constraints. Equivalence of SQL queries is undecidable in general, so every such
procedure is incomplete, and some equivalent pairs it cannot prove.

### 7.6 Where a proof stops

Change one column in `Q3`, and compare in `dept` instead of `id`.

```sql
Q1:  SELECT dept FROM emp WHERE salary > 90
Q4:  SELECT e.dept FROM emp e
     WHERE e.dept IN (SELECT f.dept FROM emp f WHERE f.salary > 90)
```

The proof of §7.4 breaks at its third step, because `dept` is not a key, so `f` need not be
`e`. On the running database the two queries still agree, both returning `(10)`
twice. Add one employee, `eve`, in department 10 with salary 50.

| `e` | `Q1`, `[e.salary > 90]` | `Q4`, some `f` with `f.dept = e.dept` and `f.salary > 90` |
|---|---|---|
| ann, 10, 100 | 1 | 1 (ann, bob) |
| bob, 10, 200 | 1 | 1 (ann, bob) |
| cy, 20, 50 | 0 | 0 |
| dee, NULL, 80 | 0 | 0 |
| **eve, 10, 50** | **0** | **1 (ann, bob)** |

`Q1` returns `(10)` twice and `Q4` three times. The queries are not equivalent, and
this database is a **counterexample** that shows it.

A failed proof does not tell which. The queries may differ, or the laws may not
reach far enough. A counterexample settles it. Finding one, by building databases
that exercise every way a query can evaluate, is the subject of
[Branches and coverage](coverage.md).

## 8. Further reading

- T. J. Green, G. Karvounarakis, V. Tannen. *Provenance Semirings.* PODS 2007.
- F. Geerts, A. Poggi. *On Database Query Languages for K-relations.* Journal of
  Applied Logic 8(2), 2010.
- Y. Amsterdamer, D. Deutch, V. Tannen. *Provenance for Aggregate Queries.* PODS
  2011.
- S. Chu, K. Weitz, A. Cheung, D. Suciu. *HoTTSQL: Proving Query Rewrites with
  Univalent SQL Semantics.* PLDI 2017.
- S. Chu, B. Murphy, J. Roesch, A. Cheung, D. Suciu. *Axiomatic Foundations and
  Algorithms for Deciding Semantic Equivalences of SQL Queries.* PVLDB 11(11), 2018.
