"""`concolic`: the concolic domain, a subclass of the evaluator, and a target's rows by
its concolic run (design/generate.md §4.1, §6.5). The inputs are the rows the core of
the context makes (§6.3), each with a presence or a group's multiplicity, and each
made for atoms of the context: where the context asks that a binding of an atom's
summand exist, the atom binds the rows made for it; elsewhere every input row of its
table. Over the database's fixed rows and the inputs, a value that reads an input is
a symbol and a multiplicity that reads one a count (`symbols`); every other value is
the evaluator's, computed by its own code along its own plans, probes and caches. An operator is stated by its behaviour: what it gives
on the fixed rows is a finite map, built once, which a symbol reads (`At`). A lookup
at a symbol on a table's key is one binding, merged; any other lookup, a probe or an
equality the join applies, takes the case its current value selects, a fixed class
or fresh, and an element that reads an input joins a plain group or is new: each
decision so taken is one atom of the run's path. An input row joins a lookup only
where its cells meet the key now. A count, an `EXISTS` or an aggregate over a bag read
through equalities on the inputs is its plain rows' maps read at the inputs' key, with
the inputs' elements. A value the domain does not state as a term is concretized, its
inputs pinned. The context's requirement is solved with the path's atoms as
assumptions and run again; blocked, the core's last decision is negated, or a lookup
that wants a row gets one. Each component is solved once per generation (§7.4)."""

from __future__ import annotations

import itertools
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from typing import TypeVar

from parseval.generate.decisions.context import Target, read_context
from parseval.generate.decisions.outcomes import Status
from parseval.generate.instance.chase import chase
from parseval.generate.instance.instance import Instance, extended
from parseval.generate.instance.integrity import keyed, valid_rows
from parseval.generate.propose.rows import core_inputs, numeral
from parseval.generate.propose.symbols import (
    Count,
    Multiplicity,
    Symbol,
    absent,
    at_least,
    at_most_one,
    balanced,
    bracket,
    conjunction,
    current,
    integer,
    is_null,
    ite,
    known,
    least,
    monus,
    negation,
    not_true,
    number,
    positive,
    product,
    reads,
    result,
    squash,
    term_of,
    total,
)
from parseval.generate.solving.cells import pinned
from parseval.generate.solving.encode import states
from parseval.generate.solving.propagation import environment
from parseval.generate.solving.rows import Atom, OpenRows
from parseval.generate.solving.solution import (
    Blocked,
    Current,
    Encodings,
    Outcome,
    Unfit,
    solve,
    solve_components,
)
from parseval.ir.binding import dangling, mentions
from parseval.ir.eval import (
    OPEN,
    Bag,
    Binder,
    Database,
    Env,
    Evaluator,
    Generated,
    Levels,
    Params,
    Probe,
    Row,
    Stage,
    Value,
    assigned,
    bag_of,
    closed,
    conjuncts,
    evaluate_value,
)
from parseval.ir.sorts import BOOL, INT, FnSort, ScalarSort, Sort, TupleSort
from parseval.ir.specs import Schema
from parseval.ir.structure import binds, nary, sigmas, tables
from parseval.ir.terms import (
    EQ3,
    GT3,
    LT3,
    Add,
    Aggregate,
    And3,
    App,
    At,
    Attr,
    Avg,
    BVar,
    Case,
    Cast,
    Const,
    Div,
    Exists,
    FiniteMap,
    Indicator,
    IsNull,
    Lam,
    Limit,
    Max,
    Min,
    Mod,
    Mul,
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
    TieBreak,
    Tuple,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UninterpretedFunc,
    UNot,
)
from parseval.ir.terms import Count as CountOf
from parseval.ir.values import default, literal
from parseval.solver import Solvers, Undecided
from parseval.solver.encode import variables

# One entry of a binder's rows: the row, how often it counts, and the input row it is,
# if one.
_Bound = tuple[Row, Multiplicity, int | None]
# A lookup: the table atom and its probe, None for a scan of the table.
_Site = tuple[Atom, Probe | None]
# What a lookup finds: a bound row, or a row of a product with its count and keys;
# and a fixed row of a table's index.
_Item = TypeVar("_Item")
_Fixed = TypeVar("_Fixed")


