"""SQL queries to IR terms (design/uexpr.md §9).

Translation works with named variables: every FROM item gets a `fresh` variable,
and `abstract` closes them, so a correlated reference simply uses the outer
variable. sqlglot's scope tree tells which query each FROM name refers to.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from sqlglot import exp
from sqlglot.dialects.dialect import DialectType
from sqlglot.errors import OptimizeError
from sqlglot.optimizer.helpers import projection_has_aggregate
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope as SourceScope
from sqlglot.optimizer.scope import build_scope, find_in_scope

from parseval.ir.binding import (
    abstract,
    apply,
    check_scopes,
    free_vars,
    fresh,
)
from parseval.ir.sorts import (
    INT,
    STRING,
    FnSort,
    ScalarSort,
    TupleSort,
    same_family,
)
from parseval.ir.specs import Function, Schema, check_tables
from parseval.ir.terms import (
    EQ3,
    And3,
    App,
    Asc,
    Attr,
    BVar,
    Const,
    Desc,
    FVar,
    Indicator,
    Lam,
    Limit,
    Null,
    OrderBy,
    Rel,
    Sigma,
    SortKey,
    Squash,
    Term,
    Tuple,
    UMin,
    UMonus,
    UNot,
)
from parseval.sql.canonical import mapping, prepare
from parseval.sql.coercion import cast, common_sort, promote, scalar, to_family
from parseval.sql.dialects import Dialect, dialect_of
from parseval.sql.errors import (
    Feature,
    QueryError,
    UnsupportedError,
    check_args,
    one_statement,
)
from parseval.sql.expressions import (
    Context,
    Expressions,
    plus,
    product,
    sigma,
    untyped,
)
from parseval.sql.names import Namespace, function_name
from parseval.sql.stages import (
    Groups,
    Outputs,
    Windows,
    closure,
    grouping_sets,
    row_sort,
    rows,
    same,
)

# The arguments of each query node that the translator reads (`check_args`): WITH,
# ORDER BY, LIMIT and OFFSET are read for every query (`_Translator.query`), and a
# table's name parts by `Namespace.path`.
_QUERY = ("with_", "order", "limit", "offset")
_SELECT = (
    *_QUERY,
    "expressions",
    "distinct",
    "from_",
    "joins",
    "where",
    "group",
    "having",
)
_SET_OPERATION = (*_QUERY, "this", "expression", "distinct")
_SUBQUERY = ("this", "alias")
_TABLE = ("this", "alias", "db", "catalog", "joins")
_JOIN = ("this", "on", "side", "kind")

# The kinds of `exp.SetOperation`, which has no other.
_SetOperation = exp.Union | exp.Intersect | exp.Except


def translate(sql: str, schema: Schema) -> Term:
    """Translate one SQL query over `schema` into a closed IR term: a bag, or an
    `OrderBy`/`Limit` when the query is ordered, read in the schema's dialect
    (design/dialects.md §2). Unqualified tables resolve as in `read_schema`, to the
    dialect's default schema. Text that is no query raises `QueryError`, a query
    parseval does not translate `UnsupportedError` (design/api.md §2)."""
    dialect = schema.dialect or None
    statement = one_statement(sql, dialect)
    if not isinstance(statement, exp.Query):
        raise UnsupportedError(Feature.STATEMENT, f"not a query: {statement.sql()}")
    namespace = Namespace.of(dialect)
    tables = mapping(schema.tables, dialect)
    rules = dialect_of(dialect)
    try:
        resolved = qualify(
            rules.resolve(statement, tables),
            dialect=dialect,
            schema=tables,
            db=namespace.db,
        )
    except OptimizeError as error:
        # sqlglot's one signal of a name it cannot resolve.
        raise QueryError(str(error)) from error
    qualified = prepare(resolved, dialect, tables, rules.expression_metadata)
    root = build_scope(qualified)
    assert root is not None
    translator = _Translator(schema, namespace, dialect, rules, root)
    term = translator.query(qualified, None, top=True).term
    check_scopes(term)
    check_tables(term, schema)
    assert not free_vars(term), free_vars(term)
    return term


@dataclass(frozen=True)
class _Bag:
    """A translated query: its bag (a `Lam`, or an `OrderBy`/`Limit` term), the names
    of its output columns, and for each the sets of output columns, by name, that
    determine it (design/uexpr.md §9)."""

    term: Term
    names: tuple[str, ...]
    keys: tuple[tuple[frozenset[str], ...], ...] = ()

    @property
    def element(self) -> TupleSort:
        sort = self.term.sort
        assert isinstance(sort, FnSort) and isinstance(sort.param, TupleSort)
        return sort.param


@dataclass(frozen=True)
class _Column:
    """A column a FROM item exposes, with the sets of columns, by source and name, that
    determine it (design/uexpr.md §9): its table's primary key, the empty set for a
    query with at most one row, and for the inner side of a LEFT JOIN the outer
    columns its ON equates to a key of that side."""

    source: str
    name: str
    term: Term
    keys: tuple[frozenset[tuple[str, str]], ...] = ()


@dataclass
class _Body:
    """FROM items being joined: Σ over `variables` of atoms · conditions, with the
    columns each source alias exposes, in order."""

    variables: list[FVar] = field(default_factory=list)
    atoms: list[Term] = field(default_factory=list)
    conditions: list[Term] = field(default_factory=list)
    columns: list[_Column] = field(default_factory=list)
    # Pairs `(b, a)` of columns, by source and name, where `b` equals `a` wherever `b`
    # is not NULL: the padded side of an outer join's ON equality and its other side.
    within: list[tuple[tuple[str, str], tuple[str, str]]] = field(default_factory=list)
    # Pairs of columns every row has equal, NULL-safe, `(a, None)` for a column equal
    # to a constant: those of its inner joins' ON, kept through outer joins.
    equal: list[tuple[tuple[str, str], tuple[str, str] | None]] = field(
        default_factory=list
    )

    def __add__(self, other: _Body) -> _Body:
        return _Body(
            self.variables + other.variables,
            self.atoms + other.atoms,
            self.conditions + other.conditions,
            self.columns + other.columns,
            self.within + other.within,
            self.equal + other.equal,
        )


@dataclass(frozen=True)
class _Scope:
    """Columns visible to an expression, then those of enclosing queries. In ORDER BY,
    an unqualified name is first an output column (`outputs`), as `qualify` leaves
    them."""

    columns: list[_Column]
    outer: _Scope | None
    outputs: tuple[tuple[str, Term], ...] = ()

    def resolve(self, column: exp.Column) -> Term:
        if not column.table:
            for name, term in self.outputs:
                if name == column.name:
                    return term
        for candidate in self.columns:
            if candidate.source == column.table and candidate.name == column.name:
                return candidate.term
        if self.outer is not None:
            return self.outer.resolve(column)
        raise QueryError(f"unknown column {column.sql()}")


@dataclass(frozen=True)
class _QueryContext(Context):
    """An expression of a query: its columns, then those of enclosing queries;
    subqueries, translated with its scope as their outer scope; and the schema's
    user-defined functions."""

    translator: _Translator
    scope: _Scope

    def column(self, node: exp.Column) -> Term:
        return self.scope.resolve(node)

    def subquery(self, node: exp.Expr) -> Term:
        return self.translator.query(node, self.scope).term

    def first_row(self, node: exp.Expr) -> Term:
        return self.translator.query(node, self.scope, first_row=True).term

    def functions(self, qualifier: tuple[str, ...], name: str) -> tuple[Function, ...]:
        return self.translator.overloads(qualifier, name)


@dataclass(frozen=True)
class _StageContext(_QueryContext):
    """An expression of a SELECT with aggregates or window functions (design/uexpr.md
    §9), which may call them."""

    groups: Groups | None
    windows: Windows

    def aggregate(self, node: exp.Expr) -> Term:
        if self.groups is None:
            return super().aggregate(node)
        return self.groups.aggregate(node)

    def window(self, node: exp.Window, expressions: Expressions) -> Term:
        return self.windows.window(node, expressions)


def _projections(node: exp.Select) -> list[exp.Expr]:
    """The SELECT list and the ORDER BY keys of `node`."""
    order = node.args.get("order")
    keys = [ordered.this for ordered in order.expressions] if order else []
    return [*node.expressions, *keys]


def _aggregating(node: exp.Select, rules: Dialect) -> bool:
    """Whether `node` groups: GROUP BY, HAVING where the dialect groups by it, or an
    aggregate of its own in the SELECT list, ORDER BY or HAVING; not one of a
    subquery, nor the function under OVER (design/uexpr.md §9; design/dialects.md
    §6.6)."""
    having = node.args.get("having")
    if node.args.get("group") or (having and not rules.having_filters):
        return True
    items = [*_projections(node), *([having.this] if having else [])]
    return any(projection_has_aggregate(item) for item in items)


def _windowed(node: exp.Select) -> bool:
    """Whether `node` calls a window function of its own."""
    return any(find_in_scope(item, exp.Window) for item in _projections(node))


def _literals(node: exp.Expr) -> list[str | None]:
    """For each output column of a query, the kind of untyped literal it is in every
    branch ("NULL" or "string"), or None when some branch types it."""
    if isinstance(node, exp.Subquery):
        return _literals(node.this)
    if isinstance(node, exp.Select):
        kinds: list[str | None] = []
        for item in node.expressions:
            value = item.unalias()
            if isinstance(value, exp.Null):
                kinds.append("NULL")
            else:
                kinds.append("string" if untyped(value) else None)
        return kinds
    if isinstance(node, exp.SetOperation):
        pairs = zip(_literals(node.this), _literals(node.expression))
        return [
            None if None in pair else "string" if "string" in pair else "NULL"
            for pair in pairs
        ]
    raise TypeError(f"not a query: {node.sql()}")


def _sort_key(row: TupleSort, index: int, ordered: exp.Ordered) -> SortKey:
    kind = Desc if ordered.args.get("desc") else Asc
    return kind(
        Lam(row, Attr(BVar(0, row), index)), bool(ordered.args.get("nulls_first"))
    )


def _combine(node: _SetOperation, left: Term, right: Term) -> Term:
    """The U-expression of `Q1 op Q2` at a row, given `left = Q1(t)`, `right = Q2(t)`."""
    distinct = node.args.get("distinct") is not False
    match node:
        case exp.Union():
            union = plus([left, right])
            return Squash(union) if distinct else union
        case exp.Intersect():
            return Squash(product([left, right])) if distinct else UMin(left, right)
        case exp.Except():
            return (
                product([Squash(left), UNot(right)])
                if distinct
                else UMonus(left, right)
            )


def _conform(bag: _Bag, row: TupleSort) -> Term:
    """`bag` with its rows cast to `row`, column by column, where families differ."""
    if bag.element == row:
        return bag.term
    source, target = fresh(bag.element, "u"), fresh(row, "t")
    values = [to_family(Attr(source, i), sort) for i, sort in enumerate(row.columns)]
    body = product([apply(bag.term, source), same(target, Tuple(tuple(values)))])
    return abstract(target, sigma([source], body))


class _Translator:
    def __init__(
        self,
        schema: Schema,
        namespace: Namespace,
        dialect: DialectType,
        rules: Dialect,
        root: SourceScope,
    ) -> None:
        self._schema = schema
        self._namespace = namespace
        self._dialect = dialect
        self._rules = rules
        self._scopes = {id(scope.expression): scope for scope in root.traverse()}

    def query(
        self,
        node: exp.Expr,
        outer: _Scope | None,
        top: bool = False,
        stored: bool = False,
        first_row: bool = False,
    ) -> _Bag:
        """A query and its ORDER BY/LIMIT/OFFSET. ORDER BY is kept at the top level,
        and in a subquery only together with LIMIT or OFFSET (design/uexpr.md §6), or
        where only its first row is read (`first_row`), which is then the query under
        `LIMIT 1` (design/dialects.md §2). The outcome's columns, and those of a query
        the system stores (`stored`), are the values it stores (design/dialects.md
        §6.5)."""
        stored = stored or top
        while isinstance(node, exp.Subquery):
            # A parenthesized query; a clause of its own, as in `(SELECT …) LIMIT 1`,
            # is not read.
            check_args(node, _SUBQUERY)
            node = node.this
        with_ = node.args.get("with_")
        if with_ is not None and with_.args.get("recursive"):
            raise UnsupportedError(
                Feature.RECURSIVE_CTE, f"recursive CTE: {with_.sql()}"
            )
        order, limit, offset = (
            node.args.get(key) for key in ("order", "limit", "offset")
        )
        limited = limit is not None or offset is not None
        ordering = (
            list(order.expressions)
            if order is not None and (top or limited or first_row)
            else []
        )
        if isinstance(node, exp.Select):
            check_args(node, _SELECT)
            lam, names, keys, determined = self._select(node, outer, ordering, stored)
        elif isinstance(node, _SetOperation):
            check_args(node, _SET_OPERATION)
            lam, names, keys = self._set_operation(node, outer, ordering, stored)
            determined = ()
        else:
            raise UnsupportedError(Feature.CLAUSE, f"query: {node.sql()}")
        term: Term = OrderBy(lam, tuple(keys), len(names)) if keys else lam
        if limited:
            term = Limit(term, *self._limit(limit, offset, outer))
        if first_row:
            term = Limit(term, Const(1, INT), Const(0, INT))
        return _Bag(term, names, determined)

    def _limit(
        self, limit: exp.Expr | None, offset: exp.Expr | None, outer: _Scope | None
    ) -> tuple[Term, Term]:
        """LIMIT/FETCH and OFFSET as Int terms; a NULL count means no limit."""
        expressions = self._expressions(_Scope([], outer))
        count: Term = Null(INT)
        if isinstance(limit, exp.Fetch):
            options = limit.args.get("limit_options")
            if options is not None and (
                options.args.get("percent") or options.args.get("with_ties")
            ):
                raise UnsupportedError(Feature.CLAUSE, f"FETCH: {limit.sql()}")
            amount = limit.args.get("count")
            count = (
                Const(1, INT) if amount is None else expressions.translate(amount, INT)
            )
        elif isinstance(limit, exp.Limit) and not (
            isinstance(limit.expression, exp.Var)
            and limit.expression.name.upper() == "ALL"
        ):
            count = expressions.translate(limit.expression, INT)
        skip = (
            Const(0, INT)
            if offset is None
            else expressions.translate(offset.expression, INT)
        )
        return cast(count, INT), cast(skip, INT)

    def _select(
        self,
        node: exp.Select,
        outer: _Scope | None,
        ordering: list[exp.Ordered],
        stored: bool,
    ) -> tuple[
        Lam, tuple[str, ...], list[SortKey], tuple[tuple[frozenset[str], ...], ...]
    ]:
        """A SELECT in stages (design/uexpr.md §9): `F` (FROM/WHERE), `G` (groups) when
        it aggregates, then `λt. Σ_w P(w) · [having(w)] · [t ≡ (…)]` over the window
        input `P`, which is `G` or `F`; with a positional window function, over the
        copies `c` of each row `w` (§5.3)."""
        distinct = node.args.get("distinct") is not None
        if distinct:
            check_args(node.args["distinct"], ())  # DISTINCT ON (…)
        body, filters = self._core(node, outer)
        if not body.variables:
            lam, names, keys = self._without_from(
                node, outer, filters, ordering, distinct, stored
            )
            # One row at most: the empty key determines every output.
            return lam, names, keys, tuple((frozenset[str](),) for _ in names)
        values = [column.term for column in body.columns]
        x = fresh(row_sort(values), "x")
        factors = body.atoms + body.conditions + filters
        factors.append(same(x, Tuple(tuple(values))))
        stage = abstract(x, sigma(body.variables, product(factors)))
        scope = _Scope(
            [
                _Column(column.source, column.name, Attr(x, i), column.keys)
                for i, column in enumerate(body.columns)
            ],
            outer,
        )
        groups = None
        if _aggregating(node, self._rules):
            sources = {column.source for column in body.columns}
            groups = Groups(
                stage,
                x,
                self._expressions(scope),
                sources,
                _determining(body),
                _equalities(body, filters),
                _within(body),
            )
            groups.sets = grouping_sets(node.args.get("group"), groups.key_index)
        windows = Windows()

        def expressions(scope: _Scope) -> Expressions:
            return Expressions(_StageContext(self, scope, groups, windows), self._rules)

        wide, names, sort_keys = self._outputs(
            node, scope, expressions, ordering, distinct, stored
        )
        having = node.args.get("having")
        conditions = (
            [expressions(scope).condition(having.this)] if having is not None else []
        )
        outputs = Outputs(tuple(wide), tuple(conditions), tuple(windows.calls))
        row, bag = x, stage
        if groups is not None:
            row, bag, outputs = groups.regroup(outputs)
        if outputs.windows and outputs.conditions:
            # Window functions read the rows HAVING keeps (design/uexpr.md §9).
            kept = [App(bag, row), *map(Indicator, outputs.conditions)]
            bag = abstract(row, product(kept))
            outputs = Outputs(outputs.wide, (), outputs.windows)
        # With a positional window function, each copy of a row is its own output
        # row (design/uexpr.md §5.3).
        each = rows(bag, row, outputs.positional)
        outputs = outputs.evaluate(bag, row, each.copy)
        result = fresh(row_sort(outputs.wide), "t")
        binding = same(result, Tuple(outputs.wide))
        total: Term = Sigma(
            abstract(row, each.total([*map(Indicator, outputs.conditions), binding]))
        )
        determined = _output_keys(names, wide[: len(names)], body, filters, groups, x)
        lam = abstract(result, Squash(total) if distinct else total)
        return lam, names, sort_keys, determined

    def _without_from(
        self,
        node: exp.Select,
        outer: _Scope | None,
        filters: list[Term],
        ordering: list[exp.Ordered],
        distinct: bool,
        stored: bool,
    ) -> tuple[Lam, tuple[str, ...], list[SortKey]]:
        """A SELECT without FROM: one row without columns, which the IR has no tuple
        for, so it has no stage and its output is `λt. [WHERE] · [t ≡ (…)]`."""
        if _aggregating(node, self._rules) or _windowed(node):
            raise UnsupportedError(
                Feature.AGGREGATE, f"aggregate or window without FROM: {node.sql()}"
            )
        scope = _Scope([], outer)
        wide, names, keys = self._outputs(
            node, scope, self._expressions, ordering, distinct, stored
        )
        result = fresh(row_sort(wide), "t")
        total = product([*filters, same(result, Tuple(tuple(wide)))])
        return abstract(result, Squash(total) if distinct else total), names, keys

    def _outputs(
        self,
        node: exp.Select,
        scope: _Scope,
        expressions: Callable[[_Scope], Expressions],
        ordering: list[exp.Ordered],
        distinct: bool,
        stored: bool,
    ) -> tuple[list[Term], tuple[str, ...], list[SortKey]]:
        """The SELECT list, widened by hidden ORDER BY columns, and the sort keys; each
        column the value the system stores where it is `stored`. A key is translated
        where an unqualified name is an output column (as `qualify` leaves them),
        then matched against the SELECT list in the IR; any other key is a hidden
        column."""
        items = list(node.expressions)
        names = tuple(item.alias_or_name for item in items)
        select = expressions(scope)
        values = [select.translate(item.unalias()) for item in items]
        wide = [
            self._rules.stored(item.unalias(), value) if stored else value
            for item, value in zip(items, values)
        ]
        outputs = tuple(zip(names, wide))
        order = expressions(_Scope(scope.columns, scope.outer, outputs))
        indices = []
        for ordered in ordering:
            key = order.translate(ordered.this)
            index = next(
                (i for i in range(len(items)) if key in (wide[i], values[i])), None
            )
            if index is None:
                if distinct:
                    # SQLite orders by a row of each group, which the IR does not
                    # choose; other dialects reject it (design/uexpr.md §9).
                    raise UnsupportedError(
                        Feature.CLAUSE,
                        f"SELECT DISTINCT ordered by {ordered.this.sql()}, not selected",
                    )
                wide.append(key)
                index = len(wide) - 1
            indices.append(index)
        row = row_sort(wide)
        return wide, names, [_sort_key(row, i, o) for i, o in zip(indices, ordering)]

    def _set_operation(
        self,
        node: _SetOperation,
        outer: _Scope | None,
        ordering: list[exp.Ordered],
        stored: bool,
    ) -> tuple[Lam, tuple[str, ...], list[SortKey]]:
        """UNION/INTERSECT/EXCEPT [ALL] (design/uexpr.md §7). Each column gets the common
        sort of the branches that type it; an untyped string literal widens a string
        column to unbounded `String`, and with no typed branch the column is `String`,
        PostgreSQL's `text`. Branch columns of another family are cast to it."""
        branches = (node.this, node.expression)
        left, right = (self.query(branch, outer, stored=stored) for branch in branches)
        if len(left.names) != len(right.names):
            raise QueryError(f"set operation branches differ in width: {node.sql()}")
        kinds = [_literals(branch) for branch in branches]
        columns: list[ScalarSort] = []
        for index in range(len(left.names)):
            typed = [
                bag.element.columns[index]
                for bag, literal in zip((left, right), kinds)
                if literal[index] is None
            ]
            sort = common_sort(typed) if typed else STRING
            literal_string = any(literal[index] == "string" for literal in kinds)
            if literal_string and same_family(sort, STRING):
                sort = promote(sort, STRING)
            columns.append(sort)
        row = TupleSort(tuple(columns))
        result = fresh(row, "t")
        body = _combine(
            node,
            apply(_conform(left, row), result),
            apply(_conform(right, row), result),
        )
        outputs = [Attr(result, i) for i in range(len(columns))]
        order = self._expressions(_Scope([], outer, tuple(zip(left.names, outputs))))
        keys = []
        for ordered in ordering:
            key = order.translate(ordered.this)
            if key not in outputs:
                raise UnsupportedError(
                    Feature.CLAUSE, f"ORDER BY over a set operation: {ordered.sql()}"
                )
            assert isinstance(key, Attr)
            keys.append(_sort_key(row, outputs.index(key), ordered))
        return abstract(result, body), left.names, keys

    def _core(self, node: exp.Select, outer: _Scope | None) -> tuple[_Body, list[Term]]:
        """FROM and WHERE of a SELECT."""
        source = node.args.get("from_")
        joins = node.args.get("joins") or []
        body = (
            self._from(source.this, joins, outer, self._scopes[id(node)])
            if source
            else _Body()
        )
        expressions = self._expressions(_Scope(body.columns, outer))
        where = node.args.get("where")
        filters: list[Term] = []
        if where is not None:
            filters.append(Indicator(expressions.condition(where.this)))
        return body, filters

    def _expressions(self, scope: _Scope) -> Expressions:
        return Expressions(_QueryContext(self, scope), self._rules)

    def overloads(self, qualifier: tuple[str, ...], name: str) -> tuple[Function, ...]:
        """The schema's functions a call `qualifier.name(…)` may mean."""
        path = (*qualifier, function_name(name, self._dialect))
        return self._schema.overloads(self._namespace.complete(path))

    # ---- FROM ----------------------------------------------------------------

    def _from(
        self,
        item: exp.Expr,
        joins: list[exp.Join],
        outer: _Scope | None,
        sources: SourceScope,
    ) -> _Body:
        body = self._item(item, outer, sources)
        for join in joins:
            body = self._join(body, join, outer, sources)
        return body

    def _item(
        self, node: exp.Expr, outer: _Scope | None, sources: SourceScope
    ) -> _Body:
        """A FROM item. A name that sqlglot's scope maps to a query (a CTE or a
        derived table) is that query, applied at a fresh variable; any other name is
        a base table."""
        match node:
            case exp.Table() if node.args.get("joins"):
                # A parenthesized join: (r JOIN s ON …)
                check_args(node, _TABLE)
                first = node.copy()
                first.set("joins", None)
                return self._from(first, node.args["joins"], outer, sources)
            case exp.Subquery(this=exp.Table() as joined) if joined.args.get("joins"):
                check_args(node, _SUBQUERY)
                if node.alias:
                    raise UnsupportedError(
                        Feature.CLAUSE, f"aliased join: {node.sql()}"
                    )
                return self._item(joined, outer, sources)
            case exp.Table() | exp.Subquery() if not isinstance(node.this, exp.Func):
                check_args(node, _TABLE if isinstance(node, exp.Table) else _SUBQUERY)
                alias = node.alias_or_name
                source = sources.sources.get(alias)
                if isinstance(source, SourceScope):
                    query = source.expression
                    bag = self.query(
                        query, outer, stored=self._rules.materializes(query)
                    )
                    return self._bag_item(bag, alias)
                if isinstance(node, exp.Table):
                    return self._table(node)
        if isinstance(node, exp.Lateral):
            feature = Feature.LATERAL
        elif isinstance(node, exp.UDTF) or isinstance(node.this, exp.Func):
            feature = Feature.TABLE_FUNCTION
        else:
            feature = Feature.CLAUSE
        raise UnsupportedError(feature, f"FROM item: {node.sql()}")

    def _table(self, node: exp.Table) -> _Body:
        path = self._namespace.path(node)
        if path not in {t.name for t in self._schema.tables}:
            raise QueryError(f"unknown table {node.sql()}")
        table = self._schema.table(path)
        variable = fresh(table.row_sort, node.alias_or_name)
        alias = node.alias_or_name
        keys = (
            (frozenset((alias, name) for name in table.primary_key),)
            if table.primary_key
            else ()
        )
        columns = [
            _Column(node.alias_or_name, column.name, Attr(variable, index), keys)
            for index, column in enumerate(table.columns)
        ]
        return _Body([variable], [Rel(path, variable)], [], columns)

    def _bag_item(self, bag: _Bag, alias: str) -> _Body:
        """A derived table or CTE reference, applied (β-reduced when it is a `Lam`)
        at a fresh variable, its columns determined by the query's keys (design/uexpr.md
        §9)."""
        variable = fresh(bag.element, alias)
        columns = [
            _Column(
                alias,
                name,
                Attr(variable, index),
                tuple(
                    frozenset((alias, n) for n in key)
                    for key in (bag.keys[index] if bag.keys else ())
                ),
            )
            for index, name in enumerate(bag.names)
        ]
        return _Body([variable], [apply(bag.term, variable)], [], columns)

    def _join(
        self, left: _Body, join: exp.Join, outer: _Scope | None, sources: SourceScope
    ) -> _Body:
        check_args(join, _JOIN)
        if join.kind not in ("", "INNER", "OUTER", "CROSS"):
            raise UnsupportedError(Feature.CLAUSE, f"join: {join.sql()}")
        right = self._item(join.this, outer, sources)
        on = join.args.get("on")
        condition = None
        if on is not None:
            expressions = self._expressions(_Scope(left.columns + right.columns, outer))
            condition = Indicator(expressions.condition(on))
        side = join.side
        if not side:
            joined = left + right
            if condition is not None:
                joined.conditions.append(condition)
                joined.equal.extend(_equated([condition], joined.columns))
            return joined
        return _outer_join(left, right, condition, side)


