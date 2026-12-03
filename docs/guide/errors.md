# Errors

Every fault in the input raises one of a few errors, all subclasses of
`ParsevalError`, each with a message that names the fault. Catch `ParsevalError` to
tell a fault in the input from a bug in ParSEval, which is any other exception.

| Error | Raised when |
|---|---|
| `SchemaError` | ParSEval cannot read the schema: it does not parse, it is invalid (a table or column twice, two primary keys, a foreign key to a non-key), or it uses DDL ParSEval does not translate |
| `DDLError` | with a connection, the database system rejects the schema; the message is the system's |
| `QueryError` | a query is not a query: it does not parse, is not one statement, names a table or column the schema lacks, or its parts do not fit, as the arms of a `UNION` of different widths |
| `UnsupportedError` | a query is valid SQL whose meaning ParSEval does not model |

A fault in the schema ends any call. A fault in a query is a verdict of `disprove`
rather than an exception: `QueryError` becomes `SYNTAX_ERROR` and `UnsupportedError`
becomes `UNKNOWN`, each with the message in `error`. `instantiate_db` and `coverage`
raise both.

```python
from parseval import ParsevalError, SchemaError, instantiate_db

try:
    suite = instantiate_db(sql, ddl, "mysql")
except SchemaError as error:
    print("fix the schema:", error)
except ParsevalError as error:
    print("fix the query:", error)
```

All five errors can be imported from `parseval`.