class Concolic(Evaluator):
    """The concolic domain over the fixed rows `database` and the input rows `problem`
    (§4.1, §6.5): the evaluator, with its input rows' cells and multiplicities inputs
    at their current values, deciding by those values. `atoms` are the conditions
    that justify each decision it took by a symbol, the run's path; `pins` are the
    inputs a concretized value read; `counted`, whether it read a `SUM`, or a `COUNT`
    not in the problem's `sized`, of a sub-bag over candidate rows, which more rows
    could change; `limits`, that each scalar subquery read has at most one row. One
    branch's state."""

    def __init__(self, problem: OpenRows, params: Params, database: Database) -> None:
        super().__init__(database, params)
        self.problem = problem
        self.schema = problem.instance.schema
        self.pins: set[Term] = set()
        self._atoms: dict[Term, Symbol] = {}
        # For each input row's looked-up cells and lookup, the keys it was asked at
        # and did not meet: one membership atom each (§6.5).
        self._apart: dict[
            object,
            tuple[
                tuple[Value, ...], _Keys, dict[object, tuple[Value, ...]], set[_Site]
            ],
        ] = {}
        # Above zero beneath a binding whose count is `0` at the current values,
        # where no decision is recorded (§6.5).
        self._quiet = 0
        self.limits: list[Value] = []
        self.counted = False
        self._open_rows: dict[int, Row] = {}
        self._own: dict[Atom, list[_Bound]] = {}
        # The product each keyed product's rest was made from (`_keyed`): its atoms
        # are named by it.
        self._summands: dict[Term, Term] = {}
        # The lookups at which no input row of the table was left out, which only a
        # new row could add to; and the lookups at which each atom was recorded.
        self.wanting: set[_Site] = set()
        self._sites: dict[Term, set[_Site]] = {}
        self._fixed: dict[tuple[str, ...], list[tuple[Row, Multiplicity]]] = {}
        # The database's rows as maps, each built once for the run (§6.5).
        self._maps: dict[object, FiniteMap] = {}
        self._parts: dict[object, tuple[FiniteMap, FiniteMap, FiniteMap]] = {}
        self._keyed_rows: dict[object, _Rows] = {}
        self._writes: dict[Term, bool] = {}
        self._path_found: list[tuple[Symbol, frozenset[_Site]]] | None = None
        self._open_tables = frozenset(t.name for t in problem.rows.values())
        self._concrete: Database | None = None

    # ---- the context --------------------------------------------------

    def asked(self, condition: Term) -> list[Value]:
        """What a target's context `condition`, the closed term its outcome reads
        (`read_context`), asks of the inputs: a Boolean, TRUE where it is positive;
        then that each scalar subquery read has at most one row (§6.5)."""
        return [positive(self.u(condition, ())), *self.limits]

    # ---- scalars ----------------------------------------------------------------------

    def step(self, term: Term, values: tuple[Value, ...]) -> Value:
        """The operator of `term` at `values`: the evaluator's where no value reads an
        input; else a symbol, its term built on theirs and its value the evaluator's
        step on their current values. An operator `generate`'s encoding does not
        state on more than one input, and a tie-break, is concretized (§6.5, §7.5)."""
        match term:
            case Tuple():
                return values
            case Attr(index=index):
                return values[0][index]
        if not any(reads(v) for v in values):
            return super().step(term, values)
        value = super().step(term, tuple(current(v) for v in values))
        terms: list[Term] = []
        for v, child in zip(values, term.children):
            found = term_of(v, child.sort)
            if found is None:
                return self._kept(values, value)
            terms.append(found)
        if isinstance(term, TieBreak):
            return self._kept(values, value)
        if isinstance(term, NullSafeEQ) and terms[0] is terms[1]:
            # `a ≡ a` holds whatever `a` is, NULL included: no condition (§6.5).
            return True
        built = term.rebuild(terms)
        made = result(built, values, value)
        # An operator on one input stays a term: a test of the CSP (§7.3).
        if (
            not isinstance(made, Symbol)
            or states(built, self.schema)
            or len(variables(built)) == 1
        ):
            return made
        return self._kept(values, value)

    def value(self, term: Term, env: Env) -> Value:
        match term:
            case Case(branches=branches, default=otherwise):
                return self._case(branches, otherwise, env, _scalar(term))
            case Scalar(bag=bag) | Exists(bag=bag) | Aggregate(bag=bag):
                keyed = self._keyed_read(bag, env)
                if keyed is not None:
                    return self._over_keyed(term, keyed)
                return self._over(term, self.bag(bag, env))
            case UninterpretedFunc(args=args) if not all(
                isinstance(arg.sort, ScalarSort) for arg in args
            ) and self._reads_input(term, env):
                return self._concretized(term, env)
        return super().value(term, env)

    def _case(
        self,
        branches: tuple[tuple[Term, Term], ...],
        otherwise: Term,
        env: Env,
        sort: ScalarSort,
    ) -> Value:
        """A `CASE`: the evaluator's while its conditions are plain; at a symbolic one,
        the arm it takes now beside the rest (§4.1)."""
        for i, (cond, arm) in enumerate(branches):
            chosen = self.value(cond, env)
            if isinstance(chosen, Symbol):
                rest = self._case(branches[i + 1 :], otherwise, env, sort)
                return ite(chosen, self.value(arm, env), rest, sort)
            if chosen is True:
                return self.value(arm, env)
        return self.value(otherwise, env)

    def _over(self, term: Term, bag: Mapping[Value, Multiplicity]) -> Value:
        """A scalar subquery, an EXISTS or an aggregate over `bag`: the evaluator's on
        a plain bag; else its value the evaluator's on the bag's current values, its
        term the plain elements' part, computed once, with the other elements' counts
        and elements (§6.5)."""
        plain: Bag = {}
        found: list[tuple[Multiplicity, Value]] = []
        for element, count in bag.items():
            if isinstance(count, int) and not reads(element):
                plain[element] = count
            else:
                found.append((count, element))
        return self._merged_over(term, self._part(term, plain), plain, found)

    def _over_keyed(self, term: Term, keyed: _Keyed) -> Value:
        """A scalar subquery, an EXISTS or an aggregate over a bag read through
        equalities on the inputs (`_keyed_read`): its plain part each map of the plain
        rows' parts by their key read at the inputs' key, with the other elements
        (§6.5)."""
        here = current(keyed.key)
        plain = (
            keyed.by_key.get(here, {}) if _meets_any(here, keyed.keys.strict) else {}
        )
        part = self._keyed_part(term, keyed)
        return self._merged_over(term, part, plain, list(keyed.others))

    def _merged_over(
        self,
        term: Term,
        part: _Part,
        plain: Bag,
        found: list[tuple[Multiplicity, Value]],
    ) -> Value:
        """`term` over a bag whose plain part is `part`, which holds `plain` rows at
        the inputs' current values, and whose other elements are `found`, each with
        its count. A scalar subquery adds that it has one row at most."""
        if isinstance(term, Scalar):
            limit = at_most_one(total((part.rows, *(c for c, _ in found))))
            if limit is not True:
                self.limits.append(limit)
        if not found and not isinstance(part.rows, Count):
            return self.from_bag(term, plain)
        unsized = isinstance(term, Sum) or (
            isinstance(term, CountOf) and term not in self.problem.sized
        )
        if unsized and any(isinstance(c, Count) for c, _ in found):
            self.counted = True
        concrete: Bag = dict(plain)
        for c, e in found:
            n = current(c)
            if n > 0:
                key = current(e)
                concrete[key] = concrete.get(key, 0) + n
        value = self.from_bag(term, concrete)
        element = _element_sort(term)
        unwritten = term_of(part.value, _part_sort(term)) is None or any(
            term_of(e, element) is None for _, e in found
        )
        if unwritten:
            read = [part.rows, part.counted, part.value, *(v for p in found for v in p)]
            return self._kept(read, value)
        return _aggregated(term, part, found, value, element)

    def _part(self, term: Term, bag: Bag) -> _Part:
        """The part of the plain rows `bag` in `term` over a bag (§6.5): computed once
        by the evaluator, never a term per element."""
        rows = sum(bag.values())
        counted = sum(c for v, c in bag.items() if v is not None)
        match term:
            case Avg(bag=read):
                value = self.from_bag(Sum(read), bag)
            case Exists() | CountOf():
                value = None
            case _:
                value = self.from_bag(term, bag)
        return _Part(rows, counted, value)

    def _keyed_part(self, term: Term, keyed: _Keyed) -> _Part:
        """The plain part of `term` over a keyed bag: each of `_part` a map of the
        plain rows' keys, read at the inputs' key (§6.5)."""
        index = (keyed.read, term)
        maps = self._parts.get(index)
        if maps is None:
            parts = {k: self._part(term, bag) for k, bag in keyed.by_key.items()}
            maps = self._parts[index] = (
                FiniteMap({k: p.rows for k, p in parts.items()}, 0),
                FiniteMap({k: p.counted for k, p in parts.items()}, 0),
                FiniteMap(
                    {k: p.value for k, p in parts.items() if p.value is not None}, None
                ),
            )
        rows, counted, values = maps
        key, keys = keyed.key, keyed.keys
        value = None
        if not isinstance(term, Exists | CountOf):
            value = self._at(values, key, keys, _part_sort(term))
        return _Part(
            self._count_at(rows, key, keys), self._count_at(counted, key, keys), value
        )

    # ---- multiplicities ---------------------------------------------------------------

    def u(self, term: Term, env: Env) -> Multiplicity:
        match term:
            case Indicator(cond=cond):
                return bracket(self.value(cond, env))
            case Squash(arg=arg):
                return squash(self.u(arg, env))
            case UNot(arg=arg):
                return absent(self.u(arg, env))
            case UMin(left=left, right=right):
                return least(self.u(left, env), self.u(right, env))
            case UMonus(left=left, right=right):
                return monus(self.u(left, env), self.u(right, env))
            case Sigma(bag=Lam() as bag):
                # A total sums every binding: no row is read by its value.
                keyed = self._keyed_read(bag, env)
                if keyed is not None:
                    rows = self._keyed_part(CountOf(bag), keyed).rows
                    return total((rows, *(c for c, _ in keyed.others)))
                return total(self._summed(term, env, ()).values())
            case Rel(table=table, arg=arg):
                return self._occurrences(table, self.value(arg, env), arg.sort)
            case App(fn=Lam()):
                pass
            case App(fn=fn, arg=arg):
                found = self.bag(fn, env)
                return self._member(found, self.value(arg, env), arg.sort)
        return super().u(term, env)

    def _member(
        self, bag: Mapping[Value, Multiplicity], value: Value, sort: Sort
    ) -> Multiplicity:
        """How often `value` is an element of `bag` (`≡`): where `value` reads an
        input, the map of the plain elements' counts read at it, and each other
        element by whether it is `value`; else the bag's own count, and each element
        that reads an input by whether it is `value` (§6.5)."""
        if not reads(value):
            found: list[Multiplicity] = [bag.get(value, 0)]
            for element, count in bag.items():
                if reads(element):
                    same = self._same(element, value, sort)
                    found.append(product(count, bracket(same)))
            return total(found)
        plain = {e: c for e, c in bag.items() if isinstance(c, int) and not reads(e)}
        found = [self._count_at(FiniteMap(plain, 0), value, _whole(sort))]
        for element, count in bag.items():
            if not (isinstance(count, int) and not reads(element)):
                same = self._same(element, value, sort)
                found.append(product(count, bracket(same)))
        return total(found)

    def _occurrences(
        self, table: tuple[str, ...], value: Value, sort: Sort
    ) -> Multiplicity:
        """How often the row `value` is a row of `table`: its fixed rows by the
        database, the map of them read at it where it reads an input (`_row_count`);
        its input rows by their equality to it. A fixed row of a table with a key is
        no input row, whose key is new (§8.2)."""
        here = current(value)
        fixed: Multiplicity = self.db[table].get(here, 0)
        if reads(value):
            fixed = self._row_count(table, value, sort)
        elif fixed and keyed(self.schema.table(table), here):
            return fixed
        found: list[Multiplicity] = [fixed]
        for index, t in self.problem.rows.items():
            if t.name == table:
                same = bracket(self._same(self._open_row(index), value, sort))
                found.append(product(self._copies(index), same))
        return total(found)

    def _row_count(
        self, table: tuple[str, ...], value: Value, sort: Sort
    ) -> Multiplicity:
        """How often the row `value`, which reads an input, is a fixed row of `table`:
        the map of the table's rows read at it, a lookup on every column, merged
        (§6.5)."""
        found = self._maps.get(("rows", table))
        if found is None:
            found = self._maps["rows", table] = FiniteMap(dict(self.db[table]), 0)
        return self._count_at(found, value, _whole(sort))

    def _same(self, a: Value, b: Value, sort: Sort) -> Value:
        """`a ≡ b`, by the evaluator's step."""
        return self.step(NullSafeEQ(BVar(0, sort), BVar(1, sort)), (a, b))

    # ---- rows, bags and joins ---------------------------------------------------------

    def _compute_rows(
        self, term: Term, env: Env, wanted: Levels
    ) -> dict[Row, Multiplicity]:
        match term:
            case Squash(arg=arg):
                grouped = self._grouped(self.rows(arg, env, wanted).items())
                return {row: once for row, n in grouped.items() if (once := squash(n))}
            case UMonus(left=left, right=right):
                rows = self.rows(left, env, wanted)
                return self._pointwise(rows, env, wanted, right, monus)
            case UMin(left=left, right=right):
                first, second = (
                    (left, right)
                    if self._binds_all(left, env, wanted)
                    else (right, left)
                )
                rows = self.rows(first, env, wanted)
                return self._pointwise(rows, env, wanted, second, least)
            case Sigma(bag=Lam()):
                # `Σ_x Σ_y f` read over the pairs `(x, y)`, its rows summed by the
                # outer key once.
                inner = self._summed(term, env, wanted)
                return self._grouped(
                    (row[: len(wanted)], n) for row, n in inner.items()
                )
            case UAdd(args=args):
                return self._grouped(
                    (row, n)
                    for arg in args
                    for row, n in self.rows(arg, env, wanted).items()
                )
            case Rel() if len(wanted) == 1:
                # A scan: no lookup, so only a new row adds to what it finds.
                atom = self._atom(term, term)
                self.wanting.add((atom, None))
                scanned, _ = self._ranged(atom, None, env)
                return {row: n for row, n, _ in scanned}
        return super()._compute_rows(term, env, wanted)

    def _summed(self, term: Term, env: Env, wanted: Levels) -> dict[Row, Multiplicity]:
        """The rows of the body of `term`'s Σs, `Σ_x₁ … Σ_xₙ f`, at the `wanted` levels
        and every binder `xᵢ`: one reading of all its bindings (§6.5)."""
        sorts, body = sigmas(term)
        width = len(env)
        levels = tuple(range(width, width + len(sorts)))
        return self.rows(body, (*env, *(OPEN for _ in sorts)), (*wanted, *levels))

    def _keyed_read(self, bag: Term, env: Env) -> _Keyed | None:
        """A bag `λt. Σ_y… f` whose product `f` reads the inputs only through
        equalities `[e ≡ o]` or `[e = o]` (`_keyed`), read once for every value of
        the inputs (§4.3, §6.5): its plain rows' elements by the values of the `e`s,
        whose maps the inputs' `o`s read, and its other elements, each counted by its
        equalities. None where `bag` is no such bag."""
        if not isinstance(bag, Lam):
            return None
        width = len(env)
        sorts, body = sigmas(bag.body)
        if not isinstance(body, UMul):
            return None
        levels = tuple(range(width, width + 1 + len(sorts)))
        opened = (*env, *(OPEN for _ in levels))
        found = _keyed(body, opened, levels)
        if found is None:
            return None
        rest, pairs = found
        self._summands[rest] = body
        index = (
            self.key(rest, closed(opened, levels)),
            levels,
            tuple(e for e, _, _ in pairs),
        )
        read = self._keyed_rows.get(index)
        if read is None:
            read = self._keyed_rows[index] = self._rows_by_key(
                rest, pairs, opened, levels
            )
        outer = tuple(self.value(o, opened) for _, o, _ in pairs)
        key = _columns(outer, pairs)
        if key is None:
            return None
        others: list[tuple[Multiplicity, Value]] = []
        for element, count, inner in read.others:
            for (_, o, eq), a, b in zip(pairs, inner, outer):
                count = product(count, bracket(self._equal(a, b, o, eq)))
            if count:
                others.append((count, element))
        return _Keyed(index, _map_key(key), _keys_of(pairs), read.by_key, others)

    def _rows_by_key(
        self,
        rest: Term,
        pairs: list[tuple[Term, Term, bool]],
        opened: Env,
        levels: Levels,
    ) -> _Rows:
        """The rows of `rest` at `levels`: the plain ones' elements, the values of
        the first level, by the values of the `e`s of `pairs`; the others, each
        element with its count and its `e`s' values."""
        by_key: dict[Value, Bag] = {}
        others: list[tuple[Value, Multiplicity, tuple[Value, ...]]] = []
        for row, n in self.rows(rest, opened, levels).items():
            here = assigned(opened, dict(zip(levels, row)))
            inner = tuple(self.value(e, here) for e, _, _ in pairs)
            key = _columns(inner, pairs)
            if isinstance(n, int) and key is not None and not reads((row, key)):
                elements = by_key.setdefault(_map_key(key), {})
                elements[row[0]] = elements.get(row[0], 0) + n
            else:
                others.append((row[0], n, inner))
        return _Rows(by_key, others)

    def _product_rows(
        self, term: UMul, env: Env, wanted: Levels
    ) -> dict[Row, Multiplicity]:
        """The rows of a product (§4.1, §6.5); one that reads an input only through
        equalities `[e ≡ o]` or `[e = o]`, `o` reading an input and `e` none, is
        joined once without them (`_keyed`), its rows then looked up at the `o`s
        (`_looked_up`), each counted by its equalities."""
        found = _keyed(term, env, wanted)
        if found is None:
            return super()._product_rows(term, env, wanted)
        rest, pairs = found
        self._summands[rest] = term
        outer = tuple(self.value(o, env) for _, o, _ in pairs)
        key = _columns(outer, pairs)
        items: list[tuple[tuple[Row, Multiplicity, tuple[Value, ...]], Value]] = []
        for row, n in self.rows(rest, env, wanted).items():
            here = assigned(env, dict(zip(wanted, row)))
            inner = tuple(self.value(e, here) for e, _, _ in pairs)
            items.append(((row, n, inner), _columns(inner, pairs)))
        if key is None:
            # A padded side: no key of columns states it, its equalities decide.
            chosen = [item for item, _ in items]
        else:
            keys = _keys_of(pairs)
            chosen, _ = self._looked_up(items, self._decidable(key), keys, None)
        result: dict[Row, Multiplicity] = {}
        for row, n, inner in chosen:
            count: Multiplicity = n
            for (_, o, eq), a, b in zip(pairs, inner, outer):
                count = product(count, bracket(self._equal(a, b, o, eq)))
            if count:
                result[row] = count
        return result

    def _looked_up(
        self,
        items: Iterable[tuple[_Item, Value]],
        key: tuple[Value, ...],
        keys: _Keys,
        site: _Site | None,
    ) -> tuple[list[_Item], bool]:
        """The `items` a lookup at `key` finds among rows found, each given with the
        values it is looked up by (§6.5): the plain ones by their classes, those
        that read an input decided (`_lookup`); and whether it left a row out. An
        item whose values no atom could state, a padded side, None, or values read
        through an operator the encoding does not state (§7.5), stays, counted by
        its equalities."""
        classes: dict[tuple[Value, ...], list[_Item]] = {}
        inputs: list[tuple[_Item, tuple[Value, ...]]] = []
        counted: list[_Item] = []
        for item, values in items:
            if values is None or not self._stated(_flat(values)[1]):
                counted.append(item)
            elif reads(values):
                inputs.append((item, values))
            else:
                classes.setdefault(values, []).append(item)

        def counts() -> FiniteMap:
            return FiniteMap({_map_key(k): len(v) for k, v in classes.items()}, 0)

        chosen, taken, left = self._lookup(classes, counts, inputs, key, keys, site)
        return [*chosen, *taken, *counted], left

    def _lookup(
        self,
        classes: Mapping[tuple[Value, ...], Sequence[_Fixed]],
        counts: Callable[[], FiniteMap],
        inputs: Sequence[tuple[_Item, tuple[Value, ...]]],
        key: tuple[Value, ...],
        keys: _Keys,
        site: _Site | None,
    ) -> tuple[Sequence[_Fixed], list[_Item], bool]:
        """A lookup at `key` (§6.5), among plain rows by `classes`, their values'
        classes, and the rows `inputs`, whose looked-up values read an input. At a
        key that reads an input the plain rows are decided: the class at its current
        value, atom `key ≡ v`, or none, atom `C(key) = 0` over the map `counts`; at a
        plain key, its class. An input row is taken where its values meet the key
        now, else left out with the atom that they are none of the keys the lookup
        was asked at (`_left_out`). The class found, the input rows taken, and
        whether a row was left out."""
        here = tuple(current(k) for k in key)
        chosen = classes.get(here, []) if _meets_any(here, keys.strict) else []
        if classes and reads(key):
            if chosen:
                self._record(self._keyed_at(key, here, keys), site)
            else:
                count = self._at(counts(), _map_key(key), keys)
                self._record(_none(self, count), site)
        taken: list[_Item] = []
        left = False
        for item, values in inputs:
            if all(
                _meets(current(v), k, s) for v, k, s in zip(values, here, keys.strict)
            ):
                taken.append(item)
            elif reads(values) or reads(key):
                left = True
                if not self._quiet:
                    self._left_out(values, keys, key, site)
        return chosen, taken, left

    def _equal(self, a: Value, b: Value, term: Term, strict: bool) -> Value:
        """`a = b`, or `a ≡ b`, of the sort of `term`, by the evaluator's step."""
        sort = term.sort
        kind = EQ3 if strict else NullSafeEQ
        return self.step(kind(BVar(0, sort), BVar(1, sort)), (a, b))

    def _bag(self, term: Term, env: Env) -> dict[Value, Multiplicity]:
        match term:
            case Limit() if self._reads_input(term, env):
                return self._concretized_bag(term, env)
            case OrderBy(bag=inner, visible=visible):
                return self._grouped(
                    (row[:visible], n) for row, n in self.bag(inner, env).items()
                )
        return super()._bag(term, env)

    def _grouped(
        self, rows: Iterable[tuple[Row, Multiplicity]]
    ) -> dict[Row, Multiplicity]:
        """`rows` summed by their values, as the concrete domain sums them, each row
        that reads an input grouped by decision (§6.5): it joins the plain group `v`
        its current value is in, atom `r ≡ v`, and counts there alone; or it is new,
        atom `G(r) = 0` (`_new`), and the new rows count among themselves at their
        first occurrence, `[nᵢ > 0 ∧ ⋀_{j<i} ¬(nⱼ > 0 ∧ rⱼ ≡ rᵢ)]`, its group counting
        each later one by `[rⱼ ≡ rᵢ]`."""
        merged: dict[Row, Multiplicity] = {}
        for row, n in rows:
            row = self._decidable(row)
            merged[row] = total((merged.get(row, 0), n))
        found = {row: n for row, n in merged.items() if not reads(row)}
        plain = _Groups(list(found))
        new: list[tuple[Row, Multiplicity]] = []
        for row, n in merged.items():
            if not reads(row):
                continue
            here = current(row)
            if here in found:
                self._record(_held(self, row, here))
                found[here] = total((found[here], n))
            else:
                self._record(self._new(row, plain))
                new.append((row, n))
        for i, (row, n) in enumerate(new):
            first = conjunction(
                (
                    positive(n),
                    *(
                        not_true(conjunction((positive(m), _held(self, other, row))))
                        for other, m in new[:i]
                    ),
                )
            )
            later = total(
                (
                    n,
                    *(
                        product(m, bracket(_held(self, other, row)))
                        for other, m in new[i + 1 :]
                    ),
                )
            )
            count = product(bracket(first), later)
            if count:
                found[row] = count
        return {row: n for row, n in found.items() if n}

    def _new(self, row: Row, plain: _Groups) -> Value:
        """That `row`, which reads an input, is in no plain group: `G(r) = 0`, the map
        of the plain rows that agree with it where it is plain, by their values where
        it reads inputs, read at those of its values (§6.5)."""
        shape, leaves = _flat(row)
        at = tuple(i for i, v in enumerate(leaves) if reads(v))
        fixed = tuple((i, v) for i, v in enumerate(leaves) if not reads(v))
        groups = plain.agreeing(shape, fixed, at)
        if not groups:
            return True
        key = tuple(leaves[i] for i in at)
        keys = _keys(tuple(_sort_of(v) for v in key), (False,) * len(at))
        held = FiniteMap(dict.fromkeys(groups, 1), 0)
        return _none(self, self._at(held, _map_key(key), keys))

    def _run(
        self,
        plan: tuple[Stage, ...],
        k: int,
        assignment: dict[int, Value],
        count: Multiplicity,
        env: Env,
        candidates: frozenset[int] = frozenset(),
    ) -> Iterator[tuple[dict[int, Value], Multiplicity]]:
        """The evaluator's join, with the input rows bound so far: a group of
        several rows counts its copies once, where the assignment binds every row of
        it (§6.5)."""
        stage = plan[k]
        here = assigned(env, assignment)
        for f in stage.ready:
            count = product(count, self.u(f, here))
            if not count:
                return
        if stage.binder is None:
            for group in self._whole_groups(candidates):
                count = product(count, self._copies(group[0]))
            yield assignment, count
            return
        # A binding whose count is `0` now is still counted, its decisions unrecorded.
        quiet = isinstance(count, Count) and count.value == 0
        self._quiet += quiet
        try:
            rows, left = self._binding_rows(stage.binder, stage.bound, here)
            rows, more = self._filtered(rows, stage, plan[k + 1].ready, assignment, env)
            site = self._site(stage.binder)
            if site is not None and not (left or more):
                # Only a new row could add to what the lookup finds (§6.5).
                self.wanting.add(site)
            for row, n, candidate in rows:
                extended = {**assignment, **dict(zip(stage.bound, row))}
                more_rows = (
                    candidates if candidate is None else candidates | {candidate}
                )
                yield from self._run(
                    plan, k + 1, extended, product(count, n), env, more_rows
                )
        finally:
            self._quiet -= quiet

    def _filtered(
        self,
        rows: list[_Bound],
        stage: Stage,
        ready: Sequence[Term],
        assignment: dict[int, Value],
        env: Env,
    ) -> tuple[list[_Bound], bool]:
        """The rows a stage binds, looked up by the equalities `[e = o]` the join
        applies to them next, `e` reading the rows and `o` a value bound before, but
        those the stage's probe applied (§6.5): a join on an equality is one lookup
        whether or not it probes, on a table's columns, a bag's or a computed value
        (`_looked_up`); and whether it left a row out."""
        applied = _applied(stage.binder)
        found = [
            f for f in _filters(ready, stage.bound, len(env)) if f[0] not in applied
        ]
        if not found:
            return rows, False
        here = assigned(env, assignment)
        key = self._decidable(tuple(self.value(o, here) for _, o, _ in found))
        keys = _keys(
            tuple(_scalar(o) for _, o, _ in found), tuple(s for *_, s in found)
        )

        def looked(row: Row) -> tuple[Value, ...]:
            at = assigned(env, {**assignment, **dict(zip(stage.bound, row))})
            return tuple(self.value(e, at) for e, _, _ in found)

        items = [(item, looked(item[0])) for item in rows]
        return self._looked_up(items, key, keys, self._site(stage.binder))

    def _site(self, binder: Binder | None) -> _Site | None:
        """The lookup a stage's binder is, a table atom with its probe; None for any
        other binder."""
        match binder:
            case Generated(factor=Rel() as atom, probe=probe, product=product):
                return self._atom(product, atom), probe
        return None

    def _decidable(self, values: tuple[Value, ...]) -> tuple[Value, ...]:
        """`values`, which a decision reads: as they are where the encoding states
        them, else concretized, their inputs pinned (§6.5, §7.5)."""
        if self._stated(_flat(values)[1]):
            return values
        self.pins.update(_inputs(values))
        found: tuple[Value, ...] = current(values)
        return found

    def _stated(self, values: tuple[Value, ...]) -> bool:
        """Whether `generate`'s encoding states every operator `values` read, so that
        an atom over them reaches the solver as it is (§7.5)."""
        return all(not isinstance(v, Symbol) or self._written(v.term) for v in values)

    def _written(self, term: Term) -> bool:
        found = self._writes.get(term)
        if found is None:
            found = self._writes[term] = (
                not isinstance(term.sort, ScalarSort) or states(term, self.schema)
            ) and all(self._written(c) for c in term.children)
        return found

    def _left_out(
        self,
        cells: tuple[Value, ...],
        keys: _Keys,
        key: tuple[Value, ...],
        site: _Site | None,
    ) -> None:
        """Note that the looked-up `cells` of a row that reads an input did not meet
        `key`: one membership atom for them and the lookup's keys (`_apart_atom`)."""
        index = (_identity(cells), keys)
        entry = self._apart.setdefault(index, (cells, keys, {}, set()))
        entry[2].setdefault(_identity(key), key)
        if site is not None:
            entry[3].add(site)

    def _binding_rows(
        self, binder: Binder, bound: Levels, here: Env
    ) -> tuple[list[_Bound], bool]:
        """The values a stage's binder gives its variables: a table atom's over its
        fixed and input rows (`_ranged`), any other the evaluator's; and whether a
        lookup left a row out."""
        match binder:
            case Generated(factor=Rel() as atom, probe=probe, product=product):
                return self._ranged(self._atom(product, atom), probe, here)
        rows = super()._bound_rows(binder, bound, here)
        return [(row, n, None) for row, n in rows], False

    def _atom(self, product: Term, atom: Rel) -> Atom:
        """The name of `atom`, a factor of `product` the run joins, as the core names
        it: by the summand it is a factor of in the context, the product a keyed
        product's rest was made from (§6.5)."""
        return self._summands.get(product, product), atom

    def _ranged(
        self, named: Atom, probe: Probe | None, here: Env
    ) -> tuple[list[_Bound], bool]:
        """The rows a table atom ranges over (§6.5), and whether its lookup left an
        input row out: its fixed rows, and the input rows it binds (`_inputs_at`).
        Probed, the probe's lookup (`_lookup`) among the classes of the table's index:
        at a key holding a symbol, on columns a key of the table makes one row at
        most, that row merged (`_merged_row`), no decision."""
        atom = named[1]
        table = atom.table
        opened = self._inputs_at(named)
        if probe is None:
            fixed = [(row, n, None) for row, n in self._fixed_rows(table)]
            return [*fixed, *opened], False
        value = self._decidable(tuple(self.value(o, here) for o in probe.others))
        keys = _keys(_looked(atom, probe), probe.strict)
        inputs = [
            (found, tuple(found[0][0][c] for c in probe.columns)) for found in opened
        ]
        merged = reads(value) and self._unique(table, probe.columns, probe.strict)
        classes = {} if merged else self._indexed(table, probe.columns)
        chosen, taken, left = self._lookup(
            classes,
            lambda: self._counts(table, probe.columns),
            inputs,
            value,
            keys,
            (named, probe),
        )
        if merged:
            chosen = self._merged_row(table, probe, value, keys)
        return [*((row, n, None) for row, n in chosen), *taken], left

    def _keyed_at(
        self, cells: tuple[Value, ...], key: tuple[Value, ...], keys: _Keys
    ) -> Value:
        """That `cells`, a row's looked-up columns, hold `key`, column by column by the
        lookup's equality: `=` where the column's class holds one, else `≡`."""
        return conjunction(
            self._equal(c, k, BVar(0, sort), strict)
            for c, k, sort, strict in zip(cells, key, keys.sorts, keys.strict)
        )

    # ---- the database's rows as maps -----------------------------------------------

    def _at(
        self,
        found: FiniteMap,
        key: Value,
        keys: _Keys,
        result: ScalarSort = INT,
    ) -> Value:
        """`At(m, k)`, the map `found` read at the key `key` of `keys`, its values of
        `result`: a symbol where the key reads an input, else the map's value; its
        default where it holds nothing (§6.5)."""
        if not found.entries:
            return found.default
        return self.step(At(found, BVar(0, keys.sort), keys.strict, result), (key,))

    def _count_at(self, found: FiniteMap, key: Value, keys: _Keys) -> Multiplicity:
        """The count map `found` read at `key` as a multiplicity, an integer term
        (§6.5)."""
        return integer(self._at(found, key, keys))

    def _counts(self, table: tuple[str, ...], columns: tuple[int, ...]) -> FiniteMap:
        """`C`: the number of the fixed rows of `table` at each key of `columns`."""
        index = ("counts", table, columns)
        found = self._maps.get(index)
        if found is None:
            held = self._indexed(table, columns)
            counts = {_map_key(k): sum(n for _, n in rows) for k, rows in held.items()}
            found = self._maps[index] = FiniteMap(counts, 0)
        return found

    def _cells(
        self, table: tuple[str, ...], columns: tuple[int, ...], j: int
    ) -> FiniteMap:
        """`V_j`: the column `j` of the one fixed row of `table` at each key of
        `columns`, which a key of the table makes unique; NULL where there is none."""
        index = ("cells", table, columns, j)
        found = self._maps.get(index)
        if found is None:
            held = self._indexed(table, columns)
            cells = {
                _map_key(k): rows[0][0][0][j]
                for k, rows in held.items()
                if rows[0][0][0][j] is not None
            }
            found = self._maps[index] = FiniteMap(cells, None)
        return found

    def _merged_row(
        self, name: tuple[str, ...], probe: Probe, key: tuple[Value, ...], keys: _Keys
    ) -> list[tuple[Row, Multiplicity]]:
        """The one binding of a lookup at a `key` holding a symbol, on columns a key of
        the table makes unique (§6.5): present where `C(key) > 0`, its cells
        `V_j(key)`, a looked-up cell the key itself where it is of the column's sort.
        No decision: the solver may move the key to any row or none."""
        table = self.schema.table(name)
        if not self.db[name]:
            return []
        at = _map_key(key)
        count = self._at(self._counts(name, probe.columns), at, keys)
        looked = {c: (v, o) for c, v, o in zip(probe.columns, key, probe.others)}
        cells: list[Value] = []
        for j, column in enumerate(table.columns):
            found = looked.get(j)
            if found is not None and found[1].sort == column.sort:
                cells.append(found[0])
            else:
                held = self._cells(name, probe.columns, j)
                cells.append(self._at(held, at, keys, column.sort))
        return [((tuple(cells),), bracket(at_least(count, 1)))]

    def _unique(
        self, name: tuple[str, ...], columns: tuple[int, ...], strict: tuple[bool, ...]
    ) -> bool:
        """Whether a lookup of the table `name` on `columns` finds one row at most: a
        key of the table lies within them, each of its columns met by `=` or never
        NULL."""
        table = self.schema.table(name)
        met = dict(zip(columns, strict))
        return any(
            all(c in met and (met[c] or not table.columns[c].nullable) for c in key)
            for key in table.key_columns
        )

    def _record(self, atom: Value, site: _Site | None = None) -> None:
        """Add `atom`, a condition that justifies a decision, to the run's path, with
        the lookup that took it, unless beneath a binding whose count is `0` now."""
        if isinstance(atom, Symbol) and not self._quiet:
            self._atoms.setdefault(atom.term, atom)
            if site is not None:
                self._sites.setdefault(atom.term, set()).add(site)

    @property
    def atoms(self) -> dict[Term, Symbol]:
        """The run's atoms: its decisions' and, for each input row's looked-up cells
        and lookup, one that they are none of the keys it was asked at (§6.5)."""
        return {a.term: a for a, _ in self._path()}

    def sites(self, atom: Term) -> frozenset[_Site]:
        """The lookups at which the atom `atom` was recorded."""
        return frozenset(
            s for a, sites in self._path() if a.term is atom for s in sites
        )

    def _path(self) -> Iterator[tuple[Symbol, frozenset[_Site]]]:
        """Each atom of the path, in order, with the lookups that recorded it: read
        once the run has ended."""
        if self._path_found is None:
            self._path_found = list(self._decided())
        return iter(self._path_found)

    def _decided(self) -> Iterator[tuple[Symbol, frozenset[_Site]]]:
        for term, atom in self._atoms.items():
            yield atom, frozenset(self._sites.get(term, ()))
        seen = set(self._atoms)
        for cells, keys, asked, sites in self._apart.values():
            found = self._apart_atom(cells, keys, list(asked.values()))
            if isinstance(found, Symbol) and found.term not in seen:
                seen.add(found.term)
                yield found, frozenset(sites)

    def _apart_atom(
        self, cells: tuple[Value, ...], keys: _Keys, asked: list[tuple[Value, ...]]
    ) -> Value:
        """That an input row's looked-up `cells` are none of the keys `asked` of the
        lookup (§6.5): the map of the plain keys read at the cells is `0`, and the
        cells are apart from each key that reads an input."""
        found = [not_true(self._keyed_at(cells, k, keys)) for k in asked if reads(k)]
        plain = [_map_key(k) for k in asked if not reads(k)]
        if plain:
            held = FiniteMap(dict.fromkeys(plain, 1), 0)
            read = self._at(held, _map_key(cells), keys)
            found.append(_none(self, read))
        return conjunction(found)

    def _inputs_at(self, atom: Atom) -> list[_Bound]:
        """The input rows the table atom `atom` binds (§6.5): where the context asks
        that some binding of its summand exist, the rows made for it, the core's
        witness, which another binding could only add to; elsewhere every input row
        of its table, one condition each. A row alone in its group with its copies,
        or its presence; a row of a group of several with its presence, the group's
        copies counted where an assignment binds every row of it."""
        found = self._own.get(atom)
        if found is None:
            summand, rel = atom
            if summand in self.problem.asking:
                indices: Iterable[int] = self.problem.atoms.get(atom, ())
            else:
                rows = self.problem.rows.items()
                indices = [i for i, t in rows if t.name == rel.table]
            found = self._own[atom] = []
            for index in indices:
                row = (self._open_row(index),)
                if len(self.problem.group_of(index)) > 1:
                    present = bracket(at_least(self._multiplicity(index), 1))
                    found.append((row, present, index))
                else:
                    found.append((row, self._copies(index), index))
        return found

    def _fixed_rows(self, table: tuple[str, ...]) -> list[tuple[Row, Multiplicity]]:
        """The fixed rows of `table`, each as the one-variable row a generator gives."""
        found = self._fixed.get(table)
        if found is None:
            found = self._fixed[table] = [
                ((row,), n) for row, n in self.db[table].items()
            ]
        return found

    def _range(self, low: Term, high: Term, here: Env) -> list[Value]:
        lo, hi = current(self.value(low, here)), current(self.value(high, here))
        return [] if lo is None or hi is None else list(range(lo, hi + 1))

    def _whole_groups(self, candidates: frozenset[int]) -> list[tuple[int, ...]]:
        """The groups of several rows every row of which is among `candidates`."""
        found: dict[int, tuple[int, ...]] = {}
        for index in candidates:
            group = self.problem.group_of(index)
            if len(group) > 1 and all(r in candidates for r in group):
                found[self.problem.multiplicities[index]] = group
        return list(found.values())

    # ---- input rows ----------------------------------------------------------------------

    def _open_row(self, index: int) -> Row:
        """The input row `index`, as the row of its cells: inputs, but for the cells
        of a varying class, which hold their value (§6.5)."""
        found = self._open_rows.get(index)
        if found is None:
            table = self.problem.rows[index]
            x = BVar(index, table.row_sort)
            held = self.problem.varying.get(index, {})
            values = self.problem.current
            found = self._open_rows[index] = tuple(
                values[Attr(x, j)]
                if j in held
                else Symbol(Attr(x, j), values[Attr(x, j)])
                for j in range(len(table.columns))
            )
        return found

    def _multiplicity(self, index: int) -> Symbol:
        """The multiplicity input of the input row `index`, its group's."""
        variable = self.problem.multiplicity(index)
        return Symbol(variable, self.problem.current[variable])

    def _copies(self, index: int) -> Multiplicity:
        """The copies of the group of the row `index`: its input `m`, an integer at
        most `n`; a presence, `m` at most one, the bracket `[m ≥ 1]` (§6.5)."""
        m = self._multiplicity(index)
        if self.problem.most[index] == 1:
            return bracket(at_least(m, 1))
        return integer(m)

    # ---- concretization ---------------------------------------------------------------

    def _reads_input(self, term: Term, env: Env) -> bool:
        """Whether `term` reads an input: through a variable, or a table with open
        rows."""
        if any(reads(env[-1 - i]) for i in dangling(term)):
            return True
        return bool(self._open_tables & tables(term))

    def _kept(self, values: Iterable[Value], value: Value) -> Value:
        """`value`, computed from `values`, kept at its current value; the inputs they
        read pinned (§6.5, §7.5)."""
        for v in values:
            self.pins.update(_inputs(v))
        return value

    def _concretized(self, term: Term, env: Env) -> Value:
        """`term`, a value the domain does not state as a term, at its value on the
        database the current inputs make; the inputs it read pinned (§6.5)."""
        self._pin(term, env)
        return evaluate_value(term, self._database(), self.params, _current_env(env))

    def _concretized_bag(self, term: Term, env: Env) -> dict[Value, Multiplicity]:
        """The bag `term`, under a `LIMIT`, which needs the order of rows: its rows on
        the database the current inputs make; the inputs it read pinned (§6.5)."""
        self._pin(term, env)
        found: dict[Value, Multiplicity] = dict(
            bag_of(term, self._database(), self.params, _current_env(env))
        )
        return found

    def _pin(self, term: Term, env: Env) -> None:
        """Pin the inputs `term` reads: those of the variables it reads, and every
        cell and multiplicity of the input rows of the tables it reads (§6.5)."""
        for i in dangling(term):
            self.pins.update(_inputs(env[-1 - i]))
        read = tables(term)
        for index, table in self.problem.rows.items():
            if table.name not in read:
                continue
            x = BVar(index, table.row_sort)
            self.pins.update(Attr(x, j) for j in range(len(table.columns)))
            self.pins.add(self.problem.multiplicity(index))

    def _database(self) -> Database:
        """The database the current inputs make: the fixed rows and the rows the
        input rows give at their current values (§6.5)."""
        if self._concrete is None:
            self._concrete = extended(self.db, self.problem.made())
        return self._concrete


