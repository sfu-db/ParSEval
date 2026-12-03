"""`walk`: the decisions of a query in SPNF, each a term, and their outcomes
(design/generate.md §3.1–§3.7). One walk over the SPNF, a summand visited once along
its shortest path, lists every branch; for each it records where the run that
measures coverage reads it (§4), and the recipe of its context, built only when the
branch is proposed (§6.1), with the rows its outcome asks, which order it (§3.9)."""

from __future__ import annotations

import heapq
import itertools
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace

from parseval.generate.decisions.context import (
    Level,
    Path,
    Target,
    binder_count,
    bound,
    flat,
    flattened,
    path_condition,
    resolved,
)
from parseval.generate.decisions.joins import Edge, Opened, edges
from parseval.generate.decisions.outcomes import Branch, Decision, Kind, Outcome, Part
from parseval.ir.binding import apply, dangling, instantiate, shift
from parseval.ir.eval import Env
from parseval.ir.facts import Facts, NotNull
from parseval.ir.sorts import BOOL, FnSort, ScalarSort, Sort
from parseval.ir.structure import (
    addends,
    before,
    binds,
    bound_value,
    column_pairs,
    copy_range,
    equivalence,
    factors,
    is_bag,
    nary,
    sigmas,
    summand_term,
)
from parseval.ir.terms import (
    EQ3,
    Aggregate,
    And3,
    App,
    Arithmetic,
    Attr,
    BVar,
    Case,
    Cast,
    Compare3,
    Const,
    DateAdd,
    DateDiff,
    DateTrunc,
    Desc,
    Exists,
    Extract,
    Indicator,
    IsNull,
    Lam,
    Limit,
    Nat,
    Neg,
    Not3,
    Now,
    Null,
    NullSafeEQ,
    Or3,
    OrderBy,
    Rel,
    Rounding,
    Scalar,
    Sigma,
    Squash,
    Term,
    TieBreak,
    TryCast,
    Tuple,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UninterpretedFunc,
    UNot,
    unordered,
)
from parseval.ir.terms.base import per_term
from parseval.ir.terms.strings import (
    Format,
    Like,
    NumericPrefix,
    ReadMoment,
    Substr,
)
from parseval.ir.values import fitted, neighbours
from parseval.normalize.order import term_key
from parseval.normalize.strategy import spnf

Key = tuple[int, ...]  # the columns of a key


@dataclass(frozen=True, slots=True)
class Observed:
    """A branch and the U term that tells whether its outcome is taken where its
    decision is reached: positive at that binding (§4.2)."""

    branch: Branch
    local: Term


@dataclass(frozen=True, slots=True)
class FactorPlan:
    """A factor of a summand: whether the run's join lets it fail (§4.2), the
    branches its decisions take, read at a binding where it is the only factor that
    may fail, and the bags and the U terms read there."""

    factor: Term
    tolerated: bool
    observed: tuple[Observed, ...]
    bags: tuple[Term, ...]
    bodies: tuple[Term, ...]


@dataclass(frozen=True, slots=True)
class SummandPlan:
    """A summand: its positive branch and its factors (§4.2, §4.2)."""

    positive: Branch
    factors: tuple[FactorPlan, ...]
    tolerated: frozenset[Term]


@dataclass(frozen=True, slots=True)
class _Recipe:
    """What a branch's context is built from: the path to its decision, the factors
    its outcome adds there, under the binders of `level` when it adds some (§6.1);
    and the most rows of one bag its outcome asks beyond those factors' own, as
    copies or as rows that differ (§3.9, §6.2)."""

    path: Path
    extra: tuple[Term, ...]
    level: Level | None
    rows: int