# ---- dependencies: what determines a column (design/uexpr.md §9) ------------------------

# A column by its source and name, which stay the same through joins.
_Named = tuple[str, str]


def _positions(body: _Body) -> dict[_Named, int]:
    return {(c.source, c.name): i for i, c in enumerate(body.columns)}


def _names(columns: Sequence[_Column]) -> dict[Term, _Named]:
    return {c.term: (c.source, c.name) for c in columns}


def _determining(body: _Body) -> tuple[tuple[frozenset[int], ...], ...]:
    """For each column of `body`, the sets of columns that determine it, as positions
    in `body`."""
    position = _positions(body)
    return tuple(
        tuple(frozenset(position[named] for named in key) for key in c.keys)
        for c in body.columns
    )


def _equalities(body: _Body, filters: list[Term]) -> tuple[tuple[int, int | None], ...]:
    """The columns of `body` that every row has equal, NULL-safe, by position: those
    of its joins (`_Body.equal`) and those a conjunct of WHERE equates, `(i, j)`, or
    equates to a constant, `(i, None)`."""
    position = _positions(body)
    return tuple(
        (position[a], None if b is None else position[b])
        for a, b in [*body.equal, *_equated(filters, body.columns)]
    )


def _within(body: _Body) -> tuple[tuple[int, int], ...]:
    """`_Body.within` by positions in `body`."""
    position = _positions(body)
    return tuple((position[b], position[a]) for b, a in body.within)