# ---- the domain's helpers -------------------------------------------------------------


def _keyed(
    product: UMul, env: Env, wanted: Levels
) -> tuple[Term, list[tuple[Term, Term, bool]]] | None:
    """A product that reads the inputs of `env` only through equalities `[e ≡ o]` or
    `[e = o]`, `o` reading only bound variables, one that holds an input, and `e`
    none: the product without them, each pair of them on one `o` adding `[e₁ ≡ e₂]`,
    which they imply, so its rows read no input and are read once for every value
    of the inputs; and the equalities, each with whether it is `=` (§4.3, §6.5).
    None where the product reads no input, or reads one otherwise."""
    width = len(env)
    symbolic = frozenset(
        level
        for level in range(width)
        if level not in wanted and env[level] is not OPEN and reads(env[level])
    )
    if not symbolic:
        return None
    rest: list[Term] = []
    pairs: list[tuple[Term, Term, bool]] = []
    for g in (c for f in product.args for c in conjuncts(f)):
        levels = {width - 1 - i for i in dangling(g)}
        if not levels & symbolic:
            rest.append(g)
            continue
        found = _split(g, width, wanted, symbolic)
        if found is None:
            return None
        pairs.append(found)
    if not pairs:
        return None
    by_outer: dict[Term, Term] = {}
    for e, o, _ in pairs:
        first = by_outer.setdefault(o, e)
        if first is not e:
            rest.append(Indicator(NullSafeEQ(first, e)))
    return nary(UMul, rest), pairs