class Decisions:
    """The decisions of the query `normal` in SPNF and their branches, in the order
    the walk finds them; where the run reads each (§4): the plan of each summand, the
    branches of each bag, and the branches stated on their own, the productive one
    and those of joins, each with its closed condition; and the context of each
    branch, built when it is asked for (§6.1). `facts` tell which atoms are never
    NULL. One query's state."""

    def __init__(self, normal: Term, facts: Facts) -> None:
        walk = _Walk(facts)
        walk.bag(normal, ())
        walk.run()
        self.query = normal
        self.branches = tuple(walk.recipes)
        self.productive = walk.productive(normal)
        self.summands: Mapping[Level, SummandPlan] = walk.summands
        self.bags: Mapping[Term, tuple[Observed, ...]] = {
            bag: tuple(found.values()) for bag, found in walk.bags.items()
        }
        self.closed: tuple[tuple[Branch, Term], ...] = tuple(walk.closed.items())
        self._walk = walk
        self._targets: dict[Branch, Target] = {}
        self._reaches: dict[Path, Target] = {}

    def target(self, branch: Branch) -> Target:
        """The branch with its context, built the first time it is asked for: the
        path condition along its decision's shortest path (§6.1)."""
        found = self._targets.get(branch)
        if found is None:
            found = self._targets[branch] = self._walk.target(branch)
        return found

    def path(self, branch: Branch) -> Path | None:
        """The path to the branch's decision, which its outcome's factors extend,
        for a summand's positive branch the summands enclosing it; None for a branch
        stated on its own, adding binders of its own, of the query's own summands,
        or whose outcome binds a binder of the path, as the outcome that replaces a
        group's `‖B(t)‖` binds `t`: its whole context is proposed (§5.3)."""
        if branch in self._walk.closed:
            return None
        recipe = self._walk.recipes[branch]
        if recipe.level is not None:
            return None
        # A summand's positive branch is its own level: the summands enclosing it
        # are its path.
        path = recipe.path if recipe.extra else recipe.path[:-1]
        return path if path and _binds_all(path) else None

    def bound(self, branch: Branch, at: Env) -> Target | None:
        """The branch's target with its context bound at `at`, a witness of its path
        on a database; None where the witness keeps no row (§5.3, §6.1)."""
        path = self.path(branch)
        assert path is not None
        outcome = self._walk.full(branch)[len(path) :]
        condition = bound(path, outcome, at, self._walk.facts.schema)
        if condition is None:
            return None
        return replace(self.target(branch), condition=condition)

    def apart_atoms(self, level: Level) -> list[tuple[BVar, Key]]:
        """The atoms two rows of the summand `level` are apart in, for its duplicate,
        each with its key (§3.2)."""
        return self._walk.apart_atoms(len(level.sorts), level.factors)

    def reach(self, path: Path) -> Target:
        """The path's reach, its path condition alone, built the first time it is
        asked for (§5.3)."""
        found = self._reaches.get(path)
        if found is None:
            found = self._reaches[path] = Target(None, path_condition(path))
        return found

    def rows(self, branch: Branch) -> int:
        """The most rows of one bag the branch's outcome asks: `n + 1` for `‖t ∸ n‖`,
        and the rows its recipe records (§3.9, §6.2)."""
        recipe = self._walk.recipes[branch]
        return max([recipe.rows, *map(_asked, recipe.extra)])

    def depth(self, branch: Branch) -> int:
        """The binders of the branch's shortest context (§3.9)."""
        recipe = self._walk.recipes[branch]
        own = len(recipe.level.sorts) if recipe.level is not None else 0
        return binder_count(recipe.path) + own


def _binds_all(path: Path) -> bool:
    """Whether every binder of `path` is bound by one of its factors, so that its
    reach is a query the evaluator enumerates (`normalize.md` §4.3)."""
    sorts, found = flat(path)
    return all(any(binds(f, i) for f in found) for i in range(len(sorts)))


def prioritized(decisions: Decisions) -> list[Branch]:
    """The branches in the order `generate` takes them: positive outcomes first, then
    those whose outcome asks the fewest rows, then the shallowest context, then by the
    total order on terms (§3.9)."""
    return sorted(
        decisions.branches,
        key=lambda b: (
            b.outcome is not Outcome.POSITIVE,
            decisions.rows(b),
            decisions.depth(b),
            term_key(b.decision.site),
            b.outcome.value,
            tuple((0, term_key(p)) if isinstance(p, Term) else (1, p) for p in b.part),
        ),
    )


@per_term
def _asked(term: Term) -> int:
    """The most rows `term` asks of one bag: `n + 1` where it asks `t ∸ n` positive."""
    match term:
        case UMonus(right=Nat(value=n)):
            own = n + 1
        case _:
            own = 1
    return max([own, *map(_asked, term.children)])


@per_term
def _uncorrelated(term: Term) -> tuple[Term, ...]:
    """The bags of the aggregates and scalar subqueries in `term` that read no
    binder outside them, each once, in the order met: an uninterpreted aggregate's
    as an interpreted one's, as `scalars` counts them."""
    found = dict.fromkeys(b for b in _read_whole(term) if not dangling(b))
    for child in term.children:
        found.update(dict.fromkeys(_uncorrelated(child)))
    return tuple(found)


def _read_whole(term: Term) -> tuple[Term, ...]:
    """The bags `term` reads as a whole: an aggregate's, a scalar subquery's, and
    each bag argument of an uninterpreted function (§3.1)."""
    match term:
        case Aggregate(bag=bag) | Scalar(bag=bag):
            return (bag,)
        case UninterpretedFunc(args=args):
            return tuple(a for a in args if is_bag(a))
    return ()


# ---- the walk ------------------------------------------------------------------------


@dataclass(slots=True)
class _Position:
    """Where the branches being added are read by the run: a factor of a summand, with
    the bags and U terms read there, or a bag."""

    observed: dict[Branch, Observed] = field(default_factory=dict)
    bags: dict[Term, None] = field(default_factory=dict)
    bodies: dict[Term, None] = field(default_factory=dict)


