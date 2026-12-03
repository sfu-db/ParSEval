"""`propagation`: the CSP's search (design/generate.md §7.3): a value space per cell,
narrowed by atoms, branching on the disjunction with the fewest options; an
assignment is checked by the reference evaluator, so the CSP never claims values it
has not checked, and its *infeasible* is exact, as the rewriting is."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Container, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, time

from parseval.generate.solving.formulas import (
    Atom,
    Conjunction,
    Disjunction,
    Formula,
    Op,
    Truth,
    all_of,
    holds,
    truth,
)
from parseval.ir.eval import Database, Params, Value, evaluate_value
from parseval.ir.sorts import (
    ScalarSort,
)
from parseval.ir.structure import constants
from parseval.ir.terms import (
    Attr,
    BVar,
    Const,
    Indicator,
    Term,
    value_problem,
)
from parseval.ir.terms.strings import like
from parseval.ir.values import default, neighbours, step
from parseval.solver.encode import variables

Fresh = Callable[[ScalarSort, Container[Value]], Value]  # a fresh value of the sort,
# none of those given (§8.1)

# ---- value spaces ------------------------------------------------------------------


@dataclass(slots=True)
class Space:
    """The values one cell may still take."""

    sort: ScalarSort
    null: bool | None = None
    equals: object = None
    excluded: set[object] = field(default_factory=set)
    lower: object = None
    lower_strict: bool = False
    upper: object = None
    upper_strict: bool = False
    texts: list[tuple[Op, object]] = field(default_factory=list)  # LIKE patterns
    # Tests `(cell, condition, outcome)`, checked by evaluation under `params`; they
    # narrow nothing (§7.3).
    tests: list[tuple[Term, Term, Truth]] = field(default_factory=list)
    params: Params | None = None

    def narrow(self, op: Op, value: object) -> bool:
        """Apply one atom on constants; False when no value remains."""
        match op:
            case Op.TEST:
                assert isinstance(value, tuple)
                self.tests.append(value)
                return True
            case Op.NULL:
                if self.null is False:
                    return False
                self.null = True
                return True
            case Op.DISTINCT:
                self.excluded.add(value)
                return self.null is True or self.admits_some()
        if self.null is True:
            return False
        self.null = False
        if op in _TEXTS:
            self.texts.append((op, value))
            return self.admits_some()
        match op:
            case Op.EQ:
                if self.equals is not None and self.equals != value:
                    return False
                self.equals = value
            case Op.NE:
                self.excluded.add(value)
            case Op.GT | Op.GE:
                if self.lower is None or value > self.lower:  # type: ignore[operator]
                    self.lower, self.lower_strict = value, op is Op.GT
                elif value == self.lower and op is Op.GT:
                    self.lower_strict = True
            case Op.LT | Op.LE:
                if self.upper is None or value < self.upper:  # type: ignore[operator]
                    self.upper, self.upper_strict = value, op is Op.LT
                elif value == self.upper and op is Op.LT:
                    self.upper_strict = True
        return self.admits_some()

    def meet(self, other: Space) -> bool:
        """Narrow to the values `other` admits too (§7.3): one NULL-ness, the tighter
        bounds, the excluded values and patterns of both, one value to equal; False
        when no value remains."""
        found: list[tuple[Op, object]] = []
        if other.null is not None:
            found.append((Op.NULL if other.null else Op.NOT_NULL, None))
        if other.equals is not None:
            found.append((Op.EQ, other.equals))
        if other.lower is not None:
            found.append((Op.GT if other.lower_strict else Op.GE, other.lower))
        if other.upper is not None:
            found.append((Op.LT if other.upper_strict else Op.LE, other.upper))
        found.extend((Op.DISTINCT, v) for v in other.excluded)
        found.extend(t for t in other.texts if t not in self.texts)
        found.extend((Op.TEST, t) for t in other.tests if t not in self.tests)
        return all(self.narrow(op, value) for op, value in found)

    def admits_some(self) -> bool:
        """Whether the bounds and the value it must equal leave room; a full check
        is the assignment's. Tests are not read: they narrow nothing (§7.3)."""
        if self.equals is not None:
            return self._fits(self.equals)
        if self.lower is not None and self.upper is not None:
            if self.lower > self.upper:  # type: ignore[operator]
                return False
            if self.lower == self.upper:
                strict = self.lower_strict or self.upper_strict
                return not strict and self.lower not in self.excluded
        return True

    def admits(self, value: object) -> bool:
        """Whether `value` lies in the space and passes its tests."""
        return self._fits(value) and all(self.passes(t, value) for t in self.tests)

    def _fits(self, value: object) -> bool:
        """Whether `value` lies in the space, its tests aside."""
        if value is None:
            return self.null is not False
        if self.null is True or value in self.excluded:
            return False
        if self.equals is not None and value != self.equals:
            return False
        low, high = self.lower, self.upper
        below = low is not None and (
            value < low or (self.lower_strict and value == low)  # type: ignore[operator]
        )
        above = high is not None and (
            value > high or (self.upper_strict and value == high)  # type: ignore[operator]
        )
        if below or above:
            return False
        return all(_text_holds(op, given, value) for op, given in self.texts)

    def passes(self, test: tuple[Term, Term, Truth], value: object) -> bool:
        """Whether the condition of `test` has its outcome with its cell at `value`,
        by the evaluator (§7.3)."""
        cell, condition, outcome = test
        assert self.params is not None, "a space with tests has parameters"
        env = environment({cell: value})
        found = evaluate_value(condition, {}, self.params, env)
        return found is outcome

    def copy(self) -> Space:
        return replace(
            self,
            excluded=set(self.excluded),
            texts=list(self.texts),
            tests=list(self.tests),
        )