def _split(
    g: Term, width: int, wanted: Levels, symbolic: frozenset[int]
) -> tuple[Term, Term, bool] | None:
    """`g` as `[e ≡ o]` or `[e = o]` with `e` reading no input and `o` only bound
    variables, among them an input, with whether it is `=`; None otherwise, and where
    it binds a variable of the product, as a definition does."""
    if any(binds(g, width - 1 - level) for level in wanted):
        return None
    match g:
        case Indicator(
            cond=EQ3(left=left, right=right)
            | NullSafeEQ(left=left, right=right) as cond
        ):
            for e, o in ((left, right), (right, left)):
                inside = {width - 1 - i for i in dangling(e)}
                outside = {width - 1 - i for i in dangling(o)}
                if (
                    not inside & symbolic
                    and outside & symbolic
                    and not outside & set(wanted)
                ):
                    return e, o, isinstance(cond, EQ3)
    return None


def _applied(binder: Binder | None) -> frozenset[Term]:
    """The looked-up values a stage's probe applies: the cells of its columns, which
    its lookup decided (§6.5)."""
    match binder:
        case Generated(factor=Rel(arg=x), probe=Probe(columns=columns)):
            return frozenset(Attr(x, c) for c in columns)
    return frozenset()


def _filters(
    ready: Sequence[Term], bound: Levels, width: int
) -> Iterator[tuple[Term, Term, bool]]:
    """The equalities among `ready`, scalar `[e = o]` or `[e ≡ o]`, whose `e` reads the
    variables at `bound` and whose `o` reads none of them, each with whether it is
    `=`."""
    indices = [width - 1 - level for level in bound]
    for g in ready:
        match g:
            case Indicator(
                cond=EQ3(left=left, right=right)
                | NullSafeEQ(left=left, right=right) as cond
            ) if isinstance(left.sort, ScalarSort):
                for e, o in ((left, right), (right, left)):
                    if any(mentions(e, i) for i in indices) and not any(
                        mentions(o, i) for i in indices
                    ):
                        yield e, o, isinstance(cond, EQ3)
                        break


