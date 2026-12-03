"""Schemas and integrity constraints (design/uexpr.md §5.8), and the error of a schema
parseval cannot read (design/api.md §2)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, TypeVar

from parseval.ir.binding import check_scopes, free_vars
from parseval.ir.sorts import BOOL, ScalarSort, TupleSort, same_family
from parseval.ir.terms import Lam, Rel, SortError, Term

if TYPE_CHECKING:
    from parseval.ir.eval import Value

_V = TypeVar("_V")


class ParsevalError(Exception):
    """An input that parseval, or the database system it checks against, cannot
    take: the base of the errors the public API raises (design/api.md §2)."""


class SchemaError(ParsevalError):
    """parseval cannot read the schema: its DDL does not parse, is invalid, or is
    not translated (design/api.md §2)."""


@dataclass(frozen=True, slots=True)
class Column:
    name: str
    sort: ScalarSort
    nullable: bool = True


@dataclass(frozen=True, slots=True)
class ForeignKey:
    """`columns` reference `references` of the table at path `table` (MATCH SIMPLE)."""

    columns: tuple[str, ...]
    table: tuple[str, ...]
    references: tuple[str, ...]

    def key(self, table: Table, row: tuple[_V, ...]) -> tuple[_V, ...]:
        """The values of `row`, a row of the referencing `table`, at `columns`."""
        return tuple(row[table.index(c)] for c in self.columns)

    def referenced(self, parent: Table, row: tuple[_V, ...]) -> tuple[_V, ...]:
        """The values of `row`, a row of the referenced table `parent`, at
        `references`: the key a row's `key` must equal."""
        return tuple(row[parent.index(c)] for c in self.references)

    def __post_init__(self) -> None:
        if not self.columns or len(self.columns) != len(self.references):
            raise SchemaError(
                f"ForeignKey: {self.columns} and {self.references} must be non-empty "
                "and of equal length"
            )


@dataclass(frozen=True, slots=True)
class Function:
    """The signature of a user-defined function (design/uexpr.md §5.8, §5.9): its
    qualified path, and its parameter and result sorts. Calls to it are
    uninterpreted."""

    name: tuple[str, ...]
    params: tuple[ScalarSort, ...]
    result: ScalarSort


@dataclass(frozen=True, slots=True)
class BuiltinFunction:
    """A dialect's built-in (design/uexpr.md §5.11; design/dialects.md §3.2): `function`,
    its name and signature, which the translator reads, a call being the
    `UninterpretedFunc` of its name; and its meaning, which only `generate` reads:
    `evaluate` its value from the argument values; `encode`, given a solver and the
    arguments' solver values, the same in SMT; `strict`, NULL when an argument is,
    without evaluating. Only a strict built-in has an `encode`: its NULL part is then
    its arguments'."""

    function: Function
    evaluate: Callable[..., Value]
    encode: Callable[..., Any] | None = None
    strict: bool = True

    def __post_init__(self) -> None:
        if self.encode is not None and not self.strict:
            raise ValueError(f"BuiltinFunction {self.name}: an encode needs strict")

    @property
    def name(self) -> str:
        """The name of its calls' `UninterpretedFunc`."""
        return ".".join(self.function.name)

    @property
    def result(self) -> ScalarSort:
        return self.function.result


@dataclass(frozen=True, slots=True)
class Table:
    """A base table, named by its qualified path such as `("public", "t")`.
    Primary-key columns are made NOT NULL. A CHECK constraint is a
    closed `Lam(row_sort, Bool term)` without `Rel`."""

    name: tuple[str, ...]
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...] = ()
    unique: tuple[tuple[str, ...], ...] = ()
    foreign_keys: tuple[ForeignKey, ...] = ()
    checks: tuple[Lam, ...] = ()
    # Computed once from the fields above.
    row_sort: TupleSort = field(init=False, repr=False, compare=False)
    key_columns: tuple[tuple[int, ...], ...] = field(
        init=False, repr=False, compare=False
    )
    _indices: dict[str, int] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self.name:
            raise SchemaError("Table: name must be a non-empty path")
        names = [column.name for column in self.columns]
        if not names:
            raise SchemaError(f"Table {_dotted(self.name)}: needs at least one column")
        if len(set(names)) != len(names):
            raise SchemaError(
                f"Table {_dotted(self.name)}: duplicate column names in {names}"
            )
        indices = {name: i for i, name in enumerate(names)}
        object.__setattr__(self, "_indices", indices)
        for key in self.keys:
            self._expect_columns("key", key)
        for fk in self.foreign_keys:
            self._expect_columns("foreign key", fk.columns)
        if self.primary_key:
            object.__setattr__(
                self,
                "columns",
                tuple(
                    replace(column, nullable=False)
                    if column.name in self.primary_key
                    else column
                    for column in self.columns
                ),
            )
        object.__setattr__(
            self, "row_sort", TupleSort(tuple(column.sort for column in self.columns))
        )
        # `keys`, each as the positions of its columns.
        object.__setattr__(
            self,
            "key_columns",
            tuple(tuple(indices[name] for name in key) for key in self.keys),
        )
        for i, check in enumerate(self.checks):
            self._expect_check(i, check)

    def _expect_columns(self, role: str, columns: tuple[str, ...]) -> None:
        names = {column.name for column in self.columns}
        if (
            not columns
            or len(set(columns)) != len(columns)
            or not set(columns) <= names
        ):
            raise SchemaError(
                f"Table {_dotted(self.name)}: {role} {columns} must name distinct existing columns"
            )

    def _expect_check(self, i: int, check: Lam) -> None:
        if check.param != self.row_sort or check.body.sort != BOOL:
            raise SchemaError(
                f"Table {_dotted(self.name)}: checks[{i}] must be {self.row_sort!r} -> Bool, got {check.sort!r}"
            )
        check_scopes(check)
        if free_vars(check) or next(_rels(check), None) is not None:
            raise SchemaError(
                f"Table {_dotted(self.name)}: checks[{i}] must be closed and must not read tables"
            )

    @property
    def keys(self) -> tuple[tuple[str, ...], ...]:
        """The primary key, if any, followed by the unique keys."""
        return (self.primary_key, *self.unique) if self.primary_key else self.unique

    def index(self, name: str) -> int:
        if name not in self._indices:
            raise KeyError(f"Table {_dotted(self.name)} has no column {name!r}")
        return self._indices[name]

    def column(self, name: str) -> Column:
        return self.columns[self.index(name)]


