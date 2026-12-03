"""`solution`: values for a branch's requirements, component by component
(design/generate.md §7.2–§7.5): the components the current values do not meet, each
by the CSP when it lies in its fragment, else, or when the CSP proves nothing, by
the solver in `generate`'s encoding."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from parseval.generate.solving.cells import asks_null, classes, pinned
from parseval.generate.solving.encode import GeneratingEncoder, decoded, states
from parseval.generate.solving.formulas import in_fragment
from parseval.generate.solving.propagation import (
    Fresh,
    Infeasible,
    Solved,
    Unsolved,
    environment,
    propagate,
)
from parseval.ir.binding import replaced
from parseval.ir.eval import Database, Env, Evaluator, Params, Value, evaluate_value
from parseval.ir.sorts import ScalarSort, StringSort
from parseval.ir.specs import Schema
from parseval.ir.terms import (
    Indicator,
    IsNull,
    Not3,
    Term,
)
from parseval.ir.values import literal
from parseval.solver import Core, Kind, Solver, Solvers, Undecided, Valid
from parseval.solver.encode import components, name, variables


@dataclass(frozen=True, slots=True)
class Blocked:
    """No values satisfy a component as encoded: a fact about the cells the search
    had, never a proof about the target (design/generate.md §3.8, §6.6); `core`, the
    assumptions an unsatisfiable core holds, none where the component is blocked
    without them."""

    core: tuple[Term, ...] = ()


@dataclass(frozen=True, slots=True)
class Unfit:
    """A model with a value no literal of its column holds: the encoding's domains
    did not foresee it (design/generate.md §3.8, §7.4)."""


Outcome = dict[Term, Value] | Blocked | Undecided | Unfit  # one component's answer


class Current(Evaluator):
    """The evaluator at the inputs' current values `env`, for requirements: terms over
    the inputs with no binder in them, each subterm's value computed once, as a term
    shares its subterms (a count's number, read at each bound of a difference)."""

    def __init__(self, params: Params, env: Env) -> None:
        super().__init__({}, params)
        self.env = env
        self._values: dict[Term, Value] = {}

    def value(self, term: Term, env: Env) -> Value:
        if term in self._values:
            return self._values[term]
        found = self._values[term] = super().value(term, env)
        return found


def solve_components(
    requirements: Sequence[Term],
    assumed: Sequence[Term],
    current: dict[Term, Value],
    hinted: Iterable[tuple[Term, Iterable[Value]]],
    params: Params,
    answer: Callable[
        [Sequence[Term], Sequence[Term], Mapping[Term, Sequence[Value]]], Outcome
    ],
    assign: Callable[[Mapping[Term, Value]], None],
) -> Blocked | Undecided | Unfit | None:
    """`requirements` solved component by component with `assumed` beside them, never
    given up (§6.4, §6.5, §7.2): each component the `current` values do not meet
    answered by `answer`, from its requirements, its assumptions and each class's
    hints, the values `hinted` gives its cells; its values given to `assign`. None
    when every component has values, each cell of a class then at its
    representative's; else the first answer without values, its core over `assumed`
    as given. An assumption is written over the classes the requirements make and
    joins the component of the cells it reads; it makes no class itself."""
    found = classes(requirements)
    mapping = found.representative
    written = {replaced(a, mapping): a for a in assumed}
    hints: dict[Term, list[Value]] = {}
    for c, values in hinted:
        hints.setdefault(mapping.get(c, c), []).extend(values)
    now = Current(params, environment(current))
    for component in components([*found.requirements, *written]):
        # A component the current values meet asks the solver nothing.
        if all(now.u(r, now.env) == 1 for r in component):
            continue
        hard = [r for r in component if r not in written]
        held = [r for r in component if r in written]
        match answer(hard, held, hints):
            case dict() as solved:
                assign(solved)
            case Blocked(core=core):
                return Blocked(tuple(written[a] for a in core))
            case Undecided() | Unfit() as failed:
                return failed
    for c, representative in mapping.items():
        if representative in current:
            current[c] = current[representative]
    return None


class Encodings:
    """One search's terms (design/generate.md §7.4): one solver from the factory, one
    Z3 context, and an encoder for each set of cells it solves with concrete, so a
    term its rounds share is built once; each question is a solver of its own in
    that context. One search's state, or one proposal's by rows."""

    def __init__(self, solvers: Solvers, schema: Schema) -> None:
        self.solver: Solver[Any] = solvers()
        self._schema = schema
        self._encoders: dict[frozenset[Term], GeneratingEncoder[Any]] = {}

    def encoder(self, concrete: frozenset[Term]) -> GeneratingEncoder[Any]:
        """The encoder with the cells `concrete` never NULL (§7.2)."""
        found = self._encoders.get(concrete)
        if found is None:
            found = GeneratingEncoder(self.solver, concrete, self._schema)
            self._encoders[concrete] = found
        return found


def solve(
    component: Sequence[Term],
    database: Database,
    schema: Schema,
    params: Params,
    encodings: Encodings,
    hints: Mapping[Term, Sequence[Value]],
    current: Mapping[Term, Value],
    fresh: Fresh,
    never_null: frozenset[Term],
    assumed: Sequence[Term] = (),
) -> Outcome:
    """Values for the cells of one component over `database`, a database of
    `schema`, or why there are none, in two stages
    (design/generate.md §7.4): first with each cell concrete that no requirement asks to
    be NULL; when that is blocked, again with every cell nullable but those
    `never_null`, and that answer stands. Each stage solves by the CSP when the
    component lies in its fragment, trying the values `hints` gives a cell first,
    then a `fresh` one; else, or when the CSP proves nothing, by a solver of its own
    over the search's `encodings`, which keeps as many cells at their `current`
    values as the component allows (§7.2, §7.3, §7.4). `assumed` holds beside the component, never given
    up: a block over it names the part of it a core holds (§6.5, §7.4)."""
    cells = frozenset().union(*map(variables, [*component, *assumed]))
    admits = cells - never_null
    asked = admits & frozenset().union(*map(asks_null, component))

    def stage(nullable: frozenset[Term]) -> Outcome:
        concrete = cells - nullable
        return _solved(
            component,
            database,
            schema,
            params,
            encodings,
            hints,
            current,
            fresh,
            concrete,
            assumed,
        )

    first = stage(asked)
    if isinstance(first, Blocked) and admits - asked:
        return stage(admits)
    return first


def _solved(
    component: Sequence[Term],
    database: Database,
    schema: Schema,
    params: Params,
    encodings: Encodings,
    hints: Mapping[Term, Sequence[Value]],
    current: Mapping[Term, Value],
    fresh: Fresh,
    concrete: frozenset[Term],
    assumed: Sequence[Term],
) -> Outcome:
    """One stage of `solve`, the cells `concrete` never NULL; a component with
    assumptions goes to the solver, which gives cores, the CSP none (§7.4)."""
    if not assumed and all(in_fragment(r) for r in component):
        match propagate(component, database, params, hints, fresh, concrete):
            case Solved(values=values):
                return dict(values)
            case Infeasible():
                return Blocked()
            case Unsolved():
                pass
    stated = _concretized(component, database, schema, params, current)
    solver = encodings.solver
    encoder = encodings.encoder(concrete)
    hypotheses = [encoder.factor(r) for r in stated]
    hypotheses.extend(encoder.defined(stated))
    cells = frozenset().union(*map(variables, [*component, *assumed]))
    # Kept in this order, the first the most (§7.4): a cell is NULL where a requirement
    # asks it, not where the solver chose it; a string is readable, which conflicts
    # only with a requirement that needs another character; then current values.
    present = [Indicator(Not3(IsNull(c))) for c in sorted(cells - concrete, key=repr)]
    not_null = [encoder.factor(p) for p in present]
    readable = [
        solver.readable(encoder.scalar(c).value)
        for c in sorted(cells, key=repr)
        if isinstance(c.sort, StringSort)
    ]
    kept = [encoder.factor(p) for p in pinned(cells & current.keys(), current)]
    false = solver.literal(False, Kind.BOOL)
    held = [encoder.factor(a) for a in assumed]
    # The domains of what this question reads, once all of it is encoded (§7.4).
    hypotheses.extend(encoder.domains([*stated, *assumed, *cells]))
    match solver.model(hypotheses, false, [*not_null, *readable, *kept], held):
        case Valid():
            return Blocked()
        case Core(indices=indices):
            return Blocked(tuple(assumed[i] for i in indices))
        case Undecided():
            return Undecided()
        case model:
            pass
    found: dict[Term, Value] = {}
    for c in cells:
        key = name(c)
        if model.get(f"{key}?") is True:
            found[c] = None
        elif key in model:
            sort = c.sort
            assert isinstance(sort, ScalarSort)
            value = decoded(model[key], sort)
            if value is None:
                return Unfit()
            found[c] = value
    return found


def _concretized(
    component: Sequence[Term],
    database: Database,
    schema: Schema,
    params: Params,
    current: Mapping[Term, Value],
) -> list[Term]:
    """The component with each operator `generate`'s encoding does not state, a test
    the CSP did not settle, at its current value, and the cells it reads pinned
    there (§6.5, §7.5). Each shared subterm is stated once."""
    env = environment(current)
    pins: set[Term] = set()
    done: dict[Term, Term] = {}

    def stated(t: Term) -> Term:
        found = done.get(t)
        if found is not None:
            return found
        if isinstance(t.sort, ScalarSort) and not states(t, schema) and variables(t):
            pins.update(variables(t))
            found = literal(evaluate_value(t, database, params, env), t.sort)
        elif not t.children:
            found = t
        else:
            found = t.rebuild([stated(c) for c in t.children])
        done[t] = found
        return found

    return [stated(r) for r in component] + pinned(pins, current)


# ---- the rows of a model -----------------------------------------------------------