@dataclass(frozen=True, slots=True)
class _Keys:
    """The keys of a lookup or a map: their `sort`, a column's or a row's, and for each
    of its columns whether it is met by `=`."""

    sort: Sort
    strict: tuple[bool, ...]

    @property
    def sorts(self) -> tuple[ScalarSort, ...]:
        """The sorts of the key's columns."""
        return _key_columns(self.sort)


def _keys(sorts: tuple[ScalarSort, ...], strict: tuple[bool, ...]) -> _Keys:
    """The keys of looked-up columns of `sorts`: one column's value, or several as a
    row, as `_map_key` writes a key."""
    return _Keys(sorts[0] if len(sorts) == 1 else TupleSort(sorts), strict)


def _keys_of(pairs: list[tuple[Term, Term, bool]]) -> _Keys:
    """The keys of a keyed read's equalities `(e, o, strict)`: each column of each
    `o`, a row's columns in its place, met by `=` where its equality is."""
    return _keys(
        tuple(c for _, o, _ in pairs for c in _key_columns(o.sort)),
        tuple(eq for _, o, eq in pairs for _ in _key_columns(o.sort)),
    )


def _whole(sort: Sort) -> _Keys:
    """A key of `sort` itself, a row's or a scalar's, each column met by `≡`: a row of
    one column stays a row."""
    return _Keys(sort, (False,) * len(_key_columns(sort)))