# ---- the search --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Solved:
    """Values for the cells, checked by the evaluator."""

    values: Mapping[Term, Value]


@dataclass(frozen=True, slots=True)
class Infeasible:
    """No values satisfy the requirements: exact in the fragment."""


@dataclass(frozen=True, slots=True)
class Unsolved:
    """The search found no checked values, and proved nothing."""


Answer = Solved | Infeasible | Unsolved


def propagate(
    requirements: Sequence[Term],
    database: Database,
    params: Params,
    hints: Mapping[Term, Sequence[Value]],
    fresh: Fresh,
    concrete: frozenset[Term],
) -> Answer:
    """Values for the cells of `requirements`, all in the fragment, under which each
    is 1, a cell trying the values its literals give it first, then those `hints`
    gives it, then a fresh one; the cells `concrete` never NULL (§7.2, §7.3)."""
    formula = all_of(_formula(r) for r in requirements)
    found = sorted(frozenset().union(*map(variables, requirements)), key=repr)
    constants = _constants_by_sort(requirements)
    search = _Search(requirements, database, params, constants, hints, fresh)
    state = _State(
        {
            v: Space(_sort(v), null=False if v in concrete else None, params=params)
            for v in found
        },
        {},
        [],
        [],
        set(found),
    )
    if not search.narrow(formula, state):
        return Infeasible()
    values = search.solve(state)
    if values is not None:
        return Solved(values)
    return Unsolved() if search.inconclusive else Infeasible()


def _formula(requirement: Term) -> Formula:
    """The formula under which a requirement of the fragment, `[φ]`, is 1 (§7.3)."""
    match requirement:
        case Indicator(cond=cond):
            found = truth(cond, True)
            if found is not None:
                return found
    raise TypeError(f"not a requirement of the fragment: {requirement}")


@dataclass(slots=True)
class _State:
    """The classes of cells, their spaces, the cells kept apart and the choices of
    one point of the search (§7.3). A class is the cells SAME links joined; its
    space is kept under its representative, the cell `parent` leads to. A copy
    shares its spaces with the state it was taken from until it narrows one:
    `owned` are the spaces it may change in place."""

    spaces: dict[Term, Space]
    parent: dict[Term, Term]
    apart: list[tuple[Term, Term]]
    choices: list[tuple[Formula, ...]]
    owned: set[Term]

    def copy(self) -> _State:
        return _State(
            dict(self.spaces),
            dict(self.parent),
            list(self.apart),
            list(self.choices),
            set(),
        )

    def find(self, cell: Term) -> Term:
        """The representative of `cell`'s class."""
        while (up := self.parent.get(cell, cell)) is not cell:
            cell = up
        return cell

    def space(self, cell: Term) -> Space:
        return self.spaces[self.find(cell)]

    def narrow(self, cell: Term, op: Op, value: object) -> bool:
        """Narrow the space of `cell`'s class; False when no value remains."""
        return self._owned(self.find(cell)).narrow(op, value) and self.separated()

    def merge(self, a: Term, b: Term) -> bool:
        """`a` and `b` one class, its space the intersection of theirs; False when
        no value remains."""
        ra, rb = self.find(a), self.find(b)
        if ra is rb:
            return True
        self.parent[rb] = ra
        other = self.spaces.pop(rb)
        return self._owned(ra).meet(other) and self.separated()

    def keep_apart(self, a: Term, b: Term) -> bool:
        self.apart.append((a, b))
        return self.separated()

    def separated(self) -> bool:
        """Whether no two cells kept apart are of one class, or of two classes that
        must equal one same value."""
        for a, b in self.apart:
            ra, rb = self.find(a), self.find(b)
            if ra is rb:
                return False
            x, y = self.spaces[ra].equals, self.spaces[rb].equals
            if x is not None and y is not None and x == y:
                return False
        return True

    def classes(self) -> list[tuple[Term, list[Term]]]:
        """Each representative with the cells of its class."""
        found: dict[Term, list[Term]] = {r: [] for r in self.spaces}
        for c in sorted((*self.spaces, *self.parent), key=repr):
            found[self.find(c)].append(c)
        return list(found.items())

    def _owned(self, representative: Term) -> Space:
        """The space of a class, copied first if it is shared."""
        if representative not in self.owned:
            self.spaces[representative] = self.spaces[representative].copy()
            self.owned.add(representative)
        return self.spaces[representative]