def _equality(
    conjunct: Term, named: dict[Term, _Named]
) -> tuple[_Named, _Named | None] | None:
    """The columns a conjunct `a = b` equates, `(a, None)` for a column equal to a
    constant; None for any other conjunct."""
    match conjunct:
        case EQ3(left=a, right=b) if a in named and b in named:
            return named[a], named[b]
        case EQ3(left=a, right=Const()) if a in named:
            return named[a], None
        case EQ3(left=Const(), right=b) if b in named:
            return named[b], None
    return None


def _equated(
    factors: Sequence[Term], columns: Sequence[_Column]
) -> list[tuple[_Named, _Named | None]]:
    """The equalities the conjuncts of the conditions `factors` state of `columns`."""
    named = _names(columns)
    return [
        found
        for factor in factors
        if isinstance(factor, Indicator)
        for conjunct in _conjuncts(factor.cond)
        if (found := _equality(conjunct, named)) is not None
    ]


def _outer_on(
    inner: _Body, outer: _Body, on: Term | None
) -> tuple[list[tuple[_Named, _Named]], dict[str, tuple[frozenset[_Named], ...]]]:
    """What an outer join's ON says of the side `inner` it pads: the pairs `(b, a)` of
    a conjunct `b = a`, `b` of `inner` and `a` of `outer`, `b` equal to `a` wherever
    `b` is not NULL; and, where its other conjuncts read `inner` only, for each source
    of `inner` the `outer` columns it equates to a key of the source, which then
    determine the source's columns: rows equal on them all match one row, or none."""
    if not isinstance(on, Indicator):
        return [], {}
    inner_named = _names(inner.columns)
    inside = set(inner_named.values())
    named = {**inner_named, **_names(outer.columns)}
    equated: dict[_Named, _Named | None] = {}
    only_inner = True
    for conjunct in _conjuncts(on.cond):
        match _equality(conjunct, named):
            case (a, b) if a in inside and (b is None or b not in inside):
                equated[a] = b
            case (a, b) if b is not None and b in inside and a not in inside:
                equated[b] = a
            case _ if not _reads_only(conjunct, set(inner_named)):
                only_inner = False
    within = [(b, a) for b, a in equated.items() if a is not None]
    if not only_inner:
        return within, {}
    found: dict[str, tuple[frozenset[_Named], ...]] = {}
    for column in inner.columns:
        for key in column.keys:
            if key and key <= equated.keys():
                determinant = frozenset(o for k in key if (o := equated[k]) is not None)
                found[column.source] = (*found.get(column.source, ()), determinant)
    return within, {
        source: tuple(dict.fromkeys(keys)) for source, keys in found.items()
    }