class _Walk:
    """The branches found so far, one per decision term and outcome, the first
    decision's that states it, and the summands still to visit, shortest path first.
    A summand is visited once, along the first path that reaches it, which is a
    shortest one; so is every decision inside it (§3.1, §6.1)."""

    def __init__(self, facts: Facts) -> None:
        self.facts = facts
        self.recipes: dict[Branch, _Recipe] = {}
        self.summands: dict[Level, SummandPlan] = {}
        self.bags: dict[Term, dict[Branch, Observed]] = {}
        self.closed: dict[Branch, Term] = {}
        self._pending: list[tuple[int, int, Path, Level]] = []
        self._order = itertools.count()

    # ---- contexts ------------------------------------------------------------------

    def target(self, branch: Branch) -> Target:
        """The branch's context from its recipe (§6.1)."""
        return Target(branch, path_condition(self.full(branch)))

    def full(self, branch: Branch) -> Path:
        """The path of the branch's context: its decision's, with the level of its
        outcome's factors."""
        recipe = self.recipes[branch]
        extra = Level(recipe.level.sorts if recipe.level else (), recipe.extra)
        return (*recipe.path, extra) if recipe.extra or recipe.level else recipe.path

    def fixed(self, width: int, found: Sequence[Term]) -> set[int]:
        """The binders, below `width`, of the table atoms among the factors `found`
        whose every column of a key never NULL the factors equate with a value that
        reads no binder below `width`, or only those of atoms already fixed: the
        atoms a duplicate's two rows share (§3.2, §6.2)."""
        atoms: dict[int, tuple[str, ...]] = {}
        for f in found:
            match f:
                case Rel(table=table, arg=BVar(index=i)) if i < width:
                    atoms[i] = table
        least = equivalence((p for f in found for p in _equated(f)), repr)
        classes: dict[Term, list[Term]] = {}
        for t, r in least.items():
            classes.setdefault(r, []).append(t)
        fixed: set[int] = set()
        changed = True
        while changed:
            changed = False
            for i, table in atoms.items():
                if i in fixed:
                    continue
                if any(
                    all(_given(i, j, least, classes, width, fixed) for j in key)
                    for key in self.facts.keys(table)
                ):
                    fixed.add(i)
                    changed = True
        return fixed

    def apart(self, term: Term) -> Term:
        """Two rows of the U term `term` apart (§3.2): for each summand `Σ_x f(x)`,
        `Σ_x Σ_y f(x)·f(y)·Π_a [¬(k(x_a) ≡ k(y_a))]` over its table atoms `a` of a
        table with a key `k` never NULL that it does not fix, apart by that key alone;
        `f ∸ 1`, a row twice, for a summand with no such atom."""
        pairs: list[Term] = []
        for p in addends(term):
            sorts, body = sigmas(p)
            n = len(sorts)
            found = factors(body)
            rows = self.apart_atoms(n, found)
            if not rows:
                pairs.append(UMonus(p, Nat(1)))
                continue
            # The first row's binders outside the second's.
            first = [shift(f, n) for f in found]
            second = [shift(f, n, n) for f in found]
            differ = [
                Indicator(
                    Not3(NullSafeEQ(_key(BVar(x.index + n, x.sort), k), _key(x, k)))
                )
                for x, k in rows
            ]
            pairs.append(summand_term((*sorts, *sorts), [*first, *second, *differ]))
        return nary(UAdd, pairs) if pairs else Nat(0)

    def apart_atoms(self, n: int, found: Sequence[Term]) -> list[tuple[BVar, Key]]:
        """The table atoms among `found`, of a summand with `n` binders, that two rows
        of a duplicate are apart in, each with its key: those of a table with a key
        never NULL that the summand does not fix (§3.2)."""
        fixed = self.fixed(n, found)
        return [
            (f.arg, keys[0])
            for f in found
            if isinstance(f, Rel)
            and isinstance(f.arg, BVar)
            and f.arg.index < n
            and f.arg.index not in fixed
            and (keys := self.facts.keys(f.table))
        ]

    def productive(self, normal: Term) -> Branch | None:
        """The productive branch (§3.6): its context the first summand positive and
        the bag of every aggregate and scalar subquery that reads no binder of the
        query non-empty; covered where the query returns a row and those bags have
        rows. None for a query with no summand. An `EXISTS` is left to its own
        branches: its bag empty is how `NOT EXISTS` returns rows."""
        bag = normal
        while isinstance(bag, OrderBy | Limit):
            bag = bag.bag
        match bag:
            case Lam(param=param, body=body):
                summands = addends(body)
            case _:
                raise TypeError(f"not a bag in SPNF: {bag}")
        if not summands:
            return None
        binders, inner = sigmas(summands[0])
        level = Level((param, *binders), tuple(factors(inner)))
        read = tuple(Squash(Sigma(b)) for b in _uncorrelated(normal))
        path = (level, Level((), read)) if read else (level,)
        branch = Branch(Decision(Kind.QUERY, normal), Outcome.PRODUCTIVE)
        self.recipes[branch] = _Recipe(path, (), None, 1)
        self.closed[branch] = nary(UMul, [Squash(Sigma(normal)), *read])
        return branch

    # ---- branches ------------------------------------------------------------------

    def run(self) -> None:
        """Visit the pending summands, shortest path first, each once."""
        while self._pending:
            _, _, path, level = heapq.heappop(self._pending)
            if level not in self.summands:
                self.visit(path, level)

    def add(
        self,
        at: _Position | None,
        branch: Branch,
        path: Path,
        *extra: Term,
        level: Level | None = None,
        rows: int = 1,
    ) -> None:
        """The branch reached along `path`, its outcome the factors `extra`, under the
        binders of `level` when it has some, asking `rows` rows of one bag, as copies
        or as rows that differ; read by the run at `at`, at every position of its
        decision term, or, when `at` is None, stated on its own, its context its
        closed condition. A branch's context stays the first position's, the
        shortest (§3.1, §3.5)."""
        if branch not in self.recipes:
            self.recipes[branch] = _Recipe(path, extra, level, rows)
            if at is None:
                self.closed[branch] = path_condition(path)
        if at is None:
            return
        product = nary(UMul, list(extra))
        local = product if level is None else Squash(summand_term(level.sorts, extra))
        at.observed.setdefault(branch, Observed(branch, local))

    def bag(self, bag: Term, path: Path) -> None:
        """The decisions of a bag reached along `path`: its summands, the window of
        a LIMIT, and the ties of an order under none (§3.2, §3.7)."""
        at = _Position(self.bags.setdefault(bag, {}))
        match bag:
            case Lam(param=param, body=body):
                if isinstance(body, Squash):
                    self.groups(at, bag, path)
                self.body(body, path, (param,))
            case OrderBy(bag=inner):
                self.tie(at, bag, path)
                self.bag(inner, path)
            case Limit(bag=OrderBy(bag=inner)):
                # Under a LIMIT, an order's outcomes are more rows than it shows and
                # a tie at its boundary; a tie elsewhere changes nothing it shows
                # (§3.7).
                self.beyond(at, bag, path)
                self.boundary(at, bag, path)
                self.bag(inner, path)
            case Limit(bag=inner):
                self.beyond(at, bag, path)
                self.bag(inner, path)
            case _:
                raise TypeError(f"not a bag in SPNF: {bag}")

    def body(self, body: Term, path: Path, params: tuple[Sort, ...] = ()) -> None:
        """The decisions of the summands of a U term in the context of `path`, whose
        last level no longer holds the factor that read it; `params` bind before each
        summand's own binders, as a `λ`'s parameter does."""
        for p in addends(body):
            binders, inner = sigmas(p)
            self.summand(path, (*params, *binders), factors(inner))

    def summand(self, path: Path, sorts: tuple[Sort, ...], found: Sequence[Term]):
        """A summand `Σ_x f₁·…·fₖ` reached along `path`, to visit."""
        level = Level(sorts, tuple(found))
        width = binder_count(path) + len(sorts)
        heapq.heappush(self._pending, (width, next(self._order), path, level))

    def visit(self, path: Path, level: Level) -> None:
        """A summand, positive, its joins, and the decisions of its factors; its plan
        for the run (§4.2)."""
        here = (*path, level)
        positive = Branch(
            Decision(Kind.SUMMAND, summand_term(level.sorts, level.factors)),
            Outcome.POSITIVE,
        )
        self.add(_Position(), positive, here)
        sorts, every = flat(here)
        wide, found_factors = flattened(sorts, every)
        lift = len(wide) - len(sorts)
        shown = self.facts.shown_by(nary(UMul, found_factors))
        found = Here(here, edges(here), shown, tuple(found_factors), lift)
        self.joins(found)
        width = binder_count(here)
        plans: list[FactorPlan] = []
        for f in level.factors:
            kept = tuple(g for g in level.factors if g is not f)
            rest = (*path, Level(level.sorts, kept))
            tolerated = _tolerated(f, found, width)
            at = _Position()
            self.factor(at, f, found, rest if tolerated else here, rest, width)
            plans.append(
                FactorPlan(
                    f,
                    tolerated,
                    tuple(at.observed.values()),
                    tuple(at.bags),
                    tuple(at.bodies),
                )
            )
        self.summands[level] = SummandPlan(
            positive,
            tuple(plans),
            frozenset(p.factor for p in plans if p.tolerated),
        )

    def nullable(self, atom: Term, factor: Term, here: Here) -> bool:
        """Whether `atom`, of the condition `factor`, can be NULL where the other
        factors of the path are positive (§3.3)."""
        lifted = resolved(shift(atom, here.lift), here.factors)
        return not self.facts.not_null_beside(
            lifted, here.shown, shift(factor, here.lift)
        )

    def joins(self, here: Here) -> None:
        """For each atom of each join edge of the summand, a row of either side
        unmatched on it, only the inner one for a correlation, and a pair on which it
        is UNKNOWN when it can be NULL, each stated on its own (§3.4)."""
        if not here.edges:
            return
        opened = Opened(here.path)
        for edge in here.edges:
            decision = Decision(Kind.JOIN, Indicator(nary(And3, edge.atoms)))
            for atom in edge.atoms:
                rows = [(edge.inner, 0)]
                if not edge.correlated(here.path):
                    rows.append((edge.other, 1))
                for row, side in rows:
                    path = opened.unmatched(edge, row, atom)
                    unmatched = Branch(decision, Outcome.UNMATCHED, (atom, side))
                    self.add(None, unmatched, path)
                if self.nullable(atom, Indicator(atom), here):
                    unknown = Branch(decision, Outcome.UNKNOWN, (atom,))
                    self.add(None, unknown, opened.unknown(edge, atom))

    def factor(
        self, at: _Position, f: Term, here: Here, inside: Path, rest: Path, width: int
    ) -> None:
        """The decisions of the factor `f` of the summand at the end of `here`;
        `rest` is the path without `f`, for the outcomes that replace it, and
        `inside` the path of the decisions inside it: `rest` where the run lets `f`
        fail, else with `f` (§3.5, §4.2)."""
        match f:
            case Indicator(cond=cond):
                if _positions(f, here.path[-1].factors, width):
                    return
                if not any(bound_value(f, i) is not None for i in range(width)):
                    decision = Decision(Kind.CONDITION, f)
                    self.atoms(at, decision, cond, f, here, rest, in_place=True)
                self.scalars(at, cond, f, here, inside)
            case Squash(arg=arg):
                squash = Decision(Kind.SQUASH, f)
                self.add(at, Branch(squash, Outcome.ONE), rest, *_one(arg))
                self.add(
                    at, Branch(squash, Outcome.DUPLICATE), rest, Squash(self.apart(arg))
                )
                self.body_at(at, arg, rest)
            case UNot(arg=arg):
                negation = Branch(Decision(Kind.NEGATION, f), Outcome.NONEMPTY)
                self.add(at, negation, rest, Squash(arg))
                self.body_at(at, arg, rest)
            case UMonus(left=left, right=right) | UMin(left=left, right=right):
                difference = Decision(Kind.DIFFERENCE, f)
                self.add(
                    at,
                    Branch(difference, Outcome.GREATER),
                    rest,
                    Squash(UMonus(left, right)),
                    rows=2,
                )
                self.add(
                    at,
                    Branch(difference, Outcome.EQUAL),
                    rest,
                    Squash(left),
                    Squash(right),
                    UNot(UMonus(left, right)),
                    UNot(UMonus(right, left)),
                )
                self.add(
                    at,
                    Branch(difference, Outcome.LESS),
                    rest,
                    Squash(UMonus(right, left)),
                    rows=2,
                )
                self.body_at(at, left, rest)
                self.body_at(at, right, rest)
            case Rel() | Nat():
                return
            case App() | Sigma() | UAdd() | UMul():
                # A generator or a product decides nothing itself; its bags are read
                # at their own position.
                self.scalars(at, f, f, here, inside)
            case _:
                raise TypeError(f"not a factor of a summand in SPNF: {f}")

    def body_at(self, at: _Position, body: Term, path: Path) -> None:
        """The summands of the U term `body`, read by the run at `at`."""
        at.bodies[body] = None
        self.body(body, path)

    def atoms(
        self,
        at: _Position,
        decision: Decision,
        cond: Term,
        f: Term,
        here: Here,
        path: Path,
        in_place: bool,
    ) -> None:
        """Each atom of the condition `cond`, TRUE, FALSE and UNKNOWN where it decides
        it, UNKNOWN only where the atom can be NULL, and a side compared with a
        constant at its thresholds, each added along `path` (§3.3). `cond` is the
        factor `f` of the summand `here` (`in_place`), whose outcomes replace it, or a
        value inside it. In place, a join atom has none here (§3.4), and an outcome
        that makes `f` TRUE where no OR is above the atom is the positive branch."""
        for atom, context, negated, disjunct in _decides(cond, (), False, False):
            if _orders(atom) or (in_place and here.joined(atom)):
                continue
            for outcome, value, holds in (
                (Outcome.TRUE, True, Indicator(atom)),
                (Outcome.FALSE, False, Indicator(Not3(atom))),
                (Outcome.UNKNOWN, None, Indicator(IsNull(atom))),
            ):
                if value is None and not self.nullable(atom, f, here):
                    continue
                positive = value is not None and value is not negated and not disjunct
                if in_place and positive:
                    continue
                branch = Branch(decision, outcome, (atom,))
                self.add(at, branch, path, *context, holds)
            if isinstance(atom, Compare3):
                for side, other in ((atom.left, atom.right), (atom.right, atom.left)):
                    self.thresholds(at, decision, side, other, path, context)

    def scalars(self, at: _Position, term: Term, f: Term, here: Here, path: Path):
        """The decisions inside `term`, the factor `f` of the summand `here` or a
        scalar of it, each subterm by its class (§3.1), along `path`: a condition
        that is a value (§3.3), `CASE` arms, the sizes of the bags it reads; then
        those bags' own decisions. None inside a device that orders rows."""
        for t, value in _parts(term):
            match t:
                case Compare3() | IsNull() | NullSafeEQ() | Like() | Exists():
                    if value:
                        decision = Decision(Kind.CONDITION, t)
                        self.atoms(at, decision, t, f, here, path, in_place=False)
                case And3() | Or3() | Not3():
                    if value:
                        decision = Decision(Kind.CONDITION, t)
                        self.atoms(at, decision, t, f, here, path, in_place=False)
                case UninterpretedFunc(args=args):
                    if value and t.sort == BOOL:
                        decision = Decision(Kind.CONDITION, t)
                        self.atoms(at, decision, t, f, here, path, in_place=False)
                    for a in args:
                        if is_bag(a):
                            aggregate = Decision(Kind.AGGREGATE, t)
                            self.sizes(at, aggregate, a, path, two=True, part=(a,))
                case Case(branches=arms):
                    self.arms(at, Decision(Kind.CASE, t), [c for c, _ in arms], path)
                case Aggregate(bag=bag):
                    self.sizes(at, Decision(Kind.AGGREGATE, t), bag, path, two=True)
                case Scalar(bag=bag):
                    self.sizes(at, Decision(Kind.SCALAR, t), bag, path, two=False)
                case (
                    Const()
                    | Null()
                    | BVar()
                    | Attr()
                    | Tuple()
                    | Now()
                    | Arithmetic()
                    | Neg()
                    | Rounding()
                    | Cast()
                    | TryCast()
                    | Format()
                    | Substr()
                    | NumericPrefix()
                    | ReadMoment()
                    | DateAdd()
                    | DateDiff()
                    | DateTrunc()
                    | Extract()
                ):
                    pass  # computes a value and decides nothing
                case (
                    Indicator()
                    | Rel()
                    | Nat()
                    | Sigma()
                    | UAdd()
                    | UMul()
                    | App()
                    | Squash()
                    | UNot()
                    | UMonus()
                    | UMin()
                ):
                    pass  # a U term inside a factor: its bags are read below
                case _:
                    raise TypeError(f"the walk has no rule for {type(t).__name__}")
        for bag in _bags(term):
            at.bags[bag] = None
            self.bag(bag, path)

    def arms(
        self, at: _Position, decision: Decision, conditions: Sequence[Term], here: Path
    ) -> None:
        """Each arm of a `CASE` taken: its condition TRUE and no earlier one; and its
        default: none TRUE."""
        not_true = [Indicator(Or3((Not3(c), IsNull(c)))) for c in conditions]
        for i, c in enumerate(conditions):
            branch = Branch(decision, Outcome.ARM, (i,))
            self.add(at, branch, here, *not_true[:i], Indicator(c))
        default = Branch(decision, Outcome.ARM, (len(conditions),))
        self.add(at, default, here, *not_true)

    def thresholds(
        self,
        at: _Position,
        decision: Decision,
        side: Term,
        other: Term,
        rest: Path,
        others: tuple[Term, ...],
    ) -> None:
        """A side of a comparison with a constant `c` equal to `c` and to its
        neighbours, in place of the comparison; a count `c` there needs `c + 1` rows
        of its bag, which the context finds as for any count it compares (§3.3,
        §6.2)."""
        if not isinstance(other, Const):
            return
        for v in (other.value, *neighbours(other.value)):
            near = fitted(v, other.sort)
            if near is None:
                continue
            equal = EQ3(side, Const(near, other.sort))
            branch = Branch(decision, Outcome.THRESHOLD, (equal,))
            self.add(at, branch, rest, *others, Indicator(equal))

    def sizes(
        self,
        at: _Position,
        decision: Decision,
        bag: Term,
        here: Path,
        two: bool,
        part: Part = (),
    ) -> None:
        """A bag read as a whole with no row, one row, and, for an aggregate, two; an
        aggregate of a value also with two rows of equal values, and with a NULL
        value where its bag can give one (`_gives_null`; §3.2, §3.3)."""
        total = Sigma(bag)
        self.add(at, Branch(decision, Outcome.EMPTY, part), here, UNot(total))
        self.add(at, Branch(decision, Outcome.ONE, part), here, *_one(total))
        if not two:
            return
        self.add(
            at,
            Branch(decision, Outcome.TWO, part),
            here,
            _two(total),
            rows=2,
        )
        match bag:
            case Lam(param=ScalarSort() as sort, body=body):
                equal = Squash(Sigma(Lam(sort, self.apart(body))))
                self.add(at, Branch(decision, Outcome.DUPLICATE, part), here, equal)
                if self._gives_null(body):
                    null = Indicator(IsNull(BVar(0, sort)))
                    some = Squash(Sigma(Lam(sort, nary(UMul, [body, null]))))
                    self.add(at, Branch(decision, Outcome.NULL, part), here, some)

    def _gives_null(self, body: Term) -> bool:
        """Whether some summand of a bag body of values `λv. …` can give `v` NULL:
        one that does not filter NULLs out with `[NOT v IS NULL]`, nor defines `v`
        by a value its own factors show never NULL, such as a `NOT NULL` column
        (§3.2)."""
        for p in addends(body):
            binders, inner = sigmas(p)
            found = factors(inner)
            v = len(binders)
            if any(_not_null_filter(f, v) for f in found):
                continue
            values = [value for f in found if (value := bound_value(f, v)) is not None]
            if values and self.facts.establish(NotNull(values[0], tuple(found))):
                continue
            return True
        return False

    def groups(self, at: _Position, bag: Lam, path: Path) -> None:
        """The rows of a bag `λt. ‖B(t)‖`, the output of DISTINCT or GROUP BY: one
        group, and two groups or more (§3.2)."""
        decision = Decision(Kind.GROUPS, bag)
        total = Sigma(bag)
        self.add(at, Branch(decision, Outcome.ONE), path, *_one(total))
        self.add(at, Branch(decision, Outcome.TWO), path, _two(total), rows=2)

    def tie(self, at: _Position, order: OrderBy, path: Path) -> None:
        """Two different rows of an ordered bag that tie on every key."""
        level, first, second, apart = _two_rows(order.bag)
        keys = [shift(k.key, 2) for k in order.keys]
        self.add(
            at,
            Branch(Decision(Kind.ORDER, order), Outcome.TIE),
            path,
            *apart,
            *(Indicator(NullSafeEQ(_at(k, first), _at(k, second))) for k in keys),
            level=level,
            rows=2,
        )

    def boundary(self, at: _Position, window: Limit, path: Path) -> None:
        """Two different rows of an ordered bag under a `LIMIT` with constant count
        and offset, tied on every key, the last it shows and the first it hides: of
        the `k = count + offset` rows it shows, fewer than `k` sort before them, and
        more than `k` before them or with them; none where every visible column is a
        key, as two rows tied on every key then show as one (§3.7)."""
        match window:
            case Limit(
                bag=OrderBy() as order,
                count=Const(value=int(count)),
                offset=Const(value=int(offset)),
            ) if count + offset > 0 and not _keys_show_all(order):
                k = count + offset
            case _:
                return
        level, first, second, apart = _two_rows(order.bag)
        tied = [
            Indicator(
                NullSafeEQ(_at(shift(s.key, 2), first), _at(shift(s.key, 2), second))
            )
            for s in order.keys
        ]
        row = _row_sort(order.bag)
        # Under the λ of a count, `z` its row and `x` the first of the two.
        z, x = BVar(0, row), BVar(2, row)

        def keyed(a: Term, b: Term) -> list[tuple[Term, Term, bool, bool]]:
            return [
                (
                    _at(shift(s.key, 3), a),
                    _at(shift(s.key, 3), b),
                    isinstance(s, Desc),
                    s.nulls_first,
                )
                for s in order.keys
            ]

        def rows(cond: Term) -> Term:
            body = nary(UMul, [apply(shift(order.bag, 3), z), Indicator(cond)])
            return Sigma(Lam(row, body))

        ahead = rows(before(keyed(z, x)))
        fewer = UNot(ahead) if k == 1 else UNot(UMonus(ahead, Nat(k - 1)))
        more = Squash(UMonus(rows(Not3(before(keyed(x, z)))), Nat(k)))
        self.add(
            at,
            Branch(Decision(Kind.LIMIT, window), Outcome.TIE),
            path,
            *apart,
            *tied,
            fewer,
            more,
            level=level,
            rows=2,
        )

    def beyond(self, at: _Position, window: Limit, path: Path) -> None:
        """More rows than a `LIMIT` with constant count and offset shows, two of them
        different rows of the bag it shows, in SPNF like every bag the walk reads:
        `count + offset + 1` copies and two groups that differ, or, for a bag of
        groups `λt. ‖B(t)‖`, whose copies are one group, `count + offset + 1` groups
        that differ (§3.7, §6.2)."""
        match window.count, window.offset:
            case Const(value=int(count)), Const(value=int(offset)):
                pass
            case _:
                return
        level, _, _, apart = _two_rows(spnf(unordered(window.bag), self.facts))
        more = Squash(UMonus(Sigma(window.bag), Nat(count + offset)))
        self.add(
            at,
            Branch(Decision(Kind.LIMIT, window), Outcome.BEYOND),
            path,
            *apart,
            shift(more, 2),
            level=level,
            rows=count + offset + 1,
        )


