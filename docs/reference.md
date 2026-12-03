# API reference

Everything below is imported from `parseval`. Results are frozen dataclasses. A row
is a tuple of values, and a database is a dict from table name to its rows, a row
listed once per copy.

## Functions

### `disprove`

```python
disprove(q1: str, q2: str, schema: str, dialect: str,
         connection: str | None = None,
         functions: Sequence[UserFunction] = ()) -> RunResult
```

A database on which `q1` and `q2` differ, if one is found. See
[Checking two queries](guide/disprove.md).

### `instantiate_db`

```python
instantiate_db(sql: str, schema: str, dialect: str,
               connection: str | None = None,
               functions: Sequence[UserFunction] = ()) -> GenerationResult
```

A suite of databases covering the branches of `sql`. See
[Generating databases](guide/databases.md).

### `coverage`

```python
coverage(sql: str, schema: str, dialect: str, connection: str,
         functions: Sequence[UserFunction] = ()) -> CoverageResult
```

How many branches of `sql` the database at `connection` covers. See
[Coverage on a database](guide/coverage.md).

## Results

```python
Verdict = Literal["NEQ", "UNKNOWN", "SYNTAX_ERROR"]

class RunResult:
    verdict: Verdict
    error: str | None = None             # why the verdict is not NEQ
    proof: Counterexample | None = None  # the database that shows it

class Counterexample:
    tables: dict[str, list[tuple]]       # each table's rows
    results: tuple[list[tuple], list[tuple]] | None   # each query's rows on it
    inserts: str                         # its INSERT statements

class GenerationResult:
    databases: tuple[dict[str, list[tuple]], ...]     # the suite, empty first
    inserts: tuple[str, ...]             # each database's INSERT statements
    coverage: tuple[BranchStatus, ...]   # each branch of the query
    results: tuple[list[tuple] | str, ...] | None = None  # with a connection: the
                                         # query's rows on each, or the system's error

class BranchStatus:
    decision: str    # what decides the branch, e.g. "condition"
    outcome: str     # which outcome, e.g. "false"
    status: str      # "covered", "infeasible", "unproductive", "undecided",
                     # "missed" or "unreached"
    condition: str   # the branch's context, printed

class CoverageResult:
    branches: int
    covered: int
    unprobed: int
    rejected: int
    statuses: tuple[BranchCoverage, ...]

class BranchCoverage:
    decision: str
    outcome: str
    status: str             # "covered", "not covered", "unprobed" or "rejected"
    probe: str | None       # the branch as SQL, None where unprobed
    error: str | None = None   # why it is unprobed or rejected
```

`results` in a `Counterexample` is None only where, with a connection, the system
rejects a query on the counterexample; `error` then holds the system's message.

## Functions of your own

```python
class UserFunction:
    name: str                        # as SQL calls it
    params: tuple[str, ...]          # the parameters' SQL types
    returns: str                     # the result's SQL type
    evaluate: Callable[..., object]  # its value from the argument values
    strict: bool = True              # NULL at a NULL argument, without evaluating
```

See [Schemas and functions](guide/schema.md#your-own-functions).

## Errors

```python
class ParsevalError(Exception): ...         # any fault in the input
class SchemaError(ParsevalError): ...       # ParSEval cannot read the schema
class DDLError(ParsevalError): ...          # the system rejects the schema
class QueryError(ParsevalError): ...        # a query is not a query
class UnsupportedError(ParsevalError): ...  # a query ParSEval does not translate
```

See [Errors](guide/errors.md).
