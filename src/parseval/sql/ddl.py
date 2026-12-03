"""`CREATE TABLE`, `ALTER TABLE … ADD` and `CREATE FUNCTION` statements to a
`Schema` (design/uexpr.md §5.8, §9).

A constraint is read into the same fields of a table whether the DDL states it on
a column, on the table, or with `ALTER TABLE … ADD`, so a fact has one
representation whichever way the DDL states it. A schema parseval cannot read
raises `SchemaError` (design/api.md §2).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import DialectType
from sqlglot.errors import ErrorLevel, ParseError, TokenError
from sqlglot.optimizer.qualify import qualify

from parseval.ir.binding import abstract, fresh
from parseval.ir.sorts import INT, STRING, ScalarSort
from parseval.ir.specs import (
    BuiltinFunction,
    Column,
    ForeignKey,
    Function,
    Schema,
    SchemaError,
    Table,
)
from parseval.ir.structure import disjunction
from parseval.ir.terms import EQ3, GTE3, Attr, Const, FVar, Lam, NullSafeEQ, Term
from parseval.sql.canonical import mapping, prepare
from parseval.sql.catalog import UserFunction, declared_name, key
from parseval.sql.coercion import cast
from parseval.sql.datatypes import ENUMS, UNSIGNED, sort_of
from parseval.sql.dialects import dialect_of
from parseval.sql.errors import QueryError, UnsupportedError
from parseval.sql.expressions import Context, Expressions
from parseval.sql.names import Namespace, function_name, normalize

# Column constraints that only affect INSERT or presentation. A collation or a
# character set changes how strings compare and sort: unsupported, as any other.
_IGNORED = (
    exp.DefaultColumnConstraint,
    exp.AutoIncrementColumnConstraint,
    exp.GeneratedAsIdentityColumnConstraint,
    exp.CommentColumnConstraint,
    exp.OnUpdateColumnConstraint,
)


def _expect_referenced_keys(tables: tuple[Table, ...]) -> None:
    """Each foreign key references a key, as the dialect requires (design/dialects.md
    §2)."""
    keys = {t.name: {frozenset(key) for key in t.keys} for t in tables}
    for table in tables:
        for fk in table.foreign_keys:
            if frozenset(fk.references) not in keys.get(fk.table, set()):
                raise SchemaError(
                    f"Schema: foreign key {'.'.join(table.name)}{fk.columns} must "
                    f"reference a key of {'.'.join(fk.table)}, got {fk.references}"
                )


def read_schema(
    ddl: str, dialect: DialectType = None, functions: Sequence[UserFunction] = ()
) -> Schema:
    """Read the `CREATE TABLE` statements of `ddl`, the constraints that `ALTER
    TABLE … ADD` adds to them, the signatures of `CREATE FUNCTION`, the meanings of
    `dialect`'s built-ins (design/dialects.md §3.2), and the caller's `functions`,
    each declared as `CREATE FUNCTION` declares and meant by its `evaluate` (§3.4). Names are normalized for
    `dialect`; an unqualified table belongs to the dialect's default schema; a foreign
    key without columns references the primary key. DDL that sqlglot does not parse,
    or that the translation does not read or rejects, as a type or a CHECK, raises
    `SchemaError` (design/api.md §2)."""
    try:
        return _read(ddl, dialect, functions)
    except (TokenError, ParseError, QueryError, UnsupportedError) as error:
        raise SchemaError(str(error)) from error


def _read(ddl: str, dialect: DialectType, given: Sequence[UserFunction]) -> Schema:
    namespace = Namespace.of(dialect)
    drafts: dict[tuple[str, ...], _Draft] = {}
    functions: list[Function] = []
    for statement in sqlglot.parse(ddl, read=dialect):
        if statement is None:
            continue
        statement = normalize(statement, dialect)
        if isinstance(statement, exp.Alter):
            _alter(statement, drafts, namespace)
            continue
        if isinstance(statement, exp.Create) and statement.kind == "FUNCTION":
            function = _function(statement, namespace, dialect)
            if function is not None:
                functions.append(function)
            continue
        draft = _Draft.read(statement, namespace, dialect)
        if draft.name in drafts:
            raise SchemaError(f"Table {'.'.join(draft.name)} is created twice")
        drafts[draft.name] = draft
    primary_keys = {name: draft.primary_key for name, draft in drafts.items()}
    tables = tuple(draft.build(primary_keys) for draft in drafts.values())
    rules = dialect_of(dialect)
    if not rules.keyless_references:
        _expect_referenced_keys(tables)
    builtins = list(rules.builtins)
    for user in given:
        function = _user_function(user, namespace, dialect)
        functions.append(function)
        builtins.append(BuiltinFunction(function, user.evaluate, None, user.strict))
    return Schema(tables, tuple(functions), tuple(builtins), _named(dialect))


def _sort(written: str, dialect: DialectType) -> ScalarSort:
    """The sort of the SQL type `written` in `dialect`."""
    return sort_of(exp.DataType.build(written, dialect=dialect))


def _user_function(
    user: UserFunction, namespace: Namespace, dialect: DialectType
) -> Function:
    """The signature of the caller's function `user` (design/dialects.md §3.4), named
    as a query's call of it is read: its name parsed as a call, so a function
    sqlglot knows is named by sqlglot (`declared_name`) and every spelling of it is
    one name. sqlglot's arity checks are ignored there, since its class for the name
    is all that is read. A name whose calls the dialect's catalog reads, or a
    volatile one, would never reach `user`'s meaning, and raises `SchemaError`."""
    params = tuple(_sort(t, dialect) for t in user.params)
    nulls = ", ".join("NULL" for _ in params)
    statement = sqlglot.parse_one(
        f"SELECT {user.name}({nulls})", read=dialect, error_level=ErrorLevel.IGNORE
    )
    call = statement.expressions[0]
    rules = dialect_of(dialect)
    if key(call) in rules.functions or isinstance(call, rules.volatile):
        raise SchemaError(
            f"function {user.name}: the dialect reads its calls as "
            f"{declared_name(call)}"
        )
    named = namespace.complete((function_name(declared_name(call), dialect),))
    return Function(named, params, _sort(user.returns, dialect))