def _tolerated(f: Term, here: Here, width: int) -> bool:
    """Whether the run's join lets the factor `f` of the summand `here` fail, to
    reach the outcomes that make it 0 (§4.2): a condition that is no side of a copy
    range and no join atom, and `‖B‖`, `UNot(B)`, `∸` and `min`. A factor that binds
    a variable gives it its values and does not fail, but `∸` and `min`, which bind
    from the rows of both sides (`Evaluator.near`)."""
    if any(binds(f, i) for i in range(width)):
        return isinstance(f, UMonus | UMin)
    match f:
        case Indicator(cond=cond):
            return not (
                _positions(f, here.path[-1].factors, width) or here.joined(cond)
            )
        case Squash() | UNot() | UMonus() | UMin():
            return True
    return False


@dataclass(frozen=True, slots=True)
class Here:
    """A summand being visited: its path, its join edges, and, with the path's
    squashes flattened (`flattened`), the scalars never NULL where its factors are
    positive, its factors, and the binders flattening adds inside the summand's
    own, `lift`, past which a term of the summand is read there."""

    path: Path
    edges: list[Edge]
    shown: Mapping[Term, frozenset[Term]]
    factors: tuple[Term, ...]
    lift: int

    def joined(self, atom: Term) -> bool:
        """Whether `atom` is a join atom of the summand (§3.4)."""
        return any(atom in edge.atoms for edge in self.edges)


