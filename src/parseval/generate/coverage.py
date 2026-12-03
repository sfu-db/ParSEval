"""`coverage`: the branches a database covers, by one run of the evaluator that
records every outcome it takes where its decision is reached, a sub-bag correlated
by equalities alone read once for all its keys (design/generate.md §4.2, §4.3); and
what became of each branch of a suite (§3.8)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import combinations

from parseval.generate.decisions.context import Level
from parseval.generate.decisions.outcomes import Branch, Outcome, Status
from parseval.generate.decisions.walk import Decisions, Observed, SummandPlan
from parseval.ir.binding import dangling, shift
from parseval.ir.eval import Database, Env, Evaluator, Params, Row, Value
from parseval.ir.sorts import Sort
from parseval.ir.structure import (
    addends,
    binds,
    factors,
    nary,
    outer_equality,
    sigmas,
    summand_term,
)
from parseval.ir.terms import (
    Lam,
    Limit,
    OrderBy,
    Squash,
    Term,
    UMul,
)

Coverage = tuple[tuple[Branch, Status], ...]
Spine = tuple[tuple[Level, Term | None], ...]


def covered(
    decisions: Decisions, database: Database, params: Params
) -> frozenset[Branch]:
    """The branches one run of the query on `database` takes (§4.2): the outcomes of
    every decision where it is reached (§3.5), and those stated on their own, the
    productive branch and the joins', by their conditions."""
    run = _Run(decisions, Evaluator(database, params))
    run.bag(decisions.query, ())
    run.deferred()
    for branch, condition in decisions.closed:
        if run.evaluator.u(condition, ()):
            run.found.add(branch)
    return frozenset(run.found)


@dataclass(frozen=True, slots=True)
class _Correlation:
    """How a chain of a sub-bag's summands reads the row around it: through the
    equalities `atoms`, each `[e ≡ o]` or `[e = o]` with `e` (`inner`) over the
    chain's binders and `o` (`outer`) over the outer row, read there, and whether it
    is `=`, under which NULL meets nothing (`strict`) (§4.3)."""

    atoms: tuple[Term, ...]
    inner: tuple[Term, ...]
    outer: tuple[Term, ...]
    strict: tuple[bool, ...]


@dataclass(frozen=True, slots=True)
class _Chain:
    """A chain of summands read as one product (`_Run.spines`): each level's factors
    past the binders of the levels below it, the factor each came from and its level,
    those the join lets fail, the binders of each level, and its plans."""

    terms: tuple[Term, ...]
    origin: Mapping[Term, tuple[tuple[int, Term], ...]]
    tolerated: frozenset[Term]
    widths: tuple[int, ...]
    plans: tuple[SummandPlan, ...]