def _looked(atom: Rel, probe: Probe) -> tuple[ScalarSort, ...]:
    """The sorts of the columns a probe looks a table atom's rows up by."""
    sort = atom.arg.sort
    assert isinstance(sort, TupleSort)
    return tuple(sort.columns[c] for c in probe.columns)


@dataclass(frozen=True, slots=True)
class _Rows:
    """A keyed product's rows (`Concolic._rows_by_key`): the plain rows' elements by
    their key, and each other row's element, count and key."""

    by_key: dict[Value, Bag]
    others: list[tuple[Value, Multiplicity, tuple[Value, ...]]]


@dataclass(frozen=True, slots=True)
class _Keyed:
    """A bag read through equalities on the inputs (`Concolic._keyed_read`): `read`,
    what names its rows for the run; the inputs' `key` and its `keys`; the plain
    rows' elements `by_key`; and the other elements with their counts."""

    read: object
    key: Value
    keys: _Keys
    by_key: dict[Value, Bag]
    others: list[tuple[Multiplicity, Value]]


@dataclass(frozen=True, slots=True)
class _Part:
    """The plain rows' part of a bag an aggregate reads (§6.5): their number, the
    number of their elements that are not NULL, and their aggregate (`SUM` for
    `AVG`), each plain, or a map read at the inputs' key."""

    rows: Multiplicity
    counted: Multiplicity
    value: Value


class _Groups:
    """The plain rows of a grouping, each flattened once: for a row that reads
    inputs, the plain rows that agree with it where it is plain (§6.5)."""

    def __init__(self, rows: list[Row]) -> None:
        self._flat = [_flat(row) for row in rows]
        self._found: dict[object, list[Value]] = {}

    def agreeing(
        self,
        shape: object,
        fixed: tuple[tuple[int, Value], ...],
        at: tuple[int, ...],
    ) -> list[Value]:
        """The keys, the values at `at`, of the plain rows of `shape` that hold the
        values `fixed` at their positions."""
        index = (shape, fixed, at)
        found = self._found.get(index)
        if found is None:
            found = self._found[index] = [
                _map_key(tuple(leaves[i] for i in at))
                for kind, leaves in self._flat
                if kind == shape and all(leaves[i] == v for i, v in fixed)
            ]
        return found


def _flat(row: Value) -> tuple[object, tuple[Value, ...]]:
    """A row's nesting and its values, rows within it flattened."""
    if type(row) is not tuple:
        return None, (row,)
    shapes: list[object] = []
    leaves: list[Value] = []
    for item in row:
        shape, found = _flat(item)
        shapes.append(shape)
        leaves.extend(found)
    return tuple(shapes), tuple(leaves)


def _sort_of(value: Value) -> ScalarSort:
    """The sort of a scalar that reads an input."""
    assert isinstance(value, Symbol)
    sort = value.term.sort
    assert isinstance(sort, ScalarSort)
    return sort


def _key_columns(sort: Sort) -> tuple[ScalarSort, ...]:
    """The columns of a key of `sort`: a row's, or a scalar alone."""
    if isinstance(sort, TupleSort):
        return sort.columns
    assert isinstance(sort, ScalarSort)
    return (sort,)


def _columns(
    values: tuple[Value, ...], pairs: list[tuple[Term, Term, bool]]
) -> tuple[Value, ...] | None:
    """The values of a keyed read's equalities column by column, a row's columns in
    its place; None where a row is NULL, a padded side, which no key of columns
    states."""
    found: list[Value] = []
    for v, (_, o, _) in zip(values, pairs, strict=True):
        if not isinstance(o.sort, TupleSort):
            found.append(v)
        elif type(v) is tuple:
            found.extend(v)
        else:
            return None
    return tuple(found)


def _map_key(values: tuple[Value, ...]) -> Value:
    """A key of several columns as their row, of one as its value."""
    return values[0] if len(values) == 1 else values


def _meets_any(key: Value, strict: tuple[bool, ...]) -> bool:
    """Whether a key can meet one: no NULL where it is met by `=`."""
    parts = key if type(key) is tuple else (key,)
    return not any(s and k is None for k, s in zip(parts, strict))


def _none(domain: Concolic, count: Value) -> Value:
    """`count = 0`, by the evaluator's step."""
    return domain.step(EQ3(BVar(0, INT), BVar(1, INT)), (count, 0))


def _part_sort(term: Term) -> ScalarSort:
    """The sort of the plain part's aggregate of `term` (`_Part.value`)."""
    match term:
        case Avg(bag=bag):
            return _scalar(Sum(bag))
        case Exists():
            return BOOL
        case CountOf():
            return INT
    return _scalar(term)


def _identity(value: Value) -> object:
    """A key for a value: a symbol's term, a plain value itself, rows item by item."""
    match value:
        case Symbol(term=term):
            return term
        case tuple():
            return tuple(_identity(v) for v in value)
    return (type(value), value)