def _equated(f: Term) -> list[tuple[Term, Term]]:
    """The pairs of scalars the condition `[a = b]` or `[a ≡ b]` equates."""
    match f:
        case Indicator(cond=EQ3(left=a, right=b) | NullSafeEQ(left=a, right=b)):
            return column_pairs(a, b)
    return []


def _given(
    i: int,
    j: int,
    least: Mapping[Term, Term],
    classes: Mapping[Term, Sequence[Term]],
    width: int,
    fixed: set[int],
) -> bool:
    """Whether column `j` of binder `i` is equated with a value that reads no binder
    below `width` but those in `fixed`: `least` gives each equated term its class,
    `classes` each class its members."""
    for t, r in least.items():
        match t:
            case Attr(row=BVar(index=k), index=c) if k == i and c == j:
                return any(
                    all(d >= width or d in fixed for d in dangling(other))
                    for other in classes[r]
                )
    return False


def _not_null_filter(f: Term, v: int) -> bool:
    """Whether `f` is `[NOT v IS NULL]` for `v = BVar(v)`."""
    match f:
        case Indicator(cond=Not3(arg=IsNull(arg=BVar(index=i)))):
            return i == v
    return False


def _decides(
    cond: Term, context: tuple[Term, ...], negated: bool, disjunct: bool
) -> Iterator[tuple[Term, tuple[Term, ...], bool, bool]]:
    """The atoms of the condition `cond`, each with the factors under which it decides
    it, the other arguments of an `And3` above it TRUE and of an `Or3` FALSE, whether
    an odd number of `Not3` is above it, and whether an `Or3` is (§3.3)."""
    match cond:
        case And3(args=args) | Or3(args=args):
            either = isinstance(cond, Or3)
            for a in args:
                siblings = tuple(
                    Indicator(Not3(b) if either else b) for b in args if b is not a
                )
                yield from _decides(
                    a, (*context, *siblings), negated, disjunct or either
                )
        case Not3(arg=arg):
            yield from _decides(arg, context, not negated, disjunct)
        case _:
            yield cond, context, negated, disjunct