class _Search:
    def __init__(
        self,
        requirements: Sequence[Term],
        database: Database,
        params: Params,
        constants: Mapping[type, list[object]],
        hints: Mapping[Term, Sequence[Value]],
        fresh: Fresh,
    ) -> None:
        self.requirements = requirements
        self.database = database
        self.params = params
        self.constants = constants
        self.hints = hints
        self.fresh = fresh
        self.inconclusive = False

    def narrow(self, formula: Formula, state: _State) -> bool:
        """Apply atoms and conjunctions; keep disjunctions as choices."""
        pending = [formula]
        while pending:
            item = pending.pop()
            match item:
                case True:
                    continue
                case False:
                    return False
                case Conjunction(items=items):
                    pending.extend(items)
                case Disjunction(items=items):
                    state.choices.append(items)
                case Atom(cell=a, op=Op.SAME, value=Term() as b):
                    if not state.merge(a, b):
                        return False
                case Atom(cell=a, op=Op.APART, value=Term() as b):
                    if not state.keep_apart(a, b):
                        return False
                case Atom(cell=c, op=op, value=value):
                    if not state.narrow(c, op, value):
                        return False
        return True

    def solve(self, state: _State) -> dict[Term, Value] | None:
        """Propagate, then branch on the choice with the fewest options. A leaf whose
        values the candidates do not settle ends the search open: the solver takes
        the component (§7.3)."""
        if not self.propagate(state):
            return None
        if not state.choices:
            return self.assign(state)
        k = min(range(len(state.choices)), key=lambda i: len(state.choices[i]))
        options = state.choices.pop(k)
        for option in options:
            trial = state.copy()
            if self.narrow(option, trial):
                found = self.solve(trial)
                if found is not None or self.inconclusive:
                    return found
        return None

    def propagate(self, state: _State) -> bool:
        """Drop choices an option of which the spaces already guarantee, drop options
        the spaces rule out, and apply a choice left with one option."""
        changed = True
        while changed:
            changed = False
            remaining: list[tuple[Formula, ...]] = []
            for options in state.choices:
                if any(_entailed(o, state) for o in options):
                    changed = True
                    continue
                viable = tuple(o for o in options if self.narrow(o, state.copy()))
                if not viable:
                    return False
                if len(viable) == 1:
                    if not self.narrow(viable[0], state):
                        return False
                    changed = True
                    continue
                changed = changed or len(viable) < len(options)
                remaining.append(viable)
            state.choices = remaining
        return True

    def assign(self, state: _State) -> dict[Term, Value] | None:
        """Values for the cells, a class sharing one, checked by the evaluator; None,
        and the search inconclusive, when none is found."""
        chosen: dict[Term, Value] = {}  # by representative
        values: dict[Term, Value] = {}
        for representative, group in state.classes():
            space = state.spaces[representative]
            others = [
                rb if ra is representative else ra
                for ra, rb in ((state.find(a), state.find(b)) for a, b in state.apart)
                if representative in (ra, rb)
            ]
            taken = {v for v in chosen.values() if v is not None}
            value = next(
                (
                    v
                    for v in _candidates(
                        space,
                        self.constants,
                        [h for c in group for h in self.hints.get(c, ())],
                        self.fresh(space.sort, taken),
                        len(space.excluded) + len(taken),
                    )
                    if space.admits(v)
                    and all(o not in chosen or chosen[o] != v for o in others)
                ),
                _NONE,
            )
            if value is _NONE:
                self.inconclusive = True
                return None
            chosen[representative] = value
            values.update((c, value) for c in group)
        if not self._checked(values):
            self.inconclusive = True
            return None
        return values

    def _checked(self, values: Mapping[Term, Value]) -> bool:
        """Whether every requirement is 1 under `values`, by the evaluator."""
        env = environment(values)
        return all(
            evaluate_value(r, self.database, self.params, env) == 1
            for r in self.requirements
        )