class _Run:
    """One run of a query on one database: the branches taken so far, and the bags
    and summands read, each once for the values of the variables it reads (§4.2); a
    sub-bag correlated by equalities alone read once for every binding it is reached
    at (§4.3). One run's state."""

    def __init__(self, decisions: Decisions, evaluator: Evaluator) -> None:
        self.decisions = decisions
        self.evaluator = evaluator
        self.found: set[Branch] = set()
        self._read: set[tuple[object, Env]] = set()
        self._spine_cache: dict[Level, list[Spine]] = {}
        self._chains: dict[Spine, _Chain] = {}
        self._correlations: dict[Spine, _Correlation | None] = {}
        # The chains read once for all their keys, each with the outer bindings it is
        # reached at so far.
        self._pending: dict[Spine, list[Env]] = {}

    def bag(self, bag: Term, env: Env) -> None:
        """Read `bag` at `env`: its own branches, then its summands."""
        if not self._first(bag, env):
            return
        self._observe(self.decisions.bags.get(bag, ()), env)
        match bag:
            case Lam(param=param, body=body):
                self.body(body, env, (param,))
            case OrderBy(bag=inner) | Limit(bag=inner):
                self.bag(inner, env)

    def deferred(self) -> None:
        """Read each chain deferred to its keys, once for all the outer bindings it is
        reached at, and those its reads reach in turn (§4.3)."""
        while self._pending:
            spine, envs = next(iter(self._pending.items()))
            del self._pending[spine]
            correlation = self._correlation(spine)
            assert correlation is not None
            self._spine(spine, envs, correlation)

    def body(self, body: Term, env: Env, params: tuple[Sort, ...] = ()) -> None:
        """Read the summands of the U term `body` at `env`, `params` binding before
        each summand's own binders."""
        for p in addends(body):
            binders, inner = sigmas(p)
            self.summand(Level((*params, *binders), tuple(factors(inner))), env)

    def summand(self, level: Level, env: Env) -> None:
        """Read a summand at `env`: at each binding where at most one factor it lets
        fail is not positive, the branches of that factor, or, where none fails, the
        positive branch and those of every factor, and the bags and U terms each
        reads there (§4.2). A squash that binds a variable of the summand is read
        flattened, `‖Σ_x f·‖Σ_y g‖‖ = ‖Σ_x Σ_y f·g‖`, so the rows of `g` that one
        factor fails on still bind `x` (§6.1). A chain correlated by equalities alone
        is read later, once for every outer binding it is reached at (§4.3)."""
        if not self._first(summand_term(level.sorts, level.factors), env):
            return
        for spine in self._spines(level):
            correlation = self._correlation(spine)
            if correlation is None:
                self._spine(spine, [env], None)
            else:
                self._pending.setdefault(spine, []).append(env)

    def _spines(self, level: Level) -> list[Spine]:
        """The chains of summands from `level` down through the squashes that bind
        their variables, one per choice of a summand of each squash's body: each
        level with the squash flattened into the next, None for the last."""
        found = self._spine_cache.get(level)
        if found is not None:
            return found
        plan = self.decisions.summands[level]
        own = len(level.sorts)
        squash = next(
            (
                f
                for f in level.factors
                if isinstance(f, Squash)
                and f not in plan.tolerated
                and any(binds(f, i) for i in range(own))
            ),
            None,
        )
        if squash is None:
            found = [((level, None),)]
        else:
            found = []
            for p in addends(squash.arg):
                binders, inner = sigmas(p)
                below = Level(tuple(binders), tuple(factors(inner)))
                found.extend(((level, squash), *rest) for rest in self._spines(below))
        self._spine_cache[level] = found
        return found

    def _chain(self, spine: Spine) -> _Chain:
        """`spine` read as one product, built once."""
        found = self._chains.get(spine)
        if found is not None:
            return found
        widths = tuple(len(level.sorts) for level, _ in spine)
        plans = tuple(self.decisions.summands[level] for level, _ in spine)
        terms: list[Term] = []
        tolerated: set[Term] = set()
        origin: dict[Term, list[tuple[int, Term]]] = {}
        below = sum(widths)
        for k, (level, squash) in enumerate(spine):
            below -= widths[k]
            for f in level.factors:
                if f is squash:
                    continue
                g = shift(f, below)
                terms.append(g)
                origin.setdefault(g, []).append((k, f))
                if f in plans[k].tolerated:
                    tolerated.add(g)
        found = _Chain(
            tuple(terms),
            {g: tuple(o) for g, o in origin.items()},
            frozenset(tolerated),
            widths,
            plans,
        )
        self._chains[spine] = found
        return found

    def _spine(
        self, spine: Spine, envs: list[Env], correlation: _Correlation | None
    ) -> None:
        """Read a chain of summands as one product under each outer binding of `envs`:
        each level's factors read past the binders of the levels below it. Without a
        correlation `envs` is one binding. With one, the product is joined once
        without its equalities, and each binding taken at every outer binding its
        values meet, and, where every other factor holds, at an outer binding one
        equality the join lets fail does not meet, one for each outcome it can take
        there (§4.3)."""
        chain = self._chain(spine)
        width = sum(chain.widths)
        removed: frozenset[Term] = frozenset(
            correlation.atoms if correlation is not None else ()
        )
        product = nary(UMul, [t for t in chain.terms if t not in removed])
        taking = _Taking(self, spine, chain)
        first = envs[0]
        if correlation is None:
            for here, failing in self.evaluator.near(
                product, first, width, chain.tolerated
            ):
                taking.take(here, failing)
            taking.done()
            return
        keys = _Keys(self.evaluator, correlation, envs, chain.tolerated)
        for joined, failing in self.evaluator.near(
            product, first, width, chain.tolerated - removed
        ):
            inner = joined[len(first) :]
            values = keys.inner(joined)
            for outer in keys.meeting(values):
                taking.take((*outer, *inner), failing)
            if failing is not None:
                continue
            for atom, outer in keys.missing(values):
                taking.take((*outer, *inner), atom)
        taking.done()

    def _correlation(self, spine: Spine) -> _Correlation | None:
        """How the chain `spine` reads the row around it, found once; None when it
        reads none, or reads it otherwise than through equalities between its own
        binders and the outer row that bind none of its binders."""
        if spine in self._correlations:
            return self._correlations[spine]
        found = self._correlated(spine)
        self._correlations[spine] = found
        return found

    def _correlated(self, spine: Spine) -> _Correlation | None:
        chain = self._chain(spine)
        width = sum(chain.widths)
        atoms: list[Term] = []
        inner: list[Term] = []
        outer: list[Term] = []
        strict: list[bool] = []
        for g in chain.terms:
            if all(i < width for i in dangling(g)):
                continue
            found = outer_equality(g, width)
            if found is None:
                return None
            e, o, s = found
            atoms.append(g)
            inner.append(e)
            outer.append(o)
            strict.append(s)
        if not atoms:
            return None
        return _Correlation(tuple(atoms), tuple(inner), tuple(outer), tuple(strict))

    def _apart(
        self,
        spine: Spine,
        plans: tuple[SummandPlan, ...],
        offsets: list[int],
    ) -> dict[int, tuple[Branch, list[tuple[int, tuple[int, ...]]]]]:
        """For each squash of `spine` whose duplicate sets rows apart, the duplicate
        and the positions past the outer binding and keys of the atoms its rows are
        apart in: the duplicate is taken where the join gives one binding of the
        squash two rows of its body apart in every one of them (§3.2, §4.2). A body
        with no such atom keeps its own term, a row twice."""
        found: dict[int, tuple[Branch, list[tuple[int, tuple[int, ...]]]]] = {}
        for k, (_, squash) in enumerate(spine):
            if squash is None:
                continue
            below = spine[k + 1][0]
            atoms = self.decisions.apart_atoms(below)
            if not atoms:
                continue
            n = len(below.sorts)
            positions = [(offsets[k] + n - 1 - x.index, key) for x, key in atoms]
            for fp in plans[k].factors:
                if fp.factor is squash:
                    for o in fp.observed:
                        if o.branch.outcome is Outcome.DUPLICATE:
                            found[k] = (o.branch, positions)
        return found

    def _observe(self, observed: Iterable[Observed], env: Env) -> None:
        for o in observed:
            if o.branch not in self.found and self.evaluator.u(o.local, env):
                self.found.add(o.branch)

    def _first(self, term: Term, env: Env) -> bool:
        """Whether `term` is read at the values `env` gives its variables for the first
        time in this run."""
        key = self.evaluator.key(term, env)
        if key in self._read:
            return False
        self._read.add(key)
        return True


