# Database systems and dialects

## Dialects

Every call takes a `dialect`: `"sqlite"`, `"postgres"` or `"mysql"`. The schema and
the queries are read in it, and ParSEval gives them the meaning that system gives
them:

- **Each system's built-in functions, casts and rounding.** A string, date or
  numeric function, a `CAST` and a `ROUND` compute what the system computes.
- **SQLite** keeps dates and times as text, compares by type affinity, treats
  Booleans as integers, and reads text as a number or a date the way SQLite does.
- **MySQL** has its own division and decimal precision, compares strings by their
  code points under a binary collation, treats Booleans as integers, and reads text
  as a number the way MySQL does.
- **PostgreSQL** is the base: typed, strict, with SQL's standard semantics.

Any other dialect sqlglot knows, and one you define, reads with PostgreSQL's meaning;
see [Your own dialects and functions](extending.md).

SQL that ParSEval does not translate gives the `UNKNOWN` verdict with the reason in
`error`, or raises `UnsupportedError` from `instantiate_db` and `coverage`.

## Connections

A `connection` is the URL of a database system of the same dialect:

| Dialect | URL |
|---|---|
| `sqlite` | `sqlite://` (in memory) or `sqlite:///path/to/file.db` |
| `postgres` | `postgresql://user:password@host:5432/db` |
| `mysql` | `mysql://user:password@host:3306/db` |

`disprove` and `instantiate_db` take a connection optionally; `coverage` needs one.
Each call opens one connection and closes it when it returns.

With a connection:

- **`disprove` lets the system decide.** Both queries are first run on an empty
  database; a query the system rejects there is `SYNTAX_ERROR`. Each counterexample
  is then loaded into the system and both queries run on it. It counts only if the
  system returns different rows, so a difference that depends on how the system
  breaks ties is settled by the system itself.
- **The system's clock is used.** A query that reads the current date or time is
  evaluated at the system's moment.
- **The system gives values ParSEval does not model.** A function with no meaning in
  ParSEval is asked of the system for the arguments a search needs.
- **`instantiate_db` runs the query** on each generated database and returns its
  rows.
- **`coverage` reads the database as it is.** Nothing is loaded or written, and a
  SQLite file is opened read only.

`disprove` and `instantiate_db` load their databases into the system using the
schema's DDL, so the DDL must be valid there too. A schema the system rejects raises
`DDLError`.