def _output_keys(
    names: tuple[str, ...],
    wide: Sequence[Term],
    body: _Body,
    filters: list[Term],
    groups: Groups | None,
    x: FVar,
) -> tuple[tuple[frozenset[str], ...], ...]:
    """For each output column of a SELECT, the sets of its output columns, by name,
    that determine it (design/uexpr.md §9): the empty set where it groups by the empty
    set, so has at most one row; where it groups by one set its outputs all show,
    that set; else each determinant of its FROM items whose columns, or ones every
    row has equal to them, the outputs show, for the outputs its closure reaches."""
    if groups is not None and groups.sets == [frozenset()]:
        return tuple((frozenset[str](),) for _ in names)
    if len(set(names)) != len(names):
        return ()
    shown = {term: name for term, name in zip(wide, names)}
    if groups is not None:
        if len(groups.sets) != 1:
            return ()
        terms = [groups.keys[i] for i in groups.sets[0]]
        if not all(t in shown for t in terms):
            return ()
        key = frozenset(shown[t] for t in terms)
        return tuple((key,) for _ in names)
    equalities = _equalities(body, filters)
    determining = _determining(body)
    position = {
        t.index: name for t, name in shown.items() if isinstance(t, Attr) and t.row == x
    }
    found: list[list[frozenset[str]]] = [[] for _ in wide]
    for determinant in dict.fromkeys(d for keys in determining for d in keys):
        named = [_shown(p, position, equalities) for p in determinant]
        if not determinant or any(n is None for n in named):
            continue
        key = frozenset(n for n in named if n is not None)
        reached = closure(determinant, determining, equalities)
        for k, term in enumerate(wide):
            if isinstance(term, Attr) and term.row == x and term.index in reached:
                found[k].append(key)
    return tuple(tuple(dict.fromkeys(keys)) for keys in found)


