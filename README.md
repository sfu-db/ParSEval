# parseval

Decide whether two SQL queries are equivalent: a proof when they are, a database on
which they differ when they are not (`docs/roadmap.md`, `docs/api.md`).

```python
from parseval import Verdict, disprove, instantiate_db

ddl = "CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)"
result = disprove(
    "SELECT name FROM users WHERE age > 25",
    "SELECT name FROM users WHERE age >= 25",
    ddl,
    "mysql",
)
assert result.verdict is Verdict.NEQ
print(result.inserts)   # the counterexample as INSERT statements
print(result.results)   # each query's rows on it

suite = instantiate_db("SELECT name FROM users WHERE age > 25", ddl, "sqlite")
print(suite.inserts[-1])
```

`Verdict.EQ` is a proof; `UNKNOWN` is neither proved nor refuted, or a query parseval
does not translate; `SYNTAX_ERROR` is a query that does not parse, is not one
statement, or names a column the schema lacks. Dialects: `sqlite`, `postgres`,
`mysql` (`docs/dialects.md`).
