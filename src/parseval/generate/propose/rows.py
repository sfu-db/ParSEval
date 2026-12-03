"""`rows`: a target's context read as rows, the core of its canonical database
(design/generate.md §6.3): each variable a row where it binds to no row the reading
holds, a bound context's rows among them, a count read once and written as copies,
and rows a key equates one; the cells it equates one class, each at the first value
its tests pass (§6.4), and the components of its requirements those values do not
meet, aggregates written over the rows read for their bags, solved over no rows; the
rows placed beside a database's, only the new ones checked against the schema."""

from __future__ import annotations

from collections.abc import (
    Callable,
    Container,
    Hashable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from fractions import Fraction
from functools import partial

from parseval.generate.decisions.context import (
    Substitution,
    Target,
    compared_count,
    count_of,
    read_context,
    sized,
)
from parseval.generate.instance.chase import chase, completed
from parseval.generate.instance.fresh import FreshValues, held
from parseval.generate.instance.instance import Instance, made_rows
from parseval.generate.instance.integrity import Constraints
from parseval.generate.solving.formulas import in_fragment
from parseval.generate.solving.propagation import Solved, propagate
from parseval.generate.solving.rows import Atom, OpenRows
from parseval.generate.solving.solution import (
    Encodings,
    Outcome,
    solve,
    solve_components,
)
from parseval.ir.binding import dangling, rename, replaced, shift
from parseval.ir.eval import Database, Params, Row, Value, conjuncts, evaluate_value
from parseval.ir.sorts import (
    INT,
    DecimalSort,
    FloatSort,
    ScalarSort,
    Sort,
    TupleSort,
    arithmetic_result,
)
from parseval.ir.specs import Schema, Table, referenced_first
from parseval.ir.structure import (
    addends,
    bound_value,
    column_pairs,
    constants,
    factors,
    sigmas,
)
from parseval.ir.terms import (
    EQ3,
    GT3,
    LT3,
    Add,
    Aggregate,
    And3,
    App,
    Attr,
    Avg,
    BVar,
    Case,
    Cast,
    Const,
    Count,
    Div,
    Exists,
    Indicator,
    IsNull,
    Lam,
    Limit,
    Max,
    Min,
    Mul,
    Nat,
    Not3,
    Null,
    NullSafeEQ,
    Or3,
    OrderBy,
    Rel,
    Scalar,
    Sigma,
    Squash,
    Sum,
    Term,
    Tuple,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UNot,
)
from parseval.ir.terms.base import per_term
from parseval.ir.terms.scalar import value_problem
from parseval.ir.values import literal
from parseval.solver import Solvers
from parseval.solver.encode import variables

Cell = tuple[int, int | None]  # a variable and its column; None for a scalar one
Scope = tuple[int, ...]  # the variables of the binders around a term, outermost first
_Owners = tuple[tuple[Term, Scope], ...]  # counted reads, by their reading keys
_Rows = dict[tuple[str, ...], dict[Row, int]]


@dataclass(frozen=True, slots=True)
class _Test:
    """A condition read at `width` binders that reads one cell, the column `column`
    of the variable `index`, and whether it is wanted TRUE or not TRUE."""

    condition: Term
    width: int
    index: int
    column: int | None
    holds: bool


def core_rows(
    target: Target,
    database: Database,
    schema: Schema,
    params: Params,
    solvers: Solvers,
) -> Database:
    """`database` with the rows `target`'s context reads (§6.3)."""
    reading = _Reading(params)
    reading.read(target.condition, ())
    return _placed(reading, database, schema, params, solvers)


@dataclass(frozen=True, slots=True)
class _Core:
    """A reading's rows at their values (§6.3, §6.4): each row variable with its
    table and its row, in the order placed; for each counted read, the rows a copy
    makes new, the classes a copy varies, and its copies, or, where no copy can
    differ from the read's rows, those rows with no classes; and how to take a fresh
    value."""

    reading: _Reading
    rows: tuple[tuple[tuple[str, ...], int, Row], ...]
    copies: tuple[
        tuple[tuple[tuple[tuple[str, ...], int], ...], frozenset[Cell] | None, int],
        ...,
    ]
    take: Callable[[ScalarSort], Value]


def _core(
    reading: _Reading,
    database: Database,
    schema: Schema,
    params: Params,
    solvers: Solvers,
) -> _Core:
    """The rows of `reading` beside `database`, each class at its value (§6.3):
    tables filled referenced first, each cell no class holds filled as the chase fills
    a parent; and each counted read's copies."""
    fresh = FreshValues(partial(held, database, schema))
    reading.expand()
    reading.keyed(schema)
    reading.requirements.extend(reading.aggregated())
    values = _solved(reading, fresh, schema, params, solvers)
    order = {t.name: i for i, t in enumerate(referenced_first(schema))}
    slots = sorted(reading.rows, key=lambda slot: order[slot[0]])
    filled: _Rows = {name: dict(rows) for name, rows in database.items()}
    rows: list[tuple[tuple[str, ...], int, Row]] = []
    for name, v in slots:
        table = schema.table(name)
        given: dict[int, Value] = {}
        for j, column in enumerate(table.columns):
            if (v, j) not in values:
                continue
            value = values[(v, j)]
            if value is None:
                # A class at NULL keeps it where the column may hold it.
                if column.nullable:
                    given[j] = None
            elif value_problem(value, column.sort) is None:
                given[j] = value
        row = completed(table, given, filled, schema, fresh.take)
        filled[name][row] = 1
        rows.append((name, v, row))
    copies: list[
        tuple[tuple[tuple[tuple[str, ...], int], ...], frozenset[Cell] | None, int]
    ] = []
    for key, (members, n) in reading.copies.items():
        varying, new = reading.copied(key, members, schema)
        if new:
            copies.append((tuple(s for s in slots if s[1] in new), varying, n))
        else:
            copies.append((tuple(s for s in slots if s[1] in members), None, n))
    return _Core(reading, tuple(rows), tuple(copies), fresh.take)


def _placed(
    reading: _Reading,
    database: Database,
    schema: Schema,
    params: Params,
    solvers: Solvers,
) -> Database:
    """`database` with the rows of `reading` and their copies (§6.3), then chased;
    the rows the schema refuses left out."""
    core = _core(reading, database, schema, params, solvers)
    made = {v: row for _, v, row in core.rows}
    entries = [(schema.table(name), row) for name, _, row in core.rows]
    for rows, varying, n in core.copies:
        if varying is not None:
            entries.extend(
                _copies(core.reading, varying, rows, n, made, schema, core.take)
            )
    grown: _Rows = {name: dict(rows) for name, rows in database.items()}
    for (name, row), n in made_rows(entries).items():
        grown[name].setdefault(row, n)
    return _admitted(chase(grown, schema), database, schema, params)


def core_inputs(
    target: Target, instance: Instance, params: Params, solvers: Solvers
) -> OpenRows:
    """The inputs of `target`'s concolic run (§6.5): the rows the core of the context
    its outcome reads makes beside `instance`'s rows (§6.3), each an input row at its
    value. A counted read's rows a copy makes new are one group, of a multiplicity at
    most its copies, its copies varying in the classes a copy varies and in each key
    column no class holds; where no copy can differ from the read's rows, as an
    element that is a key, each further copy is rows of its own, its keys fresh, which
    the solver moves. Every other row has a presence, a multiplicity at most one.
    Each row is made for the table atoms its variable was made or bound for, and a
    copy for those of the row it copies (§6.5)."""
    schema = instance.schema
    context = read_context(target.condition)
    reading = _Reading(params)
    reading.read(context, ())
    core = _core(reading, instance.database, schema, params, solvers)
    problem = OpenRows(instance, 0)
    match context:
        case Squash(arg=arg):
            problem.sized = sized(factors(sigmas(arg)[1]))
        case _:
            raise TypeError(f"not a path condition: {context}")
    problem.asking = _asking(context)
    made = {v: (name, row) for name, v, row in core.rows}
    grouped: set[int] = set()
    for rows, varying, n in core.copies:
        rows = tuple((name, v) for name, v in rows if v not in grouped)
        if n < 2 or not rows:
            continue
        if varying is None:
            for _ in range(n - 1):
                tables = [schema.table(name) for name, _ in rows]
                xs = problem.group(tables, 1, [{} for _ in tables])
                for x, table, (_, v) in zip(xs, tables, rows):
                    _assigned(problem, x, _fresh_keys(problem, table, made[v][1]))
                    problem.made_for(x.index, reading.atoms(v))
            continue
        grouped.update(v for _, v in rows)
        tables = [schema.table(name) for name, _ in rows]
        columns: list[dict[int, Hashable]] = []
        for table, (_, v) in zip(tables, rows):
            keyed = {j for key in table.key_columns for j in key}
            found: dict[int, Hashable] = {}
            for j in range(len(table.columns)):
                root = reading.root((v, j))
                if root in varying:
                    found[j] = root
                elif root is None and j in keyed:
                    found[j] = None
            columns.append(found)
        for x, (_, v) in zip(problem.group(tables, n, columns), rows):
            _assigned(problem, x, made[v][1])
            problem.made_for(x.index, reading.atoms(v))
    for name, v, row in core.rows:
        if v not in grouped:
            (x,) = problem.group([schema.table(name)], 1, [{}])
            _assigned(problem, x, row)
            problem.made_for(x.index, reading.atoms(v))
    return problem


def _asking(context: Term) -> frozenset[Term]:
    """The summands, products and table atoms standing alone, of which the path
    condition `context` asks that some binding exist wherever it holds them: under
    squashes, Σs, sums, products, `min`, the left of `∸`, a membership's bag and an
    `EXISTS` its conditions want TRUE through `AND` and `OR` alone. Not one met
    where it asks that none exist, or not too many, or reads a value: under `UNot`,
    the right of `∸`, a `LIMIT`, or any other condition or value, a count compared
    with constants among them. There a binding beyond the core's can only add to a
    sum that must be positive, so the run binds an atom to the rows made for it
    (§6.5)."""
    found: set[Term] = set()
    other: set[Term] = set()

    def u(term: Term) -> None:
        match term:
            case UMul(args=args):
                found.add(term)
                for f in args:
                    u(f)
            case Rel(arg=arg):
                found.add(term)
                elsewhere(arg)
            case Squash(arg=arg) | Sigma(bag=Lam(body=arg)):
                u(arg)
            case UAdd(args=args):
                for a in args:
                    u(a)
            case UMin(left=left, right=right):
                u(left)
                u(right)
            case UMonus(left=left, right=right):
                u(left)
                elsewhere(right)
            case Sigma(bag=bag):
                bag_of(bag)
            case App(fn=fn, arg=arg):
                bag_of(fn)
                elsewhere(arg)
            case Indicator(cond=cond):
                condition(cond)
            case Nat() | UNot():
                elsewhere(term)
            case _:
                raise TypeError(f"not a U term: {term}")

    def bag_of(bag: Term) -> None:
        match bag:
            case Lam(body=body):
                u(body)
            case OrderBy(bag=inner, keys=keys):
                bag_of(inner)
                for key in keys:
                    elsewhere(key.key)
            case _:
                elsewhere(bag)

    def condition(cond: Term) -> None:
        match cond:
            case And3(args=args) | Or3(args=args):
                for a in args:
                    condition(a)
            case Exists(bag=bag):
                bag_of(bag)
            case _:
                elsewhere(cond)

    def elsewhere(term: Term) -> None:
        seen: set[Term] = set()
        stack = [term]
        while stack:
            t = stack.pop()
            if t in seen:
                continue
            seen.add(t)
            if isinstance(t, UMul | Rel):
                other.add(t)
            stack.extend(t.children)

    u(context)
    return frozenset(found - other)


def _fresh_keys(problem: OpenRows, table: Table, row: Row) -> Row:
    """`row` with a fresh value in each key column (§8.1)."""
    keyed = {j for key in table.key_columns for j in key}
    return tuple(
        problem.fresh(c.sort) if j in keyed else row[j]
        for j, c in enumerate(table.columns)
    )


def _assigned(problem: OpenRows, x: BVar, row: Row) -> None:
    """The input row `x` at the values of `row`."""
    problem.assign({Attr(x, j): value for j, value in enumerate(row)})


def _copies(
    reading: _Reading,
    varying: frozenset[Cell],
    rows: Sequence[tuple[tuple[str, ...], int]],
    n: int,
    made: Mapping[int, Row],
    schema: Schema,
    take: Callable[[ScalarSort], Value],
) -> list[tuple[Table, Row]]:
    """The `n - 1` copies of the `rows` a counted read makes new (`_Reading.copied`):
    in each copy, each class of `varying` takes a fresh value in all its cells, and a
    key column no class holds is fresh; every other cell keeps its value (§6.3)."""
    found: list[tuple[Table, Row]] = []
    for _ in range(n - 1):
        fresh: dict[Cell, Value] = {}
        for name, v in rows:
            table = schema.table(name)
            keyed = {j for key in table.key_columns for j in key}
            row = list(made[v])
            for j, column in enumerate(table.columns):
                root = reading.root((v, j))
                if root in varying:
                    row[j] = fresh.setdefault(root, take(column.sort))
                elif root is None and j in keyed:
                    row[j] = take(column.sort)
            found.append((table, tuple(row)))
    return found


def _admitted(
    database: Database, base: Database, schema: Schema, params: Params
) -> Database:
    """`base`, which meets the schema, with the rows `database` adds that the schema
    admits, referenced tables first, each beside the rows admitted before it: only
    the new rows are checked (§5.2, §8.2)."""
    constraints = Constraints(base, schema, params)
    for table in referenced_first(schema):
        for row, n in database[table.name].items():
            if row not in base[table.name] and constraints.fits(table, row):
                constraints.add(table, row, n)
    return constraints.database


# ---- reading a term -------------------------------------------------------------


class _Reading:
    """One term read into rows: its variables, the rows it makes and the fixed rows it
    holds, the factors it read, its classes of cells and their tests, its
    requirements, and the sub-bags still to read. One run's state."""

    def __init__(self, params: Params) -> None:
        self._params = params
        self._next = 0
        self.rows: list[tuple[tuple[str, ...], int]] = []
        self._tables: dict[int, tuple[str, ...]] = {}
        # The rows the reading holds and never makes, a bound context's, each a
        # variable with the literal of its row.
        self._fixed: dict[int, Tuple] = {}
        self._fixed_by: dict[tuple[tuple[str, ...], Term], int] = {}
        self._literals: dict[Term, Term] = {}
        # The factors read, over the variables, and the row variables each bag's
        # reads hold, by `_reading_key`.
        self._held: set[Term] = set()
        self._held_by: dict[tuple[Term, Scope], set[int]] = {}
        self._parent: dict[Cell, Cell] = {}
        self._sorts: dict[Cell, ScalarSort] = {}
        self._tests: dict[Cell, list[_Test]] = {}
        # The sub-bags still to read, each with the counted reads it was met under.
        self._bags: list[tuple[Term, Scope, _Owners]] = []
        self._counts: list[tuple[Term, Scope, Cell, _Owners]] = []
        # The comparisons of each count with constants, by its bag's read: the
        # condition, the side that is the count, and whether it is wanted TRUE.
        self._compared: dict[
            tuple[Term, Scope],
            tuple[Term, Scope, _Owners, list[tuple[Term, Term, bool]]],
        ] = {}
        self._reads: dict[tuple[Term, Scope], int] = {}
        # The bags read once for a count or alone, and each counted read's
        # variables, those of the sub-bags it meets included, and how often it
        # counts: its rows are written as that many copies (§6.3).
        self._done: set[tuple[Term, Scope]] = set()
        self._members: dict[tuple[Term, Scope], set[int]] = {}
        self.copies: dict[tuple[Term, Scope], tuple[set[int], int]] = {}
        # The variables of each counted read's own summand: its element, when it has
        # one, and its binders outside every squash.
        self._binders: dict[tuple[Term, Scope], tuple[int | None, tuple[int, ...]]] = {}
        # The counted reads being read, outermost first.
        self._open: _Owners = ()
        # The element variable of each read of a bag, by `_reading_key`.
        self._elements: dict[tuple[Term, Scope], list[int]] = {}
        # The table atoms each row variable was made or bound for (§6.5).
        self._atoms: dict[int, set[Atom]] = {}
        # Conditions over bags, requirements once their aggregates are stated.
        self._over_bags: list[tuple[Term, Scope]] = []
        self.requirements: list[Term] = []

    def _new_variable(self) -> int:
        """A new variable, a member of every counted read being read."""
        v = self._next
        self._next += 1
        for key in self._open:
            self._members[key].add(v)
        return v

    def _made_for(self, v: int, atom: Atom) -> None:
        self._atoms.setdefault(v, set()).add(atom)

    def atoms(self, v: int) -> frozenset[Atom]:
        """The table atoms the row variable `v` was made or bound for, each named by
        its summand and itself (§6.5)."""
        return frozenset(self._atoms.get(v, ()))

    def variable(self, arg: Term | int | None, scope: Scope) -> int:
        """The variable a binder or a bag's parameter stands for: the one `arg` names,
        or a new one whose cells join those of `arg`'s items."""
        match arg:
            case int():
                return arg
            case BVar(index=i):
                return scope[-1 - i]
        v = self._new_variable()
        match arg:
            case Tuple(items=items):
                for c, item in enumerate(items):
                    cell = self._cell(item, scope)
                    if cell is not None:
                        self._union(cell, self._touched((v, c), item.sort))
        return v

    def read(self, term: Term, scope: Scope, summand: Term | None = None) -> None:
        """Read the U term `term` under `scope`, a factor of the product `summand`,
        None where it is a summand of its own (§6.3)."""
        match term:
            case Nat() | UNot():
                return
        self._held.add(self._over(term, scope))
        match term:
            case Indicator(cond=cond):
                self._condition(cond, scope, True)
                if _reads_bag(cond):
                    self._over_bags.append((term, scope))
                else:
                    required = self._required(term, scope)
                    if required not in self.requirements:
                        self.requirements.append(required)
            case UMul(args=args):
                for f in args:
                    self.read(f, scope, term)
            case UAdd(args=args):
                self.read(args[0], scope)
            case UMonus(left=left, right=Nat(value=n)):
                self._at_least(left, scope, n + 1)
            case Squash(arg=arg) | UMonus(left=arg):
                self.read(arg, scope)
            case UMin(left=left, right=right):
                self.read(left, scope)
                self.read(right, scope)
            case Rel(table=table, arg=Tuple() as arg) if not dangling(arg):
                if (table, arg) not in self._fixed_by:
                    v = self._fixed_by[(table, arg)] = self._new_variable()
                    self._tables[v] = table
                    self._fixed[v] = arg
                    self._literals[BVar(v, arg.sort)] = arg
                    for j, item in enumerate(arg.items):
                        self._literals[Attr(BVar(v, arg.sort), j)] = item
            case Rel(table=table, arg=arg):
                v = self.variable(arg, scope)
                if v not in self._tables:
                    self._tables[v] = table
                    self.rows.append((table, v))
                self._made_for(v, (term if summand is None else summand, term))
            case Sigma():
                self._at_least(term, scope, 1)
            case App(fn=fn, arg=arg):
                self._bag(fn, scope, arg)
            case _:
                raise TypeError(f"not a U term: {term}")

    def _at_least(self, term: Term, scope: Scope, n: int) -> None:
        """Read the U term `term` so that it is `n` at least: a `Σ` read once, its rows
        to be written as `n` copies; any other term once (§6.3)."""
        match term:
            case UAdd(args=args):
                self._at_least(args[0], scope, n)
            case Sigma(bag=Lam() as bag):
                key = _reading_key(bag, scope)

                def summand() -> None:
                    self._reads[key] = 1
                    self._summand(term, scope, key, False)

                self._once(key, n, summand)
            case Sigma(bag=bag):
                self._once(
                    _reading_key(bag, scope), n, lambda: self._bag(bag, scope, None)
                )
            case _:
                self.read(term, scope)

    def _once(self, key: tuple[Term, Scope], n: int, read: Callable[[], None]) -> None:
        """Read a bag once by `read`, unless it was, and count its rows `n` times:
        reads the context cannot tell apart are one read written as copies (§6.3)."""
        if key not in self._done:
            # A bag read already for other rows is not read again, but a count
            # needs a read of its own to copy.
            if self._reads.get(key) and n == 1:
                return
            self._done.add(key)
            if n > 1:
                self._members[key] = set()
                self._within((*self._open, key), read)
            else:
                read()
        if n > 1 and key in self._members:
            _, before = self.copies.get(key, (self._members[key], 1))
            self.copies[key] = (self._members[key], max(n, before))

    def _within(self, owners: _Owners, read: Callable[[], None]) -> None:
        """Run `read` with `owners` the counted reads being read."""
        outer = self._open
        self._open = owners
        read()
        self._open = outer

    def _required(self, term: Term, scope: Scope) -> Term:
        """The condition `term` over the row variables, each variable of `scope` the
        input of its own, and each scalar subterm that reads none at its value, as
        the concolic run evaluates what reads no input."""
        return _folded(self._over(term, scope), self._params)

    def _over(self, term: Term, scope: Scope) -> Term:
        """`term` over the variables of `scope`, each index the variable it reads, a
        fixed row's at its literal."""
        over = rename(term, {i: v for i, v in enumerate(reversed(scope))})
        return self._fixed_at(over)

    def _fixed_at(self, term: Term) -> Term:
        """`term`, over the variables, with each fixed row's cells at their values."""
        return replaced(term, self._literals) if self._literals else term

    def _summand(
        self, term: Term, scope: Scope, key: tuple[Term, Scope], element: bool
    ) -> None:
        """Read the summand of the U term `term` under `scope`, whose last variable
        is the read's element when `element`: its binders bound onto rows the
        reading holds where they meet it, else made rows (§6.3)."""
        sorts, flattened = _summand_of(term)
        n = len(sorts)
        found = tuple(f.term for f in flattened)
        # An element that is a row of a table, a fresh variable, binds like a binder.
        row = (
            _element_row(found, n)
            if element and scope[-1] not in self._tables
            else None
        )
        bound = self._binding(found, n, scope, key, element, row)
        if bound is not None and row is not None:
            self._same_row(scope[-1], bound[n], row)
        variables = [
            bound[i] if bound is not None and i in bound else self._new_variable()
            for i in reversed(range(n))
        ]
        inner = (*scope, *variables)
        if self._open and self._open[-1] == key:
            # A counted read's own summand: its copies are new bindings of it, not of
            # another read of the same bag, and of its binders outside every squash,
            # since a squash counts each element once.
            own = len(sigmas(addends(term)[0])[0])
            self._binders.setdefault(
                key, (scope[-1] if element else None, tuple(variables[:own]))
            )
        held = self._held_by.setdefault(key, set())
        if bound is None:
            pending = flattened
        else:
            checked = set(_checked(found, n, element and row is None))
            pending = tuple(f for f in flattened if f.term not in checked)
            # A table atom bound onto a held row was made that row (§6.5).
            for f in flattened:
                match f.term, f.original:
                    case Rel(arg=BVar(index=i)), Rel() as atom if f.term in checked:
                        if i < n:
                            self._made_for(inner[-1 - i], (f.summand, atom))
                        elif i == n and row is not None:
                            self._made_for(bound[n], (f.summand, atom))
        # The summand's rows and plain conditions first, so that each sub-bag read
        # meets them to bind to; each factor as the context holds it, over its own
        # binders, so that it names its atoms as the run does.
        for f in sorted(pending, key=lambda f: _reads_bag(f.term)):
            frame = (*scope, *(variables[p] for p in f.frame))
            self.read(f.original, frame, f.summand)
        held.update(v for v in variables if v in self._tables)
        if bound is not None and row is not None:
            held.add(bound[n])

    def _binding(
        self,
        found: Sequence[Term],
        n: int,
        scope: Scope,
        key: tuple[Term, Scope],
        element: bool,
        row: Rel | None,
    ) -> dict[int, int] | None:
        """The rows the reading holds that a summand's `n` binders bind to, by their
        indices, each table atom onto a row of its table no read of the same bag
        holds, each factor that reads no element onto a factor the reading holds or
        an equality its classes imply, the binders without a table atom through
        their definitions; None when there is none (§6.3). An element that is a row
        of a table, `row` its table atom, binds as a binder does, at index `n`."""
        tables = _own_tables(found, n + (row is not None))
        if not tables:
            return None
        defined = _defined(found, n, frozenset(tables))
        if defined is None:
            return None
        through = Substitution(defined)
        checks: list[tuple[Term, frozenset[int]]] = []
        for f in _checked(found, n, element and row is None):
            g = through(f)
            reads = frozenset(i for i in dangling(g) if i in tables or i < n)
            if reads - tables.keys():
                return None
            checks.append((g, reads))
        taken = self._held_by.get(key, set())
        outer = {n + j: v for j, v in enumerate(reversed(scope)) if n + j not in tables}
        join = _Join(self, tables, checks, taken, outer)
        if not all(join.holds(g, {}) for g, reads in checks if not reads):
            return None
        return join.bind({})

    def _same_row(self, element: int, row: int, atom: Rel) -> None:
        """Make the element variable `element` the held row `row` it binds to: each of
        its cells in that row's cell's class; it makes no row of its own."""
        sort = atom.arg.sort
        assert isinstance(sort, TupleSort)
        for j, column in enumerate(sort.columns):
            self._union(
                self._touched((row, j), column), self._touched((element, j), column)
            )

    def _implied(
        self,
        factor: Term,
        tests: Mapping[Cell, list[_Test]],
        fixed: Mapping[Cell, Value],
    ) -> bool:
        """Whether `factor`, over the variables, is an equality the classes imply:
        each pair it equates two cells of one class, or a cell and a constant its
        class is tested equal to or fixed at; `tests` and `fixed` by class."""
        match factor:
            case Indicator(
                cond=EQ3(left=left, right=right) | NullSafeEQ(left=left, right=right)
            ):
                return all(
                    a == b
                    or self._equal(a, b, tests, fixed)
                    or self._equal(b, a, tests, fixed)
                    for a, b in column_pairs(left, right)
                )
        return False

    def _equal(
        self,
        a: Term,
        b: Term,
        tests: Mapping[Cell, list[_Test]],
        fixed: Mapping[Cell, Value],
    ) -> bool:
        """Whether the classes make the cell `a` equal to `b`, a cell or a constant."""
        x = _variable_cell(a)
        if x is None or x not in self._parent:
            return False
        root = self._find(x)
        y = _variable_cell(b)
        if y is not None:
            return y in self._parent and self._find(y) == root
        match b:
            case Const(value=value):
                if root in fixed:
                    return bool(fixed[root] == value)
                return any(
                    t.holds
                    and isinstance(t.condition, (EQ3, NullSafeEQ))
                    and constants(t.condition) == (value,)
                    for t in tests.get(root, [])
                )
        return False

    def expand(self) -> None:
        """Read the bags met so far, and those they meet, each once for the rows it
        reads: a count's first, its rows counted as often as its tests ask (§6.3)."""
        while self._bags or self._counts or self._compared:
            if self._counts:
                bag, scope, cell, owners = self._counts.pop(0)
                count = self._count_reads(cell)
            elif self._compared:
                _, (bag, scope, owners, tests) = self._compared.popitem()
                count = _fewest_reads(
                    [cond for cond, _, _ in tests],
                    partial(_compared_hold, tests, self._params),
                )
            else:
                bag, scope, owners = self._bags.pop(0)
                count = 1
            # A count its tests want `0` reads its bag no time.
            if count:
                self._within(owners, partial(self._read_once, bag, scope, count))

    def _read_once(self, bag: Term, scope: Scope, n: int) -> None:
        self._once(_reading_key(bag, scope), n, lambda: self._bag(bag, scope, None))

    def aggregated(self) -> list[Term]:
        """The conditions over bags whose aggregates and scalar subqueries are all
        stated over the reads of their bags, each written so, a requirement over the
        row variables (§6.3)."""
        found: list[Term] = []
        for term, scope in self._over_bags:
            mapping = {i: v for i, v in enumerate(reversed(scope))}
            stated: dict[Term, Term] = {}
            for read in _read_whole(term):
                value = self._over_reads(read, scope)
                if value is None:
                    break
                stated[rename(read, mapping)] = value
            else:
                over = self._fixed_at(_Replaced(stated)(rename(term, mapping)))
                if not _reads_bag(over):
                    found.append(_folded(over, self._params))
        return found

    def _over_reads(self, read: Term, scope: Scope) -> Term | None:
        """The aggregate or scalar subquery `read` as a term over the elements of
        its bag's reads, each counted as often as its read's rows are copied; None
        when the bag was not read."""
        match read:
            case Aggregate(bag=bag) | Scalar(bag=bag):
                pass
            case _:
                raise TypeError(f"not read whole: {read}")
        key = _reading_key(bag, scope)
        elements = self._elements.get(key, [])
        if not elements:
            return None
        param = _param(bag)
        if isinstance(read, Scalar):
            assert isinstance(param, TupleSort)
            return Attr(BVar(elements[0], param), 0)
        _, n = self.copies.get(key, (range(0), 1))
        if isinstance(param, TupleSort):
            assert isinstance(read, Count)
            return literal(len(elements) * n, INT)
        assert isinstance(param, ScalarSort)
        return _aggregate_of(read, [(BVar(v, param), n) for v in elements], param)

    def keyed(self, schema: Schema) -> None:
        """Make the rows of a table whose key columns the reading equates one row,
        with the conditions of both: the key's dependency, as the chase applies it
        (§6.3, §8.2). A fixed row stays, and a made row equal to it is the fixed
        row."""
        while True:
            seen: dict[tuple[tuple[str, ...], tuple[Cell, ...]], int] = {}
            same: dict[int, int] = {}
            for v, name in sorted(
                self._tables.items(), key=lambda e: e[0] not in self._fixed
            ):
                for key in schema.table(name).key_columns:
                    cells = [(v, j) for j in key]
                    if all(c in self._parent for c in cells):
                        roots = tuple(self._find(c) for c in cells)
                        other = seen.setdefault((name, roots), v)
                        if other != v and v not in self._fixed:
                            same[v] = other
            if not same:
                return
            self._merged(same, schema)

    def _merged(self, same: Mapping[int, int], schema: Schema) -> None:
        """Make each row of `same` the row it maps to: their cells one class each, and
        every requirement, condition, element and binder over the first over the
        second. The variables a read holds keep the first, whose cells are still in
        their classes."""
        for v, other in same.items():
            table = schema.table(self._tables.pop(v))
            for j, column in enumerate(table.columns):
                self._union(
                    self._touched((other, j), column.sort),
                    self._touched((v, j), column.sort),
                )
            self._atoms.setdefault(other, set()).update(self._atoms.pop(v, ()))
        self.rows = [(t, w) for t, w in self.rows if w not in same]
        self.requirements = list(
            dict.fromkeys(rename(r, dict(same)) for r in self.requirements)
        )
        self._over_bags = [
            (t, tuple(same.get(w, w) for w in scope)) for t, scope in self._over_bags
        ]
        self._elements = {
            key: [same.get(w, w) for w in found]
            for key, found in self._elements.items()
        }
        self._binders = {
            key: (
                None if element is None else same.get(element, element),
                tuple(same.get(w, w) for w in binders),
            )
            for key, (element, binders) in self._binders.items()
        }

    def _bag(self, fn: Term, scope: Scope, arg: Term | int | None) -> None:
        match fn:
            case OrderBy(bag=inner) | Limit(bag=inner):
                self._bag(inner, scope, arg)
            case Lam(body=body):
                key = _reading_key(fn, scope)
                self._reads[key] = self._reads.get(key, 0) + 1
                element = self.variable(arg, scope)
                self._elements.setdefault(key, []).append(element)
                self._summand(body, (*scope, element), key, True)
            case _:
                raise TypeError(f"not a bag: {fn}")

    def _condition(self, cond: Term, scope: Scope, holds: bool) -> None:
        """Read the condition `cond`, wanted TRUE (`holds`) or not TRUE."""
        tested = _tested(cond)
        if tested is not None:
            index, column = tested
            cell = self._touched((scope[-1 - index], column), _sort(cond, index))
            test = _Test(cond, len(scope), index, column, holds)
            tests = self._tests.setdefault(cell, [])
            if test not in tests:
                tests.append(test)
            return
        match cond, holds:
            case (And3(args=args), True) | (Or3(args=args), False):
                for a in args:
                    self._condition(a, scope, holds)
            case (And3(args=args), False) | (Or3(args=args), True):
                self._condition(args[0], scope, holds)
            case Not3(arg=arg), _:
                self._condition(arg, scope, not holds)
            case _ if (compared := compared_count(cond)) is not None:
                _, side = compared
                count = _counted_side(side)
                assert count is not None
                key = _reading_key(count.bag, scope)
                comparisons: list[tuple[Term, Term, bool]] = []
                entry = (count.bag, scope, self._open, comparisons)
                self._compared.setdefault(key, entry)[3].append((cond, side, holds))
            case (
                (EQ3(left=left, right=right) | NullSafeEQ(left=left, right=right)),
                True,
            ):
                for a, b in column_pairs(left, right):
                    self._equated(a, b, scope)
            case Exists(bag=bag), True:
                self._bags.append((bag, scope, self._open))
            case _, True:
                self._bags.extend((bag, scope, self._open) for bag in _sub_bags(cond))
            case _, False:
                return

    def _equated(self, a: Term, b: Term, scope: Scope) -> None:
        """Read `a = b`: two cells one class; a cell and a count, the count's bag as
        often as its tests ask; a cell and a scalar subquery, the cell the
        subquery's element; else the sub-bags of either side once."""
        x, y = self._cell(a, scope), self._cell(b, scope)
        if x is not None and y is not None:
            self._union(x, y)
            return
        if x is not None:
            cell, other = x, b
        elif y is not None:
            cell, other = y, a
        else:
            for side in (a, b):
                self._bags.extend((bag, scope, self._open) for bag in _sub_bags(side))
            return
        counted = _counted_side(other)
        if counted is not None:
            self._counts.append((counted.bag, scope, cell, self._open))
            return
        match other:
            case Scalar(bag=bag):
                param = _param(bag)
                v = self.variable(None, scope)
                column = 0 if isinstance(param, TupleSort) else None
                self._union(cell, self._touched((v, column), other.sort))
                self._bag(bag, scope, v)
            case _:
                self._bags.extend((bag, scope, self._open) for bag in _sub_bags(other))

    def _cell(self, term: Term, scope: Scope) -> Cell | None:
        """The cell `term` is, if it is one."""
        match term:
            case Attr(row=BVar(index=i), index=c):
                return self._touched((scope[-1 - i], c), term.sort)
            case Attr(row=Tuple(items=items), index=c):
                return self._cell(items[c], scope)
            case BVar(index=i) if not isinstance(term.sort, TupleSort):
                return self._touched((scope[-1 - i], None), term.sort)
        return None

    def _touched(self, cell: Cell, sort: Sort) -> Cell:
        self._parent.setdefault(cell, cell)
        if isinstance(sort, ScalarSort):
            self._sorts.setdefault(cell, sort)
        return cell

    def _find(self, cell: Cell) -> Cell:
        while (up := self._parent[cell]) != cell:
            # Path halving keeps every chain short.
            self._parent[cell] = self._parent[up]
            cell = up
        return cell

    def _union(self, a: Cell, b: Cell) -> None:
        self._parent[self._find(b)] = self._find(a)

    # ---- values ---------------------------------------------------------------

    def _count_reads(self, cell: Cell) -> int:
        """The fewest reads of the bag of a count `cell` is equated with that pass
        the tests of its class (`_fewest_reads`)."""
        tests = self._class_tests().get(self._find(cell), [])
        return _fewest_reads(
            [t.condition for t in tests],
            lambda n: all(_passes(t, n, self._params) for t in tests),
        )

    def values(self, fresh: FreshValues, schema: Schema) -> dict[Cell, Value]:
        """The value of each cell of a row: its class's value by the CSP for the
        class's tests and `schema`'s conditions on its cells (`_class_value`); else a
        fresh value (§6.4)."""
        members: dict[Cell, list[Cell]] = {}
        for cell in self._parent:
            members.setdefault(self._find(cell), []).append(cell)
        by_class = self._class_tests()
        found: dict[Cell, Value] = {}
        for root, cells in members.items():
            fixed = [self._fixed_value(c) for c in cells if c[0] in self._fixed]
            if fixed:
                for cell in cells:
                    found[cell] = fixed[0]
                continue
            sort = next((self._sorts[c] for c in cells if c in self._sorts), None)
            if sort is None:
                continue
            conditions = [
                *map(_test_requirement, by_class.get(root, [])),
                *(g for c in cells for g in self._schema_conditions(c, schema)),
            ]
            value = _class_value(conditions, sort, fresh, self._params)
            if value is not None:
                fresh.hold(value, sort)
            for cell in cells:
                found[cell] = value
        return found

    def _schema_conditions(self, cell: Cell, schema: Schema) -> Iterator[Term]:
        """The conditions `schema` puts on `cell` alone, over `BVar(0)`: each conjunct
        of its table's CHECKs that reads its column and nothing else, TRUE or
        UNKNOWN (§8.2)."""
        v, j = cell
        name = self._tables.get(v)
        if name is None or j is None:
            return
        table = schema.table(name)
        column = Attr(BVar(0, table.row_sort), j)
        for check in table.checks:
            for factor in conjuncts(Indicator(check.body)):
                assert isinstance(factor, Indicator)
                g = factor.cond
                if not _reads_bag(g) and {(i, k) for i, k, _ in _cells(g)} == {(0, j)}:
                    met = replaced(g, {column: BVar(0, column.sort)})
                    yield Indicator(Or3((met, IsNull(met))))

    def root(self, cell: Cell) -> Cell | None:
        """The root of the class that holds `cell`; None when none does."""
        return self._find(cell) if cell in self._parent else None

    def copied(
        self, key: tuple[Term, Scope], members: set[int], schema: Schema
    ) -> tuple[frozenset[Cell], frozenset[int]]:
        """What a copy of the counted read `key`, of the variables `members`, varies,
        and the rows it makes new: as a bound context's slice (§6.1), a new binding of
        the read's summand, the fewest rows it makes new. It is new in one binder: a
        new row of a table binder, or a free class of any other binder, an element of
        a grouped bag; of a bag of groups, a free class of its element too. The rows
        that hold a class it varies are new, and each key of a new row is new in one
        column, the free class equated with it that reaches the fewest rows varied
        where none is; every other row is the read's own (§6.3)."""
        free = self.free(members)
        made = {v for v in members if v in self._tables and v not in self._fixed}
        holding: dict[Cell, set[int]] = {}
        for cell in self._parent:
            if cell[0] in made:
                holding.setdefault(self._find(cell), set()).add(cell[0])

        def close(
            varying: set[Cell], new: set[int]
        ) -> tuple[frozenset[Cell], frozenset[int]] | None:
            while True:
                new |= {v for root in varying for v in holding.get(root, ())}
                grown = False
                for v in sorted(new):
                    for columns in schema.table(self._tables[v]).key_columns:
                        roots = [self.root((v, j)) for j in columns]
                        if any(r is None or r in varying for r in roots):
                            continue
                        options = [r for r in roots if r in free]
                        if not options:
                            return None
                        varying.add(min(options, key=lambda r: len(holding.get(r, ()))))
                        grown = True
                if not grown:
                    return frozenset(varying), frozenset(new)

        classes: dict[int, set[Cell]] = {}
        for cell in self._parent:
            classes.setdefault(cell[0], set()).add(self._find(cell))
        bag = key[0]
        grouped = isinstance(bag, Lam) and isinstance(bag.body, Squash)
        element, binders = self._binders.get(key, (None, ()))
        # An element bound by a table atom is a row of the read like its binders.
        own = (*binders, *([element] if element in made else []))
        varied = [v for v in binders if v not in made]
        if grouped and element is not None and element not in made:
            varied.append(element)
        starts: list[tuple[set[Cell], set[int]]] = [
            (set(), {v}) for v in own if v in made
        ]
        for v in varied:
            starts.extend(
                ({root}, set()) for root in sorted(free & classes.get(v, set()))
            )
        plans = [p for p in (close(*start) for start in starts) if p is not None]
        if not plans:
            return frozenset(), frozenset()
        return min(plans, key=lambda p: len(p[1]))

    def free(self, span: set[int]) -> frozenset[Cell]:
        """The classes, by their roots, whose cells are all of the variables of `span`
        and that nothing reads but equalities of cells: no test, fixed row or other
        requirement. Copies of a read give each a fresh value (§6.3)."""
        members: dict[Cell, list[Cell]] = {}
        for cell in self._parent:
            members.setdefault(self._find(cell), []).append(cell)
        read = set(self._class_tests()) | set(self._fixed_roots())
        for requirement in self.requirements:
            read.update(
                self._find(c) for c in _read_cells(requirement) if c in self._parent
            )
        return frozenset(
            root
            for root, cells in members.items()
            if root not in read and all(c[0] in span for c in cells)
        )

    def _fixed_roots(self) -> dict[Cell, Value]:
        """The value of each class that holds a fixed row's cell, by its root."""
        return {
            self._find(c): self._fixed_value(c)
            for c in self._parent
            if c[0] in self._fixed
        }

    def _fixed_value(self, cell: Cell) -> Value:
        """The value of a fixed row's cell."""
        v, j = cell
        row = self._fixed[v]
        item = row if j is None else row.items[j]
        return evaluate_value(item, {}, self._params)

    def _class_tests(self) -> dict[Cell, list[_Test]]:
        """The tests of each class, by its root."""
        found: dict[Cell, list[_Test]] = {}
        for cell, tests in self._tests.items():
            found.setdefault(self._find(cell), []).extend(tests)
        return found


# ---- solving ------------------------------------------------------------------


def _solved(
    reading: _Reading,
    fresh: FreshValues,
    schema: Schema,
    params: Params,
    solvers: Solvers,
) -> dict[Cell, Value]:
    """The value of each cell of `reading`: its class's value by the tests, then each
    component of the requirements those values do not make `1` solved by `solve` over
    no rows (`solve_components`), with them as the current values, which the CSP
    tries after its own candidates; a component without a solution keeps them (§6.4,
    §7.4)."""
    values = reading.values(fresh, schema)
    if not reading.requirements:
        return values
    tables = {v: schema.table(name) for name, v in reading.rows}
    current: dict[Term, Value] = {}
    never_null: set[Term] = set()
    for c in frozenset().union(*map(variables, reading.requirements)):
        match c:
            case Attr(row=BVar(index=v), index=j):
                current[c] = values.get((v, j))
                if v in tables and not tables[v].columns[j].nullable:
                    never_null.add(c)
            case BVar(index=v):
                current[c] = values.get((v, None))
    hinted = [(c, [] if value is None else [value]) for c, value in current.items()]
    empty: Database = {t.name: {} for t in schema.tables}
    encodings = Encodings(solvers, schema)

    def answer(
        component: Sequence[Term],
        assumed: Sequence[Term],
        hints: Mapping[Term, Sequence[Value]],
    ) -> Outcome:
        found = solve(
            component,
            empty,
            schema,
            params,
            encodings,
            hints,
            current,
            fresh.first,
            frozenset(never_null),
            assumed,
        )
        # A component without a solution keeps the values by the tests: no values.
        return found if isinstance(found, dict) else {}

    solve_components(
        reading.requirements, (), current, hinted, params, answer, current.update
    )
    for c, value in current.items():
        match c:
            case Attr(row=BVar(index=v), index=j):
                values[(v, j)] = value
            case BVar(index=v):
                values[(v, None)] = value
        if value is not None:
            assert isinstance(c.sort, ScalarSort)
            fresh.hold(value, c.sort)
    return values


def _folded(term: Term, params: Params) -> Term:
    """`term` with each scalar subterm that reads no input at its value, each subterm
    folded once."""
    done: dict[Term, Term] = {}

    def fold(t: Term) -> Term:
        found = done.get(t)
        if found is None:
            found = done[t] = _fold_step(t, params, fold)
        return found

    return fold(term)


def _fold_step(term: Term, params: Params, fold: Callable[[Term], Term]) -> Term:
    match term:
        case Const():
            return term
    if isinstance(term.sort, ScalarSort) and not variables(term):
        return literal(evaluate_value(term, {}, params), term.sort)
    if not term.children:
        return term
    return term.rebuild([fold(c) for c in term.children])


class _Join:
    """A summand's binders bound onto rows the reading holds, as the evaluator joins:
    at each step the binder with the fewest rows left, those found by probing an
    index of the rows' cells at each equality whose other side is bound, every factor
    checked once its binders are; the first binding found. One binding's state
    (§6.3)."""

    def __init__(
        self,
        reading: _Reading,
        tables: Mapping[int, tuple[str, ...]],
        checks: Sequence[tuple[Term, frozenset[int]]],
        taken: Container[int],
        outer: Mapping[int, int],
    ) -> None:
        self._reading = reading
        self._tables = tables
        self._checks = checks
        self._outer = outer
        self._tests = reading._class_tests()
        self._fixed = reading._fixed_roots()
        # Inside a counted read, rows bind to its own alone, so that its copies are
        # rows of their own.
        own = reading._members[reading._open[-1]] if reading._open else None
        self._rows = {
            table: [
                v
                for v, t in reading._tables.items()
                if t == table and v not in taken and (own is None or v in own)
            ]
            for table in set(tables.values())
        }
        self._indexes: dict[tuple[tuple[str, ...], int], dict[object, set[int]]] = {}
        self._probes: dict[int, list[tuple[int, Term]]] = {i: [] for i in tables}
        for g, _ in checks:
            match g:
                case Indicator(
                    cond=EQ3(left=left, right=right)
                    | NullSafeEQ(left=left, right=right)
                ):
                    for a, b in column_pairs(left, right):
                        for side, other in ((a, b), (b, a)):
                            match side:
                                case Attr(row=BVar(index=i), index=j) if i in tables:
                                    self._probes[i].append((j, other))

    def bind(self, mapping: dict[int, int]) -> dict[int, int] | None:
        """A binding of every binder extending `mapping`; None when there is none."""
        left = [i for i in self._tables if i not in mapping]
        if not left:
            return mapping
        pools = {i: self._pool(i, mapping) for i in left}
        i = min(left, key=lambda b: len(pools[b]))
        for v in pools[i]:
            extended = {**mapping, i: v}
            if all(
                self.holds(g, extended)
                for g, reads in self._checks
                if i in reads and reads <= extended.keys()
            ):
                found = self.bind(extended)
                if found is not None:
                    return found
        return None

    def holds(self, g: Term, mapping: Mapping[int, int]) -> bool:
        """Whether the factor `g` holds of the rows `mapping` binds: one the reading
        holds, an equality its classes imply, or a condition on fixed rows alone TRUE
        of their values; one over a bag reads the database, which the reading does
        not hold."""
        reading = self._reading
        over = reading._fixed_at(rename(g, {**self._outer, **mapping}))
        if over in reading._held or reading._implied(over, self._tests, self._fixed):
            return True
        return (
            not dangling(over)
            and isinstance(over, Indicator)
            and not _reads_bag(over.cond)
            and evaluate_value(over.cond, {}, reading._params) is True
        )

    def _pool(self, i: int, mapping: Mapping[int, int]) -> list[int]:
        """The rows the binder `i` may take: of its table, those an index gives at
        each equality whose other side `mapping` binds."""
        table = self._tables[i]
        pool = self._rows[table]
        for j, other in self._probes[i]:
            key = self._key(other, mapping)
            if key is None:
                continue
            hits = self._index(table, j).get(key, set())
            pool = [v for v in pool if v in hits]
        return pool

    def _key(self, term: Term, mapping: Mapping[int, int]) -> object | None:
        """What a cell equal to `term` holds under `mapping`: the class of a cell, or
        a constant; None while `term` reads a binder `mapping` leaves free, or is
        neither."""
        if any(i not in mapping and i not in self._outer for i in dangling(term)):
            return None
        reading = self._reading
        over = reading._fixed_at(rename(term, {**self._outer, **mapping}))
        match over:
            case Const(value=value):
                return ("value", value)
        cell = _variable_cell(over)
        if cell is None or cell not in reading._parent:
            return None
        return ("class", reading._find(cell))

    def _index(self, table: tuple[str, ...], j: int) -> dict[object, set[int]]:
        """The rows of `table` by what their column `j` holds: its class, and the
        constant that class is fixed at or tested equal to (`_Reading._equal`)."""
        found = self._indexes.get((table, j))
        if found is None:
            found = self._indexes[(table, j)] = {}
            for v in self._rows[table]:
                for key in self._keys((v, j)):
                    found.setdefault(key, set()).add(v)
        return found

    def _keys(self, cell: Cell) -> list[object]:
        reading = self._reading
        if cell not in reading._parent:
            if cell[0] in reading._fixed:
                return [("value", reading._fixed_value(cell))]
            return []
        root = reading._find(cell)
        keys: list[object] = [("class", root)]
        if root in self._fixed:
            keys.append(("value", self._fixed[root]))
        for t in self._tests.get(root, []):
            if t.holds and isinstance(t.condition, (EQ3, NullSafeEQ)):
                found = constants(t.condition)
                if len(found) == 1:
                    keys.append(("value", found[0]))
        return keys


# ---- terms read -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Factor:
    """A factor of a summand read flattened (`_summand_of`): `term` over all the
    summand's binders, as its binding joins it; `original` as the context holds it,
    a factor of the product `summand`, over the binders of its own Σs and those
    around them, `frame`, by their positions among the summand's, outermost first."""

    term: Term
    original: Term
    summand: Term
    frame: tuple[int, ...]


@per_term
def _summand_of(term: Term) -> tuple[tuple[Sort, ...], tuple[_Factor, ...]]:
    """The binders, outermost first, and the factors of the summand a reading reads
    of the U term `term`: its first addend, with the first addend of each squash
    factor flattened into it, `‖Σ_x f·‖Σ_y g‖‖` as `Σ_x Σ_y f·g` (§6.3). Each factor
    is kept as the context holds it too, so that the core names a table atom by the
    product the run joins it in (§6.5)."""
    first = addends(term)
    if not first:
        return (), ()
    sorts, body = sigmas(first[0])
    binders = list(sorts)
    frame = tuple(range(len(sorts)))
    pending = [(f, body, frame) for f in factors(body)]
    while True:
        for f, _, outer in pending:
            match f:
                case Squash(arg=arg) if addends(arg):
                    inner, inner_body = sigmas(addends(arg)[0])
                    own = (*outer, *range(len(binders), len(binders) + len(inner)))
                    binders.extend(inner)
                    pending = [p for p in pending if p[0] is not f or p[2] != outer]
                    pending.extend((g, inner_body, own) for g in factors(inner_body))
                    break
        else:
            n = len(binders)
            return tuple(binders), tuple(
                _Factor(_joined(f, frame, n), f, summand, frame)
                for f, summand, frame in pending
            )


def _joined(term: Term, frame: tuple[int, ...], n: int) -> Term:
    """`term`, over the binders at the positions `frame` of a summand's `n` and those
    around the summand, over all `n`: the frame's binder `i` the position's index,
    every other index past the summand's binders."""
    width = len(frame)
    return rename(
        term,
        {
            i: n - 1 - frame[-1 - i] if i < width else i - width + n
            for i in dangling(term)
        },
    )


def _defined(
    found: Sequence[Term], n: int, tables: frozenset[int]
) -> dict[int, Term] | None:
    """The value of each of a summand's `n` binders that no table atom binds, by its
    definition among `found`; None when one has none."""
    defined: dict[int, Term] = {}
    for i in range(n):
        if i in tables:
            continue
        value = next((v for f in found if (v := bound_value(f, i)) is not None), None)
        if value is None:
            return None
        defined[i] = value
    return defined


def _defines_own(f: Term, n: int, tables: Container[int]) -> bool:
    """Whether `f` defines one of a summand's `n` binders no table atom binds."""
    return any(bound_value(f, i) is not None for i in range(n) if i not in tables)


def _element_row(found: Sequence[Term], n: int) -> Rel | None:
    """The table atom among `found`, a summand with `n` binders, that binds the
    variable just outside them, the read's element, if one does."""
    return next(
        (
            f
            for f in found
            if isinstance(f, Rel) and isinstance(f.arg, BVar) and f.arg.index == n
        ),
        None,
    )


def _own_tables(found: Sequence[Term], n: int) -> dict[int, tuple[str, ...]]:
    """The table of each of a summand's `n` binders a table atom among `found`
    binds."""
    return {
        f.arg.index: f.table
        for f in found
        if isinstance(f, Rel) and isinstance(f.arg, BVar) and f.arg.index < n
    }


def _checked(found: Sequence[Term], n: int, element: bool) -> Iterator[Term]:
    """The factors of a summand with `n` binders a binding must find held: those
    that read no element (the variable just outside the binders, when `element`)
    and define no binder without a table atom."""
    tables = _own_tables(found, n)
    for f in found:
        if element and n in dangling(f):
            continue
        if _defines_own(f, n, tables):
            continue
        yield f


def _read_cells(factor: Term) -> frozenset[Cell]:
    """The cells a requirement over the variables reads beyond equating them: of an
    equality, the cells of each pair of its columns that is not two cells; of any
    other condition, every cell it reads."""
    match factor:
        case Indicator(
            cond=EQ3(left=left, right=right) | NullSafeEQ(left=left, right=right)
        ):
            found: frozenset[Cell] = frozenset()
            for a, b in column_pairs(left, right):
                if _variable_cell(a) is None or _variable_cell(b) is None:
                    found |= _variable_cells(a) | _variable_cells(b)
            return found
    return _variable_cells(factor)


@per_term
def _variable_cells(term: Term) -> frozenset[Cell]:
    """The cells a term over the variables reads."""
    found = _variable_cell(term)
    if found is not None:
        return frozenset({found})
    return frozenset().union(*map(_variable_cells, term.children))


def _variable_cell(term: Term) -> Cell | None:
    """The cell a term over the variables is, if it is one."""
    match term:
        case Attr(row=BVar(index=v), index=c):
            return v, c
        case BVar(index=v) if not isinstance(term.sort, TupleSort):
            return v, None
    return None


def _reading_key(bag: Term, scope: Scope) -> tuple[Term, Scope]:
    """`bag`'s body with the variables of `scope` it reads: one read gives its rows for
    them, wherever it is met, ordered and limited or not."""
    match bag:
        case OrderBy(bag=inner) | Limit(bag=inner):
            return _reading_key(inner, scope)
    return bag, tuple(scope[-1 - i] for i in sorted(dangling(bag)))


def _tested(cond: Term) -> tuple[int, int | None] | None:
    """The one cell `cond` reads, by its variable's index and column, when `cond`
    reads nothing else and no bag; else None."""
    if _reads_bag(cond):
        return None
    cells = _cells(cond)
    if len(cells) != 1:
        return None
    ((index, column, _),) = cells
    return index, column


def _sort(cond: Term, index: int) -> Sort:
    """The sort of the cell of the variable `index` that `cond` reads."""
    for i, _, sort in _cells(cond):
        if i == index:
            return sort
    raise TypeError(f"{cond} reads no variable {index}")


@per_term
def _reads_bag(term: Term) -> bool:
    """Whether `term` holds a bag, a `λ`."""
    return isinstance(term, Lam) or any(_reads_bag(c) for c in term.children)


@per_term
def _cells(term: Term) -> frozenset[tuple[int, int | None, Sort]]:
    """The cells a term that holds no bag reads: each variable's index, its column,
    None for the variable read whole, and the cell's sort."""
    match term:
        case Attr(row=BVar(index=i), index=c):
            return frozenset({(i, c, term.sort)})
        case BVar(index=i):
            return frozenset({(i, None, term.sort)})
    return frozenset().union(*map(_cells, term.children))


def _param(bag: Term) -> Sort:
    """The element sort of a bag."""
    match bag:
        case OrderBy(bag=inner) | Limit(bag=inner):
            return _param(inner)
        case Lam(param=param):
            return param
    raise TypeError(f"not a bag: {bag}")


def _read_whole(term: Term) -> Iterator[Term]:
    """The aggregates and scalar subqueries of `term` outside every bag, each once."""
    seen: set[Term] = set()
    pending = [term]
    while pending:
        t = pending.pop()
        if t in seen or isinstance(t, Lam):
            continue
        seen.add(t)
        match t:
            case Aggregate() | Scalar():
                yield t
            case _:
                pending.extend(t.children)


class _Replaced:
    """A term with each subterm in `stated` replaced by its value there, outside
    every bag, each subterm read once. One call's state."""

    def __init__(self, stated: Mapping[Term, Term]) -> None:
        self._done: dict[Term, Term] = dict(stated)

    def __call__(self, term: Term) -> Term:
        found = self._done.get(term)
        if found is None:
            found = self._done[term] = (
                term
                if not term.children or isinstance(term, Lam)
                else term.rebuild([self(c) for c in term.children])
            )
        return found


def _aggregate_of(
    read: Term, elements: Sequence[tuple[Term, int]], sort: ScalarSort
) -> Term:
    """The aggregate `read` over `elements`, each with how often it counts, by its
    definition: `SUM` the sum of the elements not NULL, NULL when every one is;
    `COUNT` how many are not NULL; `AVG` the one over the other; `MIN` and `MAX` the
    least and the greatest not NULL (§6.3)."""
    nulls = [IsNull(e) for e, _ in elements]
    every_null = nulls[0] if len(nulls) == 1 else And3(tuple(nulls))
    counted = _added(
        [
            Case(((n, literal(0, INT)),), literal(w, INT))
            for n, (_, w) in zip(nulls, elements)
        ]
    )
    match read:
        case Count():
            return counted
        case Sum() | Avg():
            total = arithmetic_result(sort)
            assert isinstance(total, ScalarSort)
            summed = _added(
                [
                    Case(
                        ((n, numeral(0, total)),),
                        e if w == 1 else Mul(e, numeral(w, total)),
                    )
                    for n, (e, w) in zip(nulls, elements)
                ]
            )
            if isinstance(read, Sum):
                return Case(((every_null, Null(total)),), summed)
            result = read.sort
            assert isinstance(result, ScalarSort)
            mean = Div(Cast(summed, result), Cast(counted, result))
            return Case(((every_null, Null(result)),), mean)
        case Min() | Max():
            better = LT3 if isinstance(read, Min) else GT3
            found, *rest = [e for e, _ in elements]
            for e in rest:
                found = Case(
                    (
                        (IsNull(e), found),
                        (IsNull(found), e),
                        (better(e, found), e),
                    ),
                    found,
                )
            return found
    raise TypeError(f"no definition over elements for {type(read).__name__}")


def numeral(n: int, sort: ScalarSort) -> Term:
    """The integer `n` as a literal of the numeric `sort`."""
    match sort:
        case DecimalSort():
            return literal(Fraction(n), sort)
        case FloatSort():
            return literal(float(n), sort)
    return literal(n, sort)


def _added(parts: Sequence[Term]) -> Term:
    total = parts[0]
    for part in parts[1:]:
        total = Add(total, part)
    return total


@per_term
def _sub_bags(term: Term) -> tuple[Term, ...]:
    """The bags that the aggregates, scalar subqueries and `EXISTS` of the scalar
    `term` read, outside bags of their own, each once."""
    match term:
        case Aggregate(bag=bag) | Scalar(bag=bag) | Exists(bag=bag):
            return (bag,)
    found: dict[Term, None] = {}
    for child in term.children:
        found.update(dict.fromkeys(_sub_bags(child)))
    return tuple(found)


def _counted_side(side: Term) -> Count | None:
    """The count `side` is, directly or as the one value of a scalar subquery
    (`count_of`), read at `side`'s binders: a scalar subquery's count lies under its
    `λ`, one binder deeper."""
    found = count_of(side)
    if not isinstance(found, Count):
        return None
    count = found if found is side else shift(found, -1)
    assert isinstance(count, Count)
    return count


def _fewest_reads(conditions: Sequence[Term], passes: Callable[[int], bool]) -> int:
    """The fewest reads of a count's bag, from none to the largest integer constant of
    the `conditions` it is compared in plus one, at which `passes`; one when none
    does (§6.2, §6.3)."""
    largest = max(
        (c for cond in conditions for c in constants(cond) if type(c) is int),
        default=0,
    )
    return next((n for n in range(largest + 2) if passes(n)), 1)


def _compared_hold(
    tests: Sequence[tuple[Term, Term, bool]], params: Params | None, n: int
) -> bool:
    """Whether each comparison of `tests`, with the side that is its count, has its
    wanted outcome with the count at `n`."""
    return all(
        (evaluate_value(_at(cond, side, n), {}, params) is True) == holds
        for cond, side, holds in tests
    )


def _at(cond: Term, side: Term, n: int) -> Term:
    """The comparison `cond` with its count's side, one of its children, at `n`."""
    return cond.rebuild([Const(n, INT) if c is side else c for c in cond.children])


def _class_value(
    conditions: Sequence[Term], sort: ScalarSort, fresh: FreshValues, params: Params
) -> Value:
    """The value the CSP gives one class, `BVar(0)` of `sort`, under `conditions`,
    each a test of the fragment since it reads that cell alone (§6.4, §7.3); a fresh
    value where it gives none."""
    x = BVar(0, sort)
    assert all(in_fragment(c) for c in conditions), "a test reads one cell"
    if conditions:
        match propagate(conditions, {}, params, {}, fresh.first, frozenset()):
            case Solved(values=values) if x in values:
                return values[x]
    return fresh.first(sort)


def _test_requirement(test: _Test) -> Term:
    """`test` as a requirement over `BVar(0)`, its cell: its condition, or that it is
    not TRUE. A test holds no bag, so its cell is read under no binder."""
    cell: Term = BVar(test.index, _sort(test.condition, test.index))
    if test.column is not None:
        cell = next(
            t
            for t in _subterms(test.condition)
            if isinstance(t, Attr)
            and t.index == test.column
            and isinstance(t.row, BVar)
            and t.row.index == test.index
        )
    met = replaced(test.condition, {cell: BVar(0, cell.sort)})
    return Indicator(met if test.holds else Or3((Not3(met), IsNull(met))))


def _subterms(term: Term) -> Iterator[Term]:
    yield term
    for child in term.children:
        yield from _subterms(child)


def _passes(test: _Test, value: Value, params: Params | None) -> bool:
    """Whether `test`'s condition has its wanted outcome with its cell at `value`, by
    the evaluator; the other binders are unread."""
    cell: Value = value
    if test.column is not None:
        cell = (*([None] * test.column), value)
    env: list[Value] = [None] * test.width
    env[test.width - 1 - test.index] = cell
    return (
        evaluate_value(test.condition, {}, params, tuple(env)) is True
    ) == test.holds
