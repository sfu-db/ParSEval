# Schemas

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

## Functions

A function declared by `CREATE FUNCTION` has no meaning in ParSEval. Without a
connection, a difference that depends on its value is `UNKNOWN`; with one, the
database system gives its values. To give a function a meaning in Python, see
[Your own dialects and functions](extending.md#functions-of-your-own).