class _Taking:
    """What one read of a chain takes at its bindings (§4.2): at a binding where no
    factor fails, each level positive, the branches of every factor and the bags and
    U terms they read, and a squash's duplicate where two rows the join gives one of
    its bindings are apart in every atom (§3.2); at a binding where one factor the
    join lets fail does, that factor's alone. One read's state."""

    def __init__(self, run: _Run, spine: Spine, chain: _Chain) -> None:
        self.run, self.spine, self.chain = run, spine, chain
        self.width = sum(chain.widths)
        self.offsets = [sum(chain.widths[: k + 1]) for k in range(len(spine))]
        self.apart = run._apart(spine, chain.plans, self.offsets)
        # The keys of the atoms a duplicate sets apart, at each squash's binding.
        self.seen: dict[tuple[int, Env], set[tuple[Row, ...]]] = {}

    def take(self, here: Env, failing: Term | None) -> None:
        """What the binding `here`, the outer binding and the chain's, takes, where
        `failing` alone fails."""
        run = self.run
        base = len(here) - self.width
        fails = set(self.chain.origin[failing]) if failing is not None else set()
        if failing is None:
            for k, (branch, positions) in self.apart.items():
                if branch not in run.found:
                    keys = tuple(
                        tuple(here[base + p][j] for j in key) for p, key in positions
                    )
                    at = here[: base + self.offsets[k]]
                    self.seen.setdefault((k, at), set()).add(keys)
        for k, ((_, squash), plan) in enumerate(zip(self.spine, self.chain.plans)):
            at = here[: base + self.offsets[k]]
            if failing is None:
                run.found.add(plan.positive)
            for fp in plan.factors:
                if fp.factor is squash:
                    # Its body is joined in the spine; only its own sizes are read,
                    # a duplicate from the rows the join gives it.
                    if failing is None:
                        read = self.apart.get(k)
                        run._observe(
                            (
                                o
                                for o in fp.observed
                                if read is None or o.branch is not read[0]
                            ),
                            at,
                        )
                    continue
                if failing is not None and (k, fp.factor) not in fails:
                    continue
                run._observe(fp.observed, at)
                for bag in fp.bags:
                    run.bag(bag, at)
                for body in fp.bodies:
                    run.body(body, at)

    def done(self) -> None:
        """The duplicates the read's bindings take together."""
        for (k, _), rows in self.seen.items():
            if any(all(a != b for a, b in zip(u, v)) for u, v in combinations(rows, 2)):
                self.run.found.add(self.apart[k][0])