def _positions(f: Term, found: Sequence[Term], width: int) -> bool:
    """Whether the factor `f`, among a summand's factors `found`, is one side of a
    copy range `[lo ≤ c]·[c ≤ hi]` that gives one of the `width` variables around it
    the positions of a row's copies (design/uexpr.md §5.3): a device of the
    translation, not a decision of the query (§3.1)."""
    for i in range(width):
        found_range = copy_range(found, i)
        if found_range is not None and any(g is f for g in found_range[2]):
            return True
    return False


@per_term
def _orders(term: Term) -> bool:
    """Whether `term` reads the tie-breaker `≺τ`: the order a window function or a
    `LIMIT` puts on rows, a device of the translation, not a decision of the query
    (§3.1)."""
    return isinstance(term, TieBreak) or any(_orders(c) for c in term.children)


def _one(t: Term) -> tuple[Term, Term]:
    """That the count `t` is one: `‖t‖` and `¬(t ∸ 1)`."""
    return Squash(t), UNot(UMonus(t, Nat(1)))


def _two(t: Term) -> Term:
    """That the count `t` is two or more: `‖t ∸ 1‖`."""
    return Squash(UMonus(t, Nat(1)))


def _two_rows(bag: Term) -> tuple[Level, Term, Term, tuple[Term, ...]]:
    """Two different rows of `bag`: the level that binds them, the first and the
    second, and the factors that each is a row of `bag` and that they differ."""
    row = _row_sort(bag)
    shifted = shift(bag, 2)
    first, second = BVar(1, row), BVar(0, row)
    apart = (
        App(shifted, first),
        App(shifted, second),
        Indicator(Not3(NullSafeEQ(first, second))),
    )
    return Level((row, row), ()), first, second, apart


