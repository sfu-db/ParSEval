# Schemas and functions

## Schema input

The schema is a string of DDL statements in the given dialect. Three forms are read:

- **`CREATE TABLE`** with explicit columns: their types, `NOT NULL`, `CHECK`, and
  column or table `PRIMARY KEY`, `UNIQUE` and `FOREIGN KEY` constraints. `DEFAULT`,
  auto-increment, identity, `ON UPDATE` and comments are accepted and ignored.
- **`ALTER TABLE ... ADD [CONSTRAINT name]`** for a key, a foreign key or a `CHECK` on
  a table created earlier in the string.
- **`CREATE FUNCTION`** for the signature of a function that is not `VOLATILE`. Its
  body is not read.

A foreign key without columns references the primary key, and an unqualified table
belongs to the dialect's default schema (`main` in SQLite, `public` in PostgreSQL).
Any other statement raises `SchemaError`.

```python
schema = """
CREATE TABLE users (
    id INT PRIMARY KEY,
    name VARCHAR(50) NOT NULL,
    age INT CHECK (age >= 0)
);
CREATE TABLE orders (
    id INT PRIMARY KEY,
    user_id INT,
    total DECIMAL(10, 2)
);
ALTER TABLE orders ADD CONSTRAINT fk_orders_user
    FOREIGN KEY (user_id) REFERENCES users (id);
"""
```

Every generated database meets the schema: keys are unique, foreign keys reference
existing rows, and `NOT NULL` and `CHECK` constraints hold.

## Your own functions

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

`UserFunction(name, params, returns, evaluate, strict=True)`:

- **`name`**: the function's name as SQL calls it.
- **`params`, `returns`**: the SQL types of its parameters and result, in the dialect.
- **`evaluate`**: a Python function of the argument values. A decimal arrives as a
  `fractions.Fraction`, a date as a `datetime.date`.
- **`strict`**: when true, the function is NULL wherever an argument is NULL, and
  `evaluate` is not called there.

A function declared by `CREATE FUNCTION` with no `UserFunction` has no meaning in
ParSEval. Without a connection, a difference that depends on its value is `UNKNOWN`;
with one, the database system gives its values.