_NONE = object()


def _entailed(formula: Formula, state: _State) -> bool:
    """Whether the spaces already guarantee `formula`: each cell it reads has one
    possible value, which satisfies it."""
    match formula:
        case bool():
            return formula
        case Conjunction(items=items):
            return all(_entailed(i, state) for i in items)
        case Disjunction(items=items):
            return any(_entailed(i, state) for i in items)
        case Atom(cell=a, op=Op.SAME, value=Term() as b):
            return state.find(a) is state.find(b)
        case Atom(cell=a, op=Op.APART, value=Term() as b):
            x, y = state.space(a).equals, state.space(b).equals
            return x is not None and y is not None and x != y
        case Atom(cell=c, op=op, value=value):
            space = state.space(c)
            if space.null is True:
                return op in (Op.NULL, Op.DISTINCT)
            if space.null is False and op is Op.NOT_NULL:
                return True
            if op is Op.TEST:
                assert isinstance(value, tuple)
                return space.equals is not None and space.passes(value, space.equals)
            if space.equals is None or space.null is not False:
                return op is Op.DISTINCT and value in space.excluded
            return op not in (Op.NULL,) and _atom_holds(op, space.equals, value)
    raise TypeError(formula)


def _atom_holds(op: Op, v: object, value: object) -> bool:
    match op:
        case Op.DISTINCT:
            return v != value
        case Op.LIKE | Op.UNLIKE:
            return _text_holds(op, value, v)
    return holds(op, v, value)


def _candidates(
    space: Space,
    constants: Mapping[type, list[object]],
    hints: Sequence[Value],
    fresh: Value,
    taken: int,
) -> Iterator[Value]:
    """Values worth trying, most preferred first (§7.3): the value it must equal, NULL
    when it must be; else the literals that bound it as reference, each moved by a
    step to the side the bound asks (`x > 5` takes 6, `x >= 5` takes 5, `x <> 5`
    takes 6), since only values at a literal tell `x > 5` from `x >= 5`; the values
    its tests' constants and their texts; `hints` offers (its current value, the
    keys of fixed parents); a fresh value;
    the constants of its sort and their neighbours; where its values begin
    (`_origin`); NULL; then a
    walk from a bound or the default. The walk ends at the upper bound, at the
    sort's last value, and after `taken + 1` values, `taken` the values the space
    excludes or other classes took: a consistent space admits one of those."""
    if space.equals is not None:
        yield space.equals  # type: ignore[misc]
        return
    if space.null is True:
        yield None
        return
    sort = space.sort
    yield from _fit(_from_literals(space), sort)
    yield from _fit(_from_texts(space), sort)
    yield from _fit(_from_tests(space), sort)
    yield from hints
    yield from _fit((fresh,), sort)
    yield from _fit(constants.get(type(sort), ()), sort)
    start = _origin(sort)
    yield from _fit((start,), sort)
    if space.null is None:
        yield None
    if space.texts:
        # A walk meets a value only in a space of bounds and excluded values; past a
        # pattern the candidates end, and the component is open.
        return
    origin = space.lower if space.lower is not None else start
    yield from itertools.islice(_walk(origin, space), taken + 1)


def _from_tests(space: Space) -> Iterator[object]:
    """The constants of a space's tests and their neighbours, each also as its text,
    which a cast from the cell's text may read (§7.3)."""
    for _, condition, _ in space.tests:
        for c in constants(condition):
            for v in (c, *neighbours(c)):
                yield v
                if not isinstance(v, str):
                    yield v.isoformat() if isinstance(v, date | time) else str(v)