def _key(row: BVar, key: tuple[int, ...]) -> Term:
    """The columns `key` of `row`: the one column, or a tuple of them."""
    cells = [Attr(row, j) for j in key]
    return cells[0] if len(cells) == 1 else Tuple(tuple(cells))


def _row_sort(bag: Term) -> Sort:
    """The sort of the rows of a bag."""
    match bag.sort:
        case FnSort(param=param):
            return param
    raise TypeError(f"not a bag: {bag}")


def _keys_show_all(order: OrderBy) -> bool:
    """Whether every visible column of `order`'s rows is one of its keys, `λw. w.j`
    (§3.7)."""
    row = _row_sort(order.bag)
    keys = {s.key for s in order.keys}
    return all(Lam(row, Attr(BVar(0, row), j)) in keys for j in range(order.visible))


def _at(key: Term, row: Term) -> Term:
    """A sort key `λw. k(w)` at `row`."""
    match key:
        case Lam():
            return instantiate(key, row)
    raise TypeError(f"not a sort key: {key}")


def _inside(term: Term) -> Iterator[Term]:
    """The subterms of `term` reached without entering a bag, a binder, or a device
    that orders rows."""
    seen: set[Term] = set()
    pending = [term]
    while pending:
        t = pending.pop()
        if t in seen:
            continue
        seen.add(t)
        yield t
        if not (isinstance(t, Lam) or is_bag(t) or _orders(t)):
            pending.extend(t.children)


def _parts(term: Term) -> Iterator[tuple[Term, bool]]:
    """The subterms of `term`, each with whether it stands as a value: not `term`
    itself, a factor's condition or definition, not under an `And3`, `Or3` or
    `Not3`, and not the condition of a `CASE` arm, whose arms are its branches.
    Reached without entering a bag, a binder or a device that orders rows (§3.1,
    §3.3)."""
    seen: set[tuple[Term, bool]] = set()
    pending = [(term, False)]
    while pending:
        t, value = pending.pop()
        if (t, value) in seen or isinstance(t, Lam) or is_bag(t) or _orders(t):
            continue
        seen.add((t, value))
        yield t, value
        match t:
            case And3() | Or3() | Not3():
                pending.extend((c, False) for c in t.children)
            case Case(branches=arms, default=default):
                pending.extend((c, False) for c, _ in arms)
                pending.extend((v, True) for _, v in arms)
                pending.append((default, True))
            case _:
                pending.extend((c, True) for c in t.children)


def _bags(term: Term) -> Iterator[Term]:
    """The bags `term` reads, reached without entering a bag or a binder; none that
    orders rows."""
    for t in _inside(term):
        if is_bag(t) and not _orders(t):
            yield t