def _held(domain: Concolic, a: Value, b: Value) -> Value:
    """`a ≡ b` for two values, rows column by column, a symbol's sort its term's; a
    row and a NULL row, a padded side, are apart, as the evaluator's `≡` has it."""
    if isinstance(a, tuple) and isinstance(b, tuple):
        return conjunction(_held(domain, x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, tuple) or isinstance(b, tuple):
        return False
    if not (reads(a) or reads(b)):
        return a == b if a is not None and b is not None else a is b
    sort = a.term.sort if isinstance(a, Symbol) else b.term.sort
    return domain._same(a, b, sort)


def _inputs(value: Value) -> frozenset[Term]:
    """The inputs a value reads."""
    match value:
        case Symbol(term=term):
            return variables(term)
        case Count(parts=parts, terms=terms):
            found = [variables(c.term) for _, c in parts]
            found.extend(variables(t.term) | _inputs(g) for _, t, g in terms)
            return frozenset().union(*found)
        case tuple():
            return frozenset().union(*map(_inputs, value))
    return frozenset()


def _current_env(env: Env) -> Env:
    return tuple(current(v) for v in env)


def _meets(a: Value, b: Value, strict: bool) -> bool:
    """Whether two values meet in a probe: equal, or both NULL under `≡`."""
    if a is None or b is None:
        return not strict and a is None and b is None
    return bool(a == b)


def _scalar(term: Term) -> ScalarSort:
    sort = term.sort
    assert isinstance(sort, ScalarSort)
    return sort


def _element_sort(term: Term) -> Sort:
    """The sort of the elements of the bag a scalar subquery, an EXISTS or an
    aggregate reads."""
    match term:
        case Scalar(bag=bag) | Exists(bag=bag) | Aggregate(bag=bag):
            sort = bag.sort
            assert isinstance(sort, FnSort)
            return sort.param
    raise TypeError(f"not a term over a bag: {term}")


# ---- aggregates as terms ----------------------------------------------------------------


def _aggregated(
    term: Term,
    part: _Part,
    found: list[tuple[Multiplicity, Value]],
    value: Value,
    element: Sort,
) -> Value:
    """A scalar subquery, an EXISTS or an aggregate over the plain rows' `part` and
    the other elements `found`, with their counts, by its definition (§6.5): a
    condition where the definition asks whether a row counts, a number where it
    counts rows; `COUNT` the plain count plus each element's count where it is not
    NULL, `SUM` the plain sum plus each element times its count, `MIN` and `MAX` the
    plain one beside the elements. `value` is its current value."""
    match term:
        case Exists():
            return positive(total((part.rows, *(c for c, _ in found))))
        case CountOf():
            counted = (_counted(c, e, element) for c, e in found)
            return number(total((part.counted, *counted)))
        case Sum() | Avg():
            return Symbol(_summed(term, part, found, element), value)
        case Min():
            return Symbol(_extreme(LT3, part, found, _scalar(term)), value)
        case Max():
            return Symbol(_extreme(GT3, part, found, _scalar(term)), value)
        case Scalar():
            sort = _scalar(term)
            arms = tuple(
                (known(positive(c), BOOL), known(_first(e), sort))
                for c, e in found
                if c
            )
            plain = known(part.value, sort)
            return Symbol(Case(arms, plain) if arms else plain, value)
    raise TypeError(f"not a term over a bag: {term}")


def _first(element: Value) -> Value:
    return element[0] if isinstance(element, tuple) else element


def _counted(c: Multiplicity, e: Value, element: Sort) -> Multiplicity:
    """A count of an element where it is not NULL; a row always counts."""
    if isinstance(element, TupleSort):
        return c
    assert isinstance(element, ScalarSort)
    return product(c, bracket(negation(is_null(e, element))))


def _summed(
    term: Sum | Avg, part: _Part, found: list[tuple[Multiplicity, Value]], element: Sort
) -> Term:
    """`SUM` or `AVG`: the plain rows' sum and the non-NULL elements times their
    numbers; NULL when no element counts."""
    sort = _scalar(term)
    zero = Const(0, INT)
    nothing = literal(default(sort), sort)
    parts: list[Term] = []
    weights: list[Term] = []
    present: list[Term] = []
    if part.value is not None:
        item = known(part.value, _part_sort(term))
        value = item if item.sort == sort else Cast(item, sort)
        counted = known(number(part.counted), INT)
        if isinstance(part.value, Symbol):
            counts = Not3(IsNull(item))
            parts.append(Case(((counts, value),), nothing))
            weights.append(Case(((counts, counted),), zero))
            present.append(counts)
        else:
            # Plain rows that count: the sum is never NULL.
            parts.append(value)
            weights.append(counted)
    for c, e in found:
        item = known(e, element)
        counts = Not3(IsNull(item))
        times = known(number(c), INT)
        value = item if item.sort == sort else Cast(item, sort)
        parts.append(Case(((counts, _times_count(value, c, sort)),), nothing))
        weights.append(Case(((counts, times),), zero))
        present.append(And3((counts, known(positive(c), BOOL))))
    if not parts:
        return Null(sort)
    found_total = balanced(Add, parts)
    if isinstance(term, Avg):
        found_total = Div(found_total, Cast(balanced(Add, weights), sort))
    if part.value is not None and not isinstance(part.value, Symbol):
        return found_total
    some = Or3(tuple(present)) if len(present) > 1 else present[0]
    return Case(((some, found_total),), Null(sort))


def _times_count(value: Term, c: Multiplicity, sort: ScalarSort) -> Term:
    """`value · c` distributed over the count: `n·value` under each bracket `[φ]`, and
    `value · w·t` under each guard `g`, so a bracket stays a condition and only a
    multiplicity input multiplies an input (§6.5)."""
    if isinstance(c, int):
        return Mul(value, numeral(c, sort)) if c != 1 else value
    zero = numeral(0, sort)
    found: list[Term] = [Mul(value, numeral(c.constant, sort))] if c.constant else []
    for n, cond in c.parts:
        scaled = value if n == 1 else Mul(value, numeral(n, sort))
        found.append(Case(((cond.term, scaled),), zero))
    for w, t, g in c.terms:
        weighted = Cast(t.term if w == 1 else Mul(t.term, Const(w, INT)), sort)
        scaled = Mul(value, weighted)
        found.append(scaled if g is True else Case(((known(g, BOOL), scaled),), zero))
    return balanced(Add, found)


def _extreme(
    kind: type[LT3 | GT3],
    part: _Part,
    found: list[tuple[Multiplicity, Value]],
    sort: ScalarSort,
) -> Term:
    """`MIN` (`kind` `<`) or `MAX` (`>`): the least or greatest of the plain rows'
    one and the non-NULL elements whose rows count; NULL when there is none."""
    offered: list[Term] = [] if part.value is None else [known(part.value, sort)]
    offered.extend(
        Case(((known(positive(c), BOOL), known(e, sort)),), Null(sort))
        for c, e in found
    )
    if not offered:
        return Null(sort)

    def pick(a: Term, b: Term) -> Term:
        # `b` when `a` is NULL or `b` is better; a NULL `b` compares UNKNOWN.
        return Case(((Or3((IsNull(a), kind(b, a))), b),), a)

    return balanced(pick, offered)


# ---- a target's rows ----------------------------------------------------------------


class Answers:
    """The answers `solve` gave in one generation, each keyed by all it reads: the
    component, the fixed rows, the inputs' current values, the hints and cells kept
    not NULL of the component's cells, and the values the fresh values avoid
    (design/generate.md §7.4). A component is solved in a solver of its own, so its
    answer is a function of these. One run's state."""

    def __init__(self) -> None:
        self._found: dict[object, Outcome] = {}

    def solve(
        self,
        component: Sequence[Term],
        assumed: Sequence[Term],
        database: Database,
        schema: Schema,
        params: Params,
        encodings: Encodings,
        hints: Mapping[Term, Sequence[Value]],
        problem: OpenRows,
    ) -> Outcome:
        """`solve`'s answer for the component of `problem`'s inputs, with `assumed`
        beside it, solved the first time it is asked."""
        cells = frozenset().union(*map(variables, [*component, *assumed]))
        key = (
            tuple(component),
            tuple(assumed),
            frozenset((t, frozenset(rows.items())) for t, rows in database.items()),
            frozenset(problem.current.items()),
            frozenset((c, tuple(v)) for c, v in hints.items() if c in cells),
            problem.never_null & cells,
            frozenset(
                (family, frozenset(held))
                for family, held in problem.fresh_values.families.items()
            ),
        )
        found = self._found.get(key)
        if found is None:
            found = solve(
                component,
                database,
                schema,
                params,
                encodings,
                hints,
                problem.current,
                problem.fresh,
                problem.never_null,
                assumed,
            )
            self._found[key] = found
        # Values handed out as a copy: the caller assigns them to its own rows.
        return dict(found) if isinstance(found, dict) else found


def concolic_search(
    target: Target,
    instance: Instance,
    params: Params,
    solvers: Solvers,
    answers: Answers,
) -> Generator[None, None, Database | Status]:
    """The search for the database of `instance` with the rows the concolic run of
    `target`'s context asks for (§6.5), a resumable process: each round, a run and a
    solve, is one step, and every round but the first is taken when the caller asks
    for the next step (§5.4). Its inputs are the rows the core of the context its
    outcome reads makes (§6.3); while the context is not positive at them, its requirement solved
    with the path's atoms as assumptions and run again; blocked, a new row at each
    lookup that wants one and recorded an atom of the core, else the core's last
    decision not forced negated, the prefix before it kept, every path asked
    excluded, and where the run read a count more rows could change, a new row at
    each lookup that wants one; then chased. Else why not: undecided; or missed, when
    the search is blocked with no decision left to negate and no lookup that wants a
    row, every path the requirement leads to was run, the solver's model fits no
    column, or the rows do not meet the schema. A search that ends without rows
    proves nothing about the target (§6.5)."""
    problem = core_inputs(target, instance, params, solvers)
    encodings = Encodings(solvers, instance.schema)
    condition = read_context(target.condition)
    asked: list[tuple[Term, ...]] = []
    forced: set[Term] = set()
    demanded: set[_Site] = set()
    for step in itertools.count():
        if step:
            yield
        domain = Concolic(problem, params, instance.database)
        run = _requirements(problem, domain, condition)
        if run.holds:
            break
        if run.path in asked:
            return Status.MISSED
        asked.append(run.path)
        if run.false:
            # The context FALSE whatever the inputs at the cases the path took: any
            # of them may be what blocks it.
            answer: _Answer = _Stuck(run.path)
        else:
            answer = _solved(
                problem,
                run.requirements,
                run.path,
                instance.database,
                params,
                encodings,
                answers,
            )
        match answer:
            case Status():
                return answer
            case _Stuck(atoms=core):
                live = [a for a in run.path if a in core and a not in forced]
                wanted = _wanted(domain, live) - demanded
                if (
                    live
                    and not wanted
                    and _negated(
                        problem,
                        run.path,
                        live,
                        asked,
                        forced,
                        instance.database,
                        params,
                        encodings,
                        answers,
                    )
                ):
                    continue
                if not wanted and domain.counted:
                    # A count more rows could change: each lookup that wants a row
                    # takes one.
                    wanted = domain.wanting - demanded
                if wanted:
                    _demand(problem, wanted)
                    demanded |= wanted
                    asked.clear()
                    forced.clear()
                    continue
                return Status.MISSED
    extension = _extension(instance, problem, params)
    return Status.MISSED if extension is None else extension


def _wanted(domain: Concolic, live: Sequence[Term]) -> set[_Site]:
    """The lookups that recorded an atom of `live` and want a new row (§6.5)."""
    found: set[_Site] = set()
    for atom in live:
        assert isinstance(atom, Indicator)
        found.update(domain.sites(atom.cond) & domain.wanting)
    return found


def _demand(problem: OpenRows, sites: Iterable[_Site]) -> None:
    """Rows on demand for each lookup of `sites` (§6.5): an atom that binds the rows
    made for it binds first every other input row of its table, a binding the core
    did not plan; an atom that binds every one gets a new input row with a presence,
    its cells fresh, made for it, as CUTE's logical input map allocates a cell."""
    schema = problem.instance.schema
    widened: set[Atom] = set()
    for atom, _ in sorted(sites, key=repr):
        summand, rel = atom
        if atom in widened:
            continue
        if summand in problem.asking:
            bound = problem.atoms.setdefault(atom, [])
            rows = problem.rows.items()
            others = [i for i, t in rows if t.name == rel.table and i not in bound]
            if others:
                bound.extend(others)
                widened.add(atom)
                continue
        (x,) = problem.group([schema.table(rel.table)], 1, [{}])
        problem.made_for(x.index, [atom])


@dataclass(frozen=True, slots=True)
class _Run:
    """What one concolic run of a context asks (§6.5): its `requirements`, the
    factors' terms and the pins; its `path`, the atoms of its decisions in the order
    taken; whether the current values meet every factor (`holds`); and whether a
    factor is FALSE whatever the inputs at the cases the path took (`false`)."""

    requirements: tuple[Term, ...]
    path: tuple[Term, ...]
    holds: bool
    false: bool


@dataclass(frozen=True, slots=True)
class _Stuck:
    """A requirement no values meet: the atoms an unsatisfiable core holds."""

    atoms: tuple[Term, ...]


_Answer = _Stuck | Status | None


def _requirements(problem: OpenRows, domain: Concolic, condition: Term) -> _Run:
    """What `domain`'s run of a target's context `condition` asks of `problem`'s
    inputs (§6.5): that it is positive, and the pins; and the atoms of its path. The
    current values meet it where the context is positive at them and they meet the
    schema's conditions on the cells it reads (§8.2)."""
    asked = domain.asked(condition)
    false = any(not isinstance(a, Symbol) and a is not True for a in asked)
    path = tuple(Indicator(a.term) for a in domain.atoms.values())
    requirements, fixed = _linearized(
        [Indicator(a.term) for a in asked if isinstance(a, Symbol)],
        frozenset(BVar(m, INT) for m in problem.multiplicities.values()),
        Current(domain.params, environment(problem.current)),
    )
    requirements.extend(pinned(domain.pins | fixed, problem.current))
    holds = not false and all(current(a) is True for a in asked)
    if holds:
        read = frozenset().union(*map(variables, [*requirements, *path]))
        now = Current(domain.params, environment(problem.current))
        holds = all(now.u(r, now.env) == 1 for r in problem.schema_requirements(read))
    return _Run(tuple(requirements), path, holds, false)


def _linearized(
    terms: Sequence[Term], multiplicities: frozenset[Term], now: Current
) -> tuple[list[Term], frozenset[Term]]:
    """`terms` with one operand of each product, division or remainder whose operands
    both read inputs at its current value, and the inputs those operands read, which
    are pinned: of a product the operand that reads only multiplicities where one
    does, else the right one; of a division or a remainder the divisor. The path
    constraints stay linear, as DART and CUTE keep them (§6.5, §7.5)."""
    fixed: set[Term] = set()
    done: dict[Term, Term] = {}

    def visit(term: Term) -> Term:
        found = done.get(term)
        if found is not None:
            return found
        children = [visit(c) for c in term.children]
        rebuilt = term.rebuild(children) if children else term
        match rebuilt:
            case (
                Mul(left=left, right=right)
                | Div(left=left, right=right)
                | Mod(left=left, right=right)
            ) if variables(left) and variables(right):
                kept = (
                    left
                    if isinstance(rebuilt, Mul) and variables(left) <= multiplicities
                    else right
                )
                fixed.update(variables(kept))
                sort = kept.sort
                assert isinstance(sort, ScalarSort)
                value = literal(now.value(kept, now.env), sort)
                rebuilt = rebuilt.rebuild(
                    [value if c is kept else c for c in (left, right)]
                )
        done[term] = rebuilt
        return rebuilt

    return [visit(t) for t in terms], frozenset(fixed)


def _negated(
    problem: OpenRows,
    path: Sequence[Term],
    live: Sequence[Term],
    asked: Sequence[Sequence[Term]],
    forced: set[Term],
    database: Database,
    params: Params,
    encodings: Encodings,
    answers: Answers,
) -> bool:
    """Whether a next path has values (§6.5): one of `live`, the core's atoms not
    forced, negated, the last first, the path's atoms before it kept and every path
    `asked` excluded, as assumptions; the inputs then take them, so the next run shows
    what the changed case gives. An atom whose negation is blocked by a core of
    forced atoms alone is forced."""
    excluded = [_excluded(p) for p in asked if p]
    for atom in reversed(live):
        assert isinstance(atom, Indicator)
        before = [a for a in path[: path.index(atom)] if a not in forced]
        hard = [Indicator(_untrue(atom.cond)), *(a for a in path if a in forced)]
        match _solved(
            problem,
            hard,
            (*before, *excluded),
            database,
            params,
            encodings,
            answers,
        ):
            case None:
                return True
            case _Stuck(atoms=core):
                if not core:
                    forced.add(atom)
            case Status():
                pass
    return False


def _excluded(path: Sequence[Term]) -> Term:
    """That a path asked is not taken again: one of its atoms not TRUE."""
    return Indicator(
        nary(Or3, [_untrue(a.cond) for a in path if isinstance(a, Indicator)])
    )


def _untrue(cond: Term) -> Term:
    """`cond IS NOT TRUE`: FALSE or UNKNOWN."""
    return Or3((Not3(cond), IsNull(cond)))


def _solved(
    problem: OpenRows,
    requirements: Sequence[Term],
    assumed: Sequence[Term],
    database: Database,
    params: Params,
    encodings: Encodings,
    answers: Answers,
) -> _Answer:
    """`requirements` and the schema's conditions on the cells they read solved over
    the fixed rows `database` with `assumed` beside them, never given up, component by
    component (`solve_components`), each input taking its value from the solution,
    hinted its current value and a foreign-key cell its parents' keys (§6.5, §7):
    None when every component has values; else the assumptions an unsatisfiable
    core holds, or the status."""
    read = frozenset().union(*map(variables, [*requirements, *assumed]))
    hinted = [*((c, (v,)) for c, v in problem.current.items()), *problem.hints.items()]

    def answer(
        component: Sequence[Term],
        held: Sequence[Term],
        hints: Mapping[Term, Sequence[Value]],
    ) -> Outcome:
        return answers.solve(
            component,
            held,
            database,
            problem.instance.schema,
            params,
            encodings,
            hints,
            problem,
        )

    match solve_components(
        [*requirements, *problem.schema_requirements(read)],
        assumed,
        problem.current,
        hinted,
        params,
        answer,
        problem.assign,
    ):
        case None:
            return None
        case Blocked(core=core):
            return _Stuck(core)
        case Undecided():
            return Status.UNDECIDED
        case Unfit():
            return Status.MISSED


def _extension(
    instance: Instance, problem: OpenRows, params: Params
) -> Database | None:
    """The database with the input rows at their current values and the parents the
    chase gives them; None when the new rows do not meet the schema."""
    database = chase(instance.extended(problem.made()), instance.schema)
    added = [
        (name, row)
        for name, table in database.items()
        for row, n in table.items()
        if n > instance.database[name].get(row, 0)
    ]
    return database if valid_rows(database, added, instance.schema, params) else None