def _from_literals(space: Space) -> Iterator[object]:
    """The literals bounding a space, each moved inward by a step when the bound is
    strict or the literal excluded: the lower bound up, the upper bound down."""
    if space.lower is not None:
        low = space.lower
        yield _stepped(low, up=True) if space.lower_strict else low
    if space.upper is not None:
        high = space.upper
        yield _stepped(high, up=False) if space.upper_strict else high
    for value in sorted(space.excluded, key=repr):
        if value is not None:
            yield _stepped(value, up=True)
            yield _stepped(value, up=False)


def _stepped(value: object, up: bool) -> object:
    """`value` moved a step (`step`); None where that is the empty string, which is
    no candidate of its own (§7.3)."""
    found = step(value, up)  # type: ignore[arg-type]
    return None if found == "" else found


_TEXTS = (Op.LIKE, Op.UNLIKE)


def _text_holds(op: Op, given: object, value: object) -> bool:
    """Whether `value` meets the string atom `op` with its `given` payload."""
    match op, given, value:
        case Op.LIKE, (str(pattern), bool(fold)), str():
            return like(value, pattern, fold)
        case Op.UNLIKE, (str(pattern), bool(fold)), str():
            return not like(value, pattern, fold)
    return False


def _origin(sort: ScalarSort) -> Value:
    """Where a class's own values begin: its sort's default, but `'a'` for text,
    since the empty string is no candidate of its own (§7.3)."""
    start = default(sort)
    return step(start, up=True) if start == "" else start


def _from_texts(space: Space) -> Iterator[object]:
    """Values the patterns of a space take as reference (§7.3): a pattern's shortest
    match, with each `%` a letter, with its case flipped; for a pattern to miss, its
    literal changed at the last character."""
    for op, given in space.texts:
        match op, given:
            case Op.LIKE, (str(pattern), bool(fold)):
                shortest = pattern.replace("%", "").replace("_", "a")
                yield shortest
                yield pattern.replace("%", "a").replace("_", "a")
                if fold:
                    yield shortest.swapcase()
            case Op.UNLIKE, (str(pattern), _):
                shortest = pattern.replace("%", "").replace("_", "a")
                if shortest:
                    yield shortest[:-1] + chr(ord(shortest[-1]) + 1)


def _fit(
    values: Iterator[object] | Sequence[object], sort: ScalarSort
) -> Iterator[Value]:
    """The values of `values` that are values of `sort` (`value_problem`)."""
    for v in values:
        if v is not None and value_problem(v, sort) is None:  # type: ignore[arg-type]
            yield v  # type: ignore[misc]


def _walk(origin: object, space: Space) -> Iterator[Value]:
    """Values from `origin` upward, a step at a time (`step`), past a strict lower
    bound, while they stay under the upper bound and are values of the sort."""
    value: object = origin
    while value is not None and (space.upper is None or value <= space.upper):  # type: ignore[operator]
        if value_problem(value, space.sort) is not None:  # type: ignore[arg-type]
            return
        if not (space.lower_strict and value == space.lower):
            yield value  # type: ignore[misc]
        value = step(value, up=True)  # type: ignore[arg-type]


def _constants_by_sort(requirements: Sequence[Term]) -> dict[type, list[object]]:
    """The constants of the requirements and their neighbours, by sort class."""
    found: dict[type, list[object]] = {}

    def walk(t: Term) -> None:
        if isinstance(t, Const):
            values = found.setdefault(type(t.sort), [])
            for v in (t.value, *neighbours(t.value)):
                if v not in values:
                    values.append(v)
        for c in t.children:
            walk(c)

    for r in requirements:
        walk(r)
    return found


def _sort(variable: Term) -> ScalarSort:
    sort = variable.sort
    assert isinstance(sort, ScalarSort)
    return sort


def environment(values: Mapping[Term, Value]) -> tuple[object, ...]:
    """The evaluator's environment for `values`: `BVar(i)` read as `env[-1 - i]`, a
    row variable as the tuple of its columns."""
    rows: dict[int, dict[int, Value]] = {}
    scalars: dict[int, Value] = {}
    for v, value in values.items():
        match v:
            case Attr(row=BVar(index=i), index=j):
                rows.setdefault(i, {})[j] = value
            case BVar(index=i):
                scalars[i] = value
    top = max([*rows, *scalars], default=-1)
    env: list[object] = []
    for i in range(top, -1, -1):
        if i in rows:
            width = max(rows[i]) + 1
            env.append(tuple(rows[i].get(j) for j in range(width)))
        else:
            env.append(scalars.get(i))
    return tuple(env)