class _Keys:
    """The outer bindings a correlated chain is read under, by the values of the
    outer sides of its equalities (§4.3): those that meet a binding, and, for each
    equality the join lets fail, those that meet it in every other one. One read's
    state."""

    def __init__(
        self,
        evaluator: Evaluator,
        correlation: _Correlation,
        envs: list[Env],
        tolerated: frozenset[Term],
    ) -> None:
        self.evaluator, self.correlation = evaluator, correlation
        self.met: dict[tuple[Value, ...], list[Env]] = {}
        # For each equality the join lets fail, the outer bindings by their values
        # of the other equalities' outer sides, then of its own.
        self.apart: dict[int, dict[tuple[Value, ...], dict[Value, Env]]] = {
            i: {} for i, atom in enumerate(correlation.atoms) if atom in tolerated
        }
        for env in envs:
            values = tuple(evaluator.value(o, env) for o in correlation.outer)
            null = [v is None and s for v, s in zip(values, correlation.strict)]
            if not any(null):
                self.met.setdefault(values, []).append(env)
            for i, by_rest in self.apart.items():
                if not any(n for j, n in enumerate(null) if j != i):
                    rest = values[:i] + values[i + 1 :]
                    by_rest.setdefault(rest, {}).setdefault(values[i], env)

    def inner(self, joined: Env) -> tuple[Value, ...]:
        """The values of the inner sides at a binding of the chain."""
        return tuple(self.evaluator.value(e, joined) for e in self.correlation.inner)

    def meeting(self, values: tuple[Value, ...]) -> list[Env]:
        """The outer bindings whose values the inner `values` meet: none where an
        inner side of `=` is NULL."""
        if any(v is None and s for v, s in zip(values, self.correlation.strict)):
            return []
        return self.met.get(values, [])

    def missing(self, values: tuple[Value, ...]) -> Iterator[tuple[Term, Env]]:
        """For each equality the join lets fail, an outer binding that meets the
        inner `values` in every other equality and not in it, one for each outcome it
        can take there: one whose outer side is NULL, one whose is another value."""
        for i, by_rest in self.apart.items():
            rest = values[:i] + values[i + 1 :]
            if any(
                v is None and s
                for j, (v, s) in enumerate(zip(values, self.correlation.strict))
                if j != i
            ):
                continue
            candidates = by_rest.get(rest, {})
            atom = self.correlation.atoms[i]
            null = candidates.get(None)
            strict = self.correlation.strict[i]
            # NULL meets NULL under `≡`; under `=` it meets nothing.
            if null is not None and (values[i] is not None or strict):
                yield atom, null
            other = next(
                (
                    env
                    for v, env in candidates.items()
                    if v is not None and v != values[i]
                ),
                None,
            )
            if other is not None:
                yield atom, other


def statuses(
    branches: Iterable[Branch],
    coverages: Iterable[frozenset[Branch]],
    failed: dict[Branch, Status],
) -> Coverage:
    """Each branch with its status: covered when a database's coverage holds it, else
    the reason it was given up on; a branch still waiting when a stage stopped has
    none (§3.8)."""
    union = frozenset().union(*coverages)
    found: list[tuple[Branch, Status]] = []
    for b in branches:
        if b in union:
            found.append((b, Status.COVERED))
        elif b in failed:
            found.append((b, failed[b]))
    return tuple(found)