def _named(dialect: DialectType) -> str:
    """The name of the sqlglot dialect `dialect`, as the schema records it; "" for
    sqlglot's default (design/dialects.md §2)."""
    if dialect is None or isinstance(dialect, str):
        return dialect or ""
    found = dialect if isinstance(dialect, type) else type(dialect)
    return found.__name__.lower()


def _function(
    statement: exp.Create, namespace: Namespace, dialect: DialectType
) -> Function | None:
    """The signature `CREATE FUNCTION` declares, its name folded as the dialect folds
    a function's (`function_name`), or None for a VOLATILE function (PostgreSQL's
    default), which is not a function of its arguments (design/uexpr.md §5.8). The
    body is not read. A name the dialect's catalog reads is declared as any other:
    its calls are the catalog's (design/dialects.md §3)."""
    properties = statement.args.get("properties")
    found = {type(p): p for p in (properties.expressions if properties else [])}
    stability = found.get(exp.StabilityProperty)
    if stability is None or stability.name.upper() == "VOLATILE":
        return None
    returns = found[exp.ReturnsProperty]
    if returns.args.get("is_table") or not isinstance(returns.this, exp.DataType):
        raise SchemaError(f"table function: {statement.sql()}")
    definition = statement.this
    params = tuple(
        sort_of(
            param.args["kind"]
            if isinstance(param, exp.ColumnDef)
            else exp.DataType.build(param.name, dialect=dialect)
        )
        for param in definition.expressions
    )
    *qualifier, written = namespace.path(definition.this)
    named = (*qualifier, function_name(written, dialect))
    return Function(named, params, sort_of(returns.this))