def _shown(
    position: int,
    shown: dict[int, str],
    equalities: Sequence[tuple[int, int | None]],
) -> str | None:
    """The output name of the column at `position`, or of one every row has equal to
    it; None when the outputs show none."""
    pairs = [(i, j) for i, j in equalities if j is not None]
    equal = closure({position}, (), pairs)
    return next((shown[p] for p in sorted(equal) if p in shown), None)


def _reads_only(term: Term, columns: set[Term]) -> bool:
    """Whether every column `term` reads is one of `columns`: its leaves that are
    columns, rows or variables lie among them."""
    if term in columns:
        return True
    if isinstance(term, Attr | FVar | BVar):
        return False
    return all(_reads_only(child, columns) for child in term.children)


def _conjuncts(cond: Term) -> list[Term]:
    if isinstance(cond, And3):
        return [c for arg in cond.args for c in _conjuncts(arg)]
    return [cond]


def _outer_join(left: _Body, right: _Body, on: Term | None, side: str) -> _Body:
    """`left side JOIN right ON on` as one variable over the combined row: the matched
    part plus the unmatched parts with NULL padding (design/uexpr.md §7)."""
    left_terms = [column.term for column in left.columns]
    right_terms = [column.term for column in right.columns]
    row = fresh(row_sort(left_terms + right_terms), "j")
    on_factors = [on] if on is not None else []

    def bind(values: list[Term]) -> Term:
        return same(row, Tuple(tuple(values)))

    def padding(terms: list[Term]) -> list[Term]:
        return [Null(scalar(term)) for term in terms]

    def no_match(side_body: _Body) -> Term:
        return UNot(
            sigma(
                side_body.variables,
                product(side_body.atoms + side_body.conditions + on_factors),
            )
        )

    matched = sigma(
        left.variables + right.variables,
        product(
            left.atoms + right.atoms + left.conditions + right.conditions + on_factors
            + [bind(left_terms + right_terms)]
        ),
    )  # fmt: skip
    parts = [matched]
    if side in ("LEFT", "FULL"):
        unmatched = (
            left.atoms
            + left.conditions
            + [no_match(right), bind(left_terms + padding(right_terms))]
        )
        parts.append(sigma(left.variables, product(unmatched)))
    if side in ("RIGHT", "FULL"):
        unmatched = (
            right.atoms
            + right.conditions
            + [no_match(left), bind(padding(left_terms) + right_terms)]
        )
        parts.append(sigma(right.variables, product(unmatched)))
    # A padded side's columns are NULL in its unmatched rows, its primary key among
    # them: the key still determines them, the empty key no longer does; the outer
    # columns its ON equates to a key of it do. Its equalities of two columns still
    # hold, NULL-safe, and none to a constant.
    padded = (side in ("RIGHT", "FULL"), side in ("LEFT", "FULL"))
    within, through = {
        "LEFT": _outer_on(right, left, on),
        "RIGHT": _outer_on(left, right, on),
    }.get(side, ([], {}))
    sides = [(c, padded[0]) for c in left.columns] + [
        (c, padded[1]) for c in right.columns
    ]
    columns = [
        _Column(
            column.source,
            column.name,
            Attr(row, index),
            (
                tuple(key for key in column.keys if key)
                + through.get(column.source, ())
                if pad
                else column.keys
            ),
        )
        for index, (column, pad) in enumerate(sides)
    ]
    equal = [
        (a, b)
        for body, pad in ((left, padded[0]), (right, padded[1]))
        for a, b in body.equal
        if b is not None or not pad
    ]
    within = [*left.within, *right.within, *within]
    return _Body([row], [plus(parts)], [], columns, within, equal)
