# Your own dialects and functions

ParSEval gives SQL the meaning that SQLite, PostgreSQL or MySQL gives it. This page
shows how to read SQL written for another system, and how to give a meaning to a
function ParSEval does not know.

## Other dialects

`dialect` may be any dialect [sqlglot](https://sqlglot.com) knows, such as
`"duckdb"`, `"bigquery"` or `"snowflake"`:

```python
disprove(q1, q2, schema, "duckdb")
```

- **The syntax is the dialect's.** The schema and the queries are parsed as sqlglot
  parses that dialect: its quoting, its types, its spellings of functions. A function
  sqlglot recognizes under another name has the meaning ParSEval gives that function.
- **The meaning is PostgreSQL's.** Types, comparisons, Booleans, integer division and
  the built-in functions mean what they mean in PostgreSQL. Where your system differs,
  as one that treats Booleans as integers, a counterexample ParSEval finds may not
  tell the queries apart there.
- **Division by zero follows sqlglot.** Where sqlglot's dialect says `x / 0` is NULL,
  ParSEval reads it as NULL; elsewhere the query fails on that row.
- **No connection.** A connection must be to a system of the query's dialect (see
  [Connections](systems.md#connections)), so another dialect is used without one.

## A dialect of your own

Where sqlglot reads your system's SQL otherwise than the system does, or has no
dialect for it, define one as sqlglot does: subclass a sqlglot dialect. sqlglot
registers it under its class name in lower case, and ParSEval reads with it under
that name.

```python
from sqlglot import exp
from sqlglot.dialects.postgres import Postgres

from parseval import disprove


class Acme(Postgres):
    class Parser(Postgres.Parser):
        FUNCTIONS = {**Postgres.Parser.FUNCTIONS, "STRLEN": exp.Length.from_arg_list}


result = disprove(
    "SELECT id FROM users WHERE STRLEN(name) > 3",
    "SELECT id FROM users WHERE name <> ''",
    "CREATE TABLE users (id INT PRIMARY KEY, name TEXT)",
    "acme",
)
assert result.verdict == "NEQ"   # a user named 'a' tells them apart
```

- **Map your system's spellings onto sqlglot's expressions.** `STRLEN` is parsed as
  sqlglot's `Length`, so it has the meaning of `LENGTH`. A dialect's tokenizer,
  parser and generator are overridden the same way; see sqlglot's
  [dialect documentation](https://sqlglot.com/sqlglot/dialects/dialect.html).
- **Its settings are read.** ParSEval reads three settings of a sqlglot dialect:
  `SAFE_DIVISION` (whether division by zero is NULL), `NULL_ORDERING` (where NULLs
  sort) and `NORMALIZATION_STRATEGY` (how unquoted names are folded).
- **The meaning is PostgreSQL's,** as for any other dialect. This holds for a
  subclass of sqlglot's `SQLite` or `MySQL` too: ParSEval's meanings for those systems
  belong to sqlglot's own classes, not to their subclasses.
- **Meanings are added as functions.** What a dialect's types, comparisons, operators
  and built-ins mean is ParSEval's, written for each system and tested against it,
  and a caller does not replace it. What you add is the meaning of a function, below.

## Functions of your own

A query may call a function the dialect does not have. Give it a meaning in Python
with `UserFunction`, and ParSEval generates data for it and compares queries by what
it computes:

```python
from parseval import UserFunction, disprove

double = UserFunction("double_it", ("INT",), "INT", lambda x: 2 * x)
result = disprove(
    "SELECT name FROM users WHERE double_it(age) > 50",
    "SELECT name FROM users WHERE age > 20",
    "CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT)",
    "postgres",
    functions=(double,),
)
assert result.verdict == "NEQ"   # a user aged 21 tells them apart
```

`disprove`, `instantiate_db` and `coverage` all take `functions`.

`UserFunction(name, params, returns, evaluate, strict=True)`:

- **`name`**: the function's name as SQL calls it, without a schema.
- **`params`, `returns`**: the SQL types of its parameters and result, in the dialect.
- **`evaluate`**: a Python function of the argument values that returns the result.
- **`strict`**: when true, the function is NULL wherever an argument is NULL, and
  `evaluate` is not called there. When false, `evaluate` receives `None` for a NULL
  argument.

### Where a call's meaning comes from

A call takes its meaning from the first of these that gives one:

1. **The dialect**: ParSEval's meaning of the system's built-in function.
2. **Your `functions`**: the `UserFunction` of the call's name.
3. **The system**, with a connection: the value the system gives the call, asked for
   the arguments a search needs.
4. **None**: the function is uninterpreted. A difference that depends on its value
   is `UNKNOWN`, with the error "the difference reads an uninterpreted function".

### Values

`evaluate` receives each argument as the Python value of its SQL type, and returns
the result the same way, or `None` for NULL:

| SQL type | Python value |
|---|---|
| integer types | `int` |
| `DECIMAL`, `NUMERIC` | `fractions.Fraction` |
| `REAL`, `DOUBLE PRECISION`, `FLOAT` | `float` |
| text types | `str` |
| `BOOLEAN` | `bool` |
| `DATE` | `datetime.date` |
| `TIME` | `datetime.time` |
| `TIMESTAMP` | `datetime.datetime` |
| `TIMESTAMP WITH TIME ZONE` | `datetime.datetime` in UTC |

`evaluate` is called on whatever values a search tries, so it should be defined for
every value of its parameters' types. An exception it raises is not caught: it ends
the call to `disprove`, `instantiate_db` or `coverage`.

### Names

- **Calls are matched as the dialect matches them.** Unquoted names fold as the
  dialect folds them, so `DOUBLE_IT(age)` calls `double_it` in PostgreSQL.
- **A function sqlglot knows is one name.** Where sqlglot reads a function under
  several spellings, a `UserFunction` of one of them gives all of them its meaning.
- **Added, never replaced.** A name the dialect already gives a meaning, such as
  `LENGTH` or `ROUND`, raises `SchemaError` ("the dialect reads its calls as
  LENGTH"), as does a function with no fixed value, such as `RANDOM`. To give your
  system's own spelling a built-in's meaning, use [a dialect of your
  own](#a-dialect-of-your-own).
- **Each name once.** Give one `UserFunction` per name, and do not also declare it
  with `CREATE FUNCTION` in the schema: a signature declared twice raises
  `SchemaError`.

### With a connection

`disprove` and `instantiate_db` run the queries on the system, so the system must
have the function too. A query it rejects is `SYNTAX_ERROR`, as SQLite's "no such
function".

- **In PostgreSQL, declare it in the schema.** A `CREATE FUNCTION` with its
  body is loaded into the system with the rest of the DDL. ParSEval reads its
  signature (see [Schemas](schema.md)), and the system gives its values, so it needs
  no `UserFunction`:

    ```python
    schema = """
    CREATE TABLE users (id INT PRIMARY KEY, name TEXT, age INT);
    CREATE FUNCTION double_it(x INT) RETURNS INT IMMUTABLE
        LANGUAGE SQL AS $$ SELECT 2 * x $$;
    """
    disprove(q1, q2, schema, "postgres", connection="postgresql://...")
    ```

- **In SQLite and MySQL, use no connection.** A SQLite connection has only SQLite's
  own functions, and a MySQL `CREATE FUNCTION` is not yet loaded into the system, so
  give the meaning with a `UserFunction` and check the queries without one.