def _alter(
    statement: exp.Alter, drafts: dict[tuple[str, ...], _Draft], namespace: Namespace
) -> None:
    """`ALTER TABLE [ONLY] t ADD [CONSTRAINT n] <table constraint>`, read like the
    same constraint in `CREATE TABLE`. `ONLY` concerns inheritance only."""
    if statement.args.get("kind") != "TABLE":
        raise SchemaError(f"statement: {statement.sql()}")
    name = namespace.path(statement.this)
    draft = drafts.get(name)
    if draft is None:
        raise SchemaError(
            f"ALTER TABLE {'.'.join(name)}: the table is not created before"
        )
    for action in statement.args.get("actions") or []:
        if not isinstance(action, exp.AddConstraint):
            raise SchemaError(f"ALTER TABLE action: {action.sql()}")
        draft.add_constraints(action.expressions)


@dataclass
class _Draft:
    """A table being read; foreign keys may name the referenced columns later."""

    name: tuple[str, ...]
    # The table's columns, without its constraints.
    table: Table
    namespace: Namespace
    dialect: DialectType
    primary_key: tuple[str, ...] = ()
    unique: list[tuple[str, ...]] = field(default_factory=list)
    foreign_keys: list[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = (
        field(default_factory=list)
    )
    checks: list[Lam] = field(default_factory=list)

    @classmethod
    def read(
        cls, statement: exp.Expr, namespace: Namespace, dialect: DialectType
    ) -> _Draft:
        if not (
            isinstance(statement, exp.Create)
            and statement.kind == "TABLE"
            and isinstance(statement.this, exp.Schema)
        ):
            raise SchemaError(f"statement: {statement.sql()}")
        definitions = statement.this.expressions
        columns = [
            _column(item) for item in definitions if isinstance(item, exp.ColumnDef)
        ]
        name = namespace.path(statement.this.this)
        draft = cls(name, Table(name, tuple(columns)), namespace, dialect)
        draft._read_constraints(definitions)
        return draft

    def _read_constraints(self, definitions: list[exp.Expr]) -> None:
        row, expressions = self._row()
        for item in definitions:
            if isinstance(item, exp.ColumnDef):
                self._column_constraints(item, row, expressions)
            else:
                self._table_constraint(item, row, expressions)

    def add_constraints(self, constraints: list[exp.Expr]) -> None:
        """Table constraints added after `CREATE TABLE`."""
        row, expressions = self._row()
        for item in constraints:
            self._table_constraint(item, row, expressions)

    def _row(self) -> tuple[FVar, Expressions]:
        """A row variable for CHECKs, and expressions that read its columns."""
        row = fresh(self.table.row_sort, self.name[-1])
        return row, Expressions(_RowContext(self, row), dialect_of(self.dialect))

    def attr(self, row: FVar, name: str) -> Term:
        if name not in {column.name for column in self.table.columns}:
            raise SchemaError(f"Table {'.'.join(self.name)} has no column {name!r}")
        return Attr(row, self.table.index(name))

    def prepared(self, expression: exp.Expr) -> exp.Expr:
        """`expression`, of a CHECK or a generated column, prepared as a query over the
        table is: canonicalized and typed with the dialect's typing over the table's
        columns as declared (design/uexpr.md §9)."""
        name = self.name[-1]
        tables = mapping((Table((name,), self.table.columns),), self.dialect)
        query = exp.select(expression.copy()).from_(exp.table_(name, quoted=True))
        # An unknown column is left to `attr`, as in a CHECK that reads none.
        qualified = qualify(
            query, dialect=self.dialect, schema=tables, validate_qualify_columns=False
        )
        rules = dialect_of(self.dialect)
        typed = prepare(qualified, self.dialect, tables, rules.expression_metadata)
        found: exp.Expr = typed.expressions[0].unalias()
        return found

    def _column_constraints(
        self, item: exp.ColumnDef, row: FVar, expressions: Expressions
    ) -> None:
        name = item.name
        value = self.attr(row, name)
        sort = self.table.column(name).sort
        kind = item.args["kind"]
        if kind.this in UNSIGNED:
            self.checks.append(abstract(row, GTE3(value, cast(Const(0, INT), sort))))
        if kind.this in ENUMS:
            tests = [
                EQ3(value, Const(label.name, STRING)) for label in kind.expressions
            ]
            self.checks.append(abstract(row, disjunction(tests)))
        for constraint in item.constraints:
            match constraint.args["kind"]:
                case exp.NotNullColumnConstraint():
                    pass  # read with the column
                case exp.PrimaryKeyColumnConstraint():
                    self._set_primary_key((name,))
                case exp.UniqueColumnConstraint():
                    self.unique.append((name,))
                case exp.CheckColumnConstraint(this=condition):
                    typed = self.prepared(condition)
                    self.checks.append(abstract(row, expressions.condition(typed)))
                case exp.Reference() as reference:
                    self.foreign_keys.append(
                        ((name,), *_referenced(reference, self.namespace))
                    )
                case exp.ComputedColumnConstraint(this=computed):
                    typed = self.prepared(computed)
                    stored = cast(expressions.translate(typed, sort), sort)
                    self.checks.append(abstract(row, NullSafeEQ(value, stored)))
                case ignored if isinstance(ignored, _IGNORED):
                    pass
                case other:
                    raise SchemaError(f"column constraint {other.sql()}")

    def _table_constraint(
        self, item: exp.Expr, row: FVar, expressions: Expressions
    ) -> None:
        match item:
            case exp.Constraint(expressions=inner):
                for constraint in inner:
                    self._table_constraint(constraint, row, expressions)
            case exp.PrimaryKey(expressions=names):
                self._set_primary_key(tuple(name.name for name in names))
            case exp.UniqueColumnConstraint(this=exp.Schema(expressions=names)):
                self.unique.append(tuple(name.name for name in names))
            case exp.ForeignKey(expressions=names):
                columns = tuple(name.name for name in names)
                self.foreign_keys.append(
                    (columns, *_referenced(item.args["reference"], self.namespace))
                )
            case exp.CheckColumnConstraint(this=condition):
                typed = self.prepared(condition)
                self.checks.append(abstract(row, expressions.condition(typed)))
            case other:
                raise SchemaError(f"table constraint {other.sql()}")

    def _set_primary_key(self, columns: tuple[str, ...]) -> None:
        if self.primary_key:
            raise SchemaError(f"Table {'.'.join(self.name)}: more than one primary key")
        self.primary_key = columns

    def build(self, primary_keys: dict[tuple[str, ...], tuple[str, ...]]) -> Table:
        foreign_keys = []
        for columns, table, references in self.foreign_keys:
            if not references:
                references = primary_keys.get(table, ())
                if not references:
                    raise SchemaError(
                        f"Table {'.'.join(self.name)}: foreign key {columns} references {'.'.join(table)}, "
                        "which has no primary key"
                    )
            foreign_keys.append(ForeignKey(columns, table, references))
        return Table(
            self.name,
            self.table.columns,
            self.primary_key,
            tuple(self.unique),
            tuple(foreign_keys),
            tuple(self.checks),
        )


@dataclass(frozen=True)
class _RowContext(Context):
    """A CHECK or generated column: it reads the columns of one row of its table."""

    draft: _Draft
    row: FVar

    def column(self, node: exp.Column) -> Term:
        return self.draft.attr(self.row, node.name)


def _column(item: exp.ColumnDef) -> Column:
    kind = item.args.get("kind")
    if not isinstance(kind, exp.DataType):
        raise SchemaError(f"column without a type: {item.sql()}")
    nullable = not any(
        isinstance(c.args["kind"], exp.NotNullColumnConstraint)
        and not c.args["kind"].args.get("allow_null")
        for c in item.constraints
    )
    return Column(item.name, sort_of(kind), nullable)


def _referenced(
    reference: exp.Reference, namespace: Namespace
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The referenced table and columns; no columns means its primary key."""
    target = reference.this
    if isinstance(target, exp.Schema):
        return namespace.path(target.this), tuple(
            name.name for name in target.expressions
        )
    if isinstance(target, exp.Table):
        return namespace.path(target), ()
    raise SchemaError(f"reference {reference.sql()}")
