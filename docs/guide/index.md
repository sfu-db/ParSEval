# User guide

The user guide introduces ParSEval's three functions, and the how-to guides that
apply to all of them. Each function reads a query or two, the schema as DDL, and the
dialect they are written in.

- **Tell two queries apart** with [`disprove()`](disprove.md): a database on which
  they return different rows, as `INSERT` statements.
- **Generate test databases** with [`instantiate_db()`](databases.md): a small suite
  that covers every branch of one query.
- **Measure coverage** with [`coverage()`](coverage.md): which branches of a query a
  database you already have exercises, asked of its own system.

```python
from parseval import coverage, disprove, instantiate_db
```

## How-to guides

- **Check on a database system** ([Database systems and dialects](systems.md)):
  confirm counterexamples and run generated databases on SQLite, PostgreSQL or MySQL.
- **Write the schema** ([Schemas](schema.md)): the DDL ParSEval reads and the
  constraints every generated database meets.
- **Add dialects and functions** ([Your own dialects and
  functions](extending.md)): read another system's SQL, and give your own functions a
  meaning in Python.
- **Handle errors** ([Errors](errors.md)): what each error says about the input.