@dataclass(frozen=True, slots=True)
class Schema:
    tables: tuple[Table, ...]
    functions: tuple[Function, ...] = ()
    builtins: tuple[BuiltinFunction, ...] = ()
    # The sqlglot dialect the schema was read in, which its queries are read in;
    # "" for sqlglot's default (design/dialects.md §2).
    dialect: str = ""
    _by_name: dict[tuple[str, ...], Table] = field(
        init=False, repr=False, compare=False
    )
    _builtins: dict[str, BuiltinFunction] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        names = [table.name for table in self.tables]
        if len(set(names)) != len(names):
            raise SchemaError(f"Schema: duplicate table names in {names}")
        object.__setattr__(
            self, "_by_name", {table.name: table for table in self.tables}
        )
        builtins = {b.name: b for b in self.builtins}
        if len(builtins) != len(self.builtins):
            raise ValueError(f"Schema: duplicate built-ins in {self.builtins}")
        object.__setattr__(self, "_builtins", builtins)
        signatures = [(f.name, f.params) for f in self.functions]
        if len(set(signatures)) != len(signatures):
            raise SchemaError(f"Schema: duplicate function signatures in {signatures}")
        for table in self.tables:
            for fk in table.foreign_keys:
                self._expect_foreign_key(table, fk)

    def _expect_foreign_key(self, table: Table, fk: ForeignKey) -> None:
        """A foreign key references existing columns of the same families: into a key
        a reference, into other columns an inclusion dependency (design/uexpr.md
        §5.8)."""
        if fk.table not in self._by_name:
            raise SchemaError(
                f"Schema: foreign key {_dotted(table.name)}{fk.columns} references "
                f"{_dotted(fk.table)}, which is not a table"
            )
        target = self._by_name[fk.table]
        target._expect_columns("referenced key", fk.references)
        for source, referenced in zip(fk.columns, fk.references):
            left, right = table.column(source).sort, target.column(referenced).sort
            if not same_family(left, right):
                raise SchemaError(
                    f"Schema: foreign key column {_dotted(table.name)}.{source} ({left!r}) "
                    f"cannot reference {_dotted(target.name)}.{referenced} ({right!r})"
                )

    def overloads(self, name: tuple[str, ...]) -> tuple[Function, ...]:
        """The functions at path `name`, one per parameter list."""
        return tuple(f for f in self.functions if f.name == name)

    def builtin(self, name: str) -> BuiltinFunction | None:
        """The meaning of the function called `name`, if it is a built-in of the
        schema's dialect."""
        return self._builtins.get(name)

    def table(self, name: tuple[str, ...]) -> Table:
        if name not in self._by_name:
            raise KeyError(f"Schema has no table {_dotted(name)}")
        return self._by_name[name]


def referenced_first(schema: Schema) -> list[Table]:
    """The tables with every table they reference before them; a cycle in the order
    the schema gives."""
    done: list[Table] = []
    pending = list(schema.tables)
    while pending:
        ready = [
            t
            for t in pending
            if all(
                f.table == t.name or schema.table(f.table) in done
                for f in t.foreign_keys
            )
        ] or pending[:1]
        for table in ready:
            pending.remove(table)
            done.append(table)
    return done


def _dotted(path: tuple[str, ...]) -> str:
    return ".".join(path)


def _rels(term: Term) -> Iterator[Rel]:
    """The `Rel`s that occur in `term`, visiting a shared subterm once."""
    seen: set[int] = set()
    stack = [term]
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        match node:
            case Rel():
                yield node
        stack.extend(node.children)


def check_tables(term: Term, schema: Schema) -> None:
    """Check that every `Rel(R, t)` in `term` names a table of `schema` and that `t`
    has its row sort."""
    for rel in _rels(term):
        row_sort = schema.table(rel.table).row_sort
        if rel.arg.sort != row_sort:
            raise SortError(
                f"check_tables: {_dotted(rel.table)} has rows {row_sort!r}, got {rel.arg.sort!r}"
            )
