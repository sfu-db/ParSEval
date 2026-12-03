"""`feasibility`: whether a target is infeasible, decided once before its first
proposal on the cardinality abstraction of its context (design/generate.md §6.6) in the
proving encoding (§7.5). The context, normalized, is a formula over witness rows,
counts and the values of aggregates: a positive sum gives its binders witness rows,
each with its table's membership; every other bag read as a number is a count, an
uninterpreted function of the cells it reads; and lemmas that hold on every database
relate them. Every database of the schema that covers the target gives a model, so
an unsatisfiable abstraction is the only proof that a target is infeasible (§1,
§3.8); a satisfiable or undecided one proves nothing."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from itertools import combinations, permutations, product
from typing import Generic

from parseval.generate.decisions.context import read_context
from parseval.ir.binding import apply, dangling, fresh, instantiate, replaced
from parseval.ir.facts import Facts
from parseval.ir.sorts import (
    DecimalSort,
    FnSort,
    IntSort,
    ScalarSort,
    Sort,
    StringSort,
    TupleSort,
)
from parseval.ir.specs import Table
from parseval.ir.structure import (
    bound_value,
    column_pairs,
    factors,
    hole,
    nary,
    sigmas,
    summand_term,
    zero_one,
)
from parseval.ir.terms import (
    EQ3,
    App,
    Arithmetic,
    Attr,
    Avg,
    BVar,
    Cast,
    Const,
    Count,
    Div,
    Exists,
    FVar,
    Indicator,
    IsNull,
    Lam,
    Like,
    Limit,
    Max,
    Min,
    Mod,
    Mul,
    Nat,
    Neg,
    Not3,
    Null,
    NullSafeEQ,
    OrderBy,
    Rel,
    Scalar,
    Sigma,
    Squash,
    Sum,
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
)
from parseval.ir.terms.base import per_term
from parseval.normalize.strategy import Rewriter
from parseval.solver import (
    Core,
    Invalid,
    Kind,
    ProvingEncoder,
    Solver,
    Solvers,
    Undecided,
    Valid,
)
from parseval.solver.encode import ORDERS, Pair, kind, unify
from parseval.solver.interface import T


class Feasibility:
    """The feasibility checks of one generation (§6.6): one rewriter, so a term the
    targets share, a count many contexts read, is normalized once, and each
    context's answer, kept by its term. One generation's state."""

    def __init__(self, facts: Facts, solvers: Solvers) -> None:
        self.facts = facts
        self.solvers = solvers
        self._rewriter = Rewriter(facts)
        self._answers: dict[Term, bool] = {}

    def infeasible(self, condition: Term) -> bool:
        """Whether the cardinality abstraction of the target's context `condition`, a
        closed `‖Σ_x Π f‖`, is unsatisfiable: then no database of the schema covers
        the target. The context is read as the run reads it (`_normal`); one with a
        factor that normalizes to `0` is infeasible without the solver."""
        found = self._answers.get(condition)
        if found is None:
            found = self._answers[condition] = self._decided(condition)
        return found

    def _decided(self, condition: Term) -> bool:
        """The abstraction solved without the sub-sum lemmas, then, while a model
        breaks pairs of counts not yet asked, with the lemmas of those pairs that hold
        (`_Abstraction.sub_sum`); unsatisfiable at any point, infeasible (§6.6)."""
        normal = _normal(condition, self._rewriter.run)
        if normal is None:
            return True
        solver = self.solvers()
        abstraction = _Abstraction(solver, self.facts, self._rewriter.run)
        hypotheses = [abstraction.positive(normal, _Mode.HELD), *abstraction.lemmas()]
        pairs = abstraction.pairs()
        false = solver.literal(False, Kind.BOOL)
        while True:
            match solver.model(hypotheses, false):
                case Valid():
                    return True
                case Core() | Undecided():
                    return False
                case dict() as values:
                    broken = [p for p in pairs if _breaks(p, values)]
                    pairs = [p for p in pairs if p not in broken]
                    stated = len(abstraction.stated)
                    added = [
                        lemma
                        for wider, narrower in broken
                        if (lemma := abstraction.sub_sum(wider, narrower)) is not None
                    ]
                    if not added:
                        return False
                    hypotheses.extend([*added, *abstraction.stated[stated:]])


def _breaks(pair: tuple[_Count[T], _Count[T]], values: Mapping[str, object]) -> bool:
    """Whether a model's `values` break the sub-sum lemma `narrower ≤ wider` of
    `pair`; a count the model leaves out may break it."""
    wider, narrower = pair
    a, b = values.get(wider.name), values.get(narrower.name)
    if not isinstance(a, int) or not isinstance(b, int):
        return True
    return b > a


def _normal(condition: Term, normal: Callable[[Term], Term]) -> Term | None:
    """The context as the run reads it (`read_context`), each factor of its summand
    normalized by `spnf` (`normal`); None where one is `0`. The product is not normalized as a
    whole: SPNF distributes it over the sums its squashes hold, `3⁴` summands for
    four unions of three arms, which the abstraction reads as disjunctions; its
    definitions are equalities the encoding states (§6.6)."""
    match read_context(condition):
        case Squash(arg=arg):
            sorts, body = sigmas(arg)
        case other:
            raise TypeError(f"not a path condition: {other}")
    found = [normal(f) for f in factors(body)]
    if Nat(0) in found:
        return None
    return Squash(summand_term(sorts, found))


# ---- the encoding ---------------------------------------------------------------------


class _Encoder(ProvingEncoder[T]):
    """The proving encoding (§7.5) as the abstraction reads it: a scalar that reads a
    bag is the abstraction's, `bags`; a product of two unknowns and a division or a
    remainder by an unknown are uninterpreted, which keeps the check in linear
    arithmetic, and so are an order between texts and a `LIKE`, which keeps it out of
    the string theory (§6.6); and the counts and unknowns of the abstraction are
    functions named by a term."""

    def __init__(self, solver: Solver[T], bags: Callable[[Term], Pair[T]]) -> None:
        super().__init__(solver)
        self._bags = bags
        self._names: dict[Term, str] = {}

    def scalar(self, term: Term) -> Pair[T]:
        """The scalar `term` as a pair; one that reads a bag by `bags`."""
        if hole(term):
            return self._bags(term)
        return super().scalar(term)

    def arithmetic(self, term: Term, left: Term, right: Term) -> Pair[T]:
        """`+` and `-` as the shared encoding states them, and `*`, `/` and `%` where
        they stay linear: a product with a fixed operand, a division or a remainder by
        a fixed divisor (`_fixed`); else an uninterpreted function."""
        match term:
            case Mul() if not (_fixed(left) or _fixed(right)):
                return self.other(term)
            case Div() | Mod() if not _fixed(right):
                return self.other(term)
        return super().arithmetic(term, left, right)

    def compare(self, term: Term, left: Term, right: Term) -> Pair[T]:
        """A comparison as the proving encoding states it, but an order between texts,
        which is uninterpreted: text enters the abstraction by equality alone."""
        if isinstance(left.sort, StringSort) and type(term) in ORDERS:
            return self.uninterpreted(term)
        return super().compare(term, left, right)

    def other(self, term: Term) -> Pair[T]:
        """An operator the shared encoding does not state, as the proving policy
        states it, but `LIKE`, which is uninterpreted like the other text tests."""
        if isinstance(term, Like):
            return self.uninterpreted(term)
        return super().other(term)

    def unknown(self, key: Term, args: Sequence[Pair[T]], k: Kind) -> Pair[T]:
        """The uninterpreted function `key` names at `args`, of kind `k`: whether it
        is NULL, and its value, each a function of the arguments canonical at NULL."""
        name = self.function(key)
        points = [c for p in args for c in self.canonical(p)]
        params = [c for p in args for c in (Kind.BOOL, p.kind)]
        s = self.solver
        return Pair(
            s.apply(f"{name}?", params, Kind.BOOL, points),
            s.apply(name, params, k, points),
            k,
        )

    def function(self, key: Term) -> str:
        """The name of the uninterpreted function `key` names, one per key."""
        found = self._names.get(key)
        if found is None:
            found = self._names[key] = f"f{len(self._names)}"
        return found


@per_term
def _fixed(term: Term) -> bool:
    """Whether `term` is a constant, or exact arithmetic and casts of constants: an
    operand that keeps a product or a division linear."""
    match term:
        case Const() | Null():
            return True
        case Neg() | Arithmetic() | Cast() | TryCast():
            return all(_fixed(c) for c in term.children)
    return False


# ---- the abstraction ------------------------------------------------------------------


class _Mode(Enum):
    """Where a U term is asked positive: in the context's own product, its sums
    witnessed and its conditions held (the `H` of the sub-sum lemma); beneath a
    disjunction, witnessed; in a lemma, every sum by its count, no witness made."""

    HELD = "held"
    WITNESSED = "witnessed"
    COUNTED = "counted"


@dataclass(frozen=True, slots=True)
class _Count(Generic[T]):
    """A count the formula holds: its sum, normal, over the cells it reads, its
    value, and the name of the variable that holds it, which a model gives."""

    sum: Term
    value: T
    name: str


class _Abstraction(Generic[T]):
    """The cardinality abstraction of one context (§6.6): the witness rows and their
    tables, the counts and bags the formula reads, the conditions it holds, and what
    holds of every count and aggregate. One check's state."""

    def __init__(
        self, solver: Solver[T], facts: Facts, normal: Callable[[Term], Term]
    ) -> None:
        self.solver = solver
        self.facts = facts
        self.normal = normal
        self.encoder = _Encoder(solver, self._read)
        # Facts of every count and aggregate made, on every database.
        self.stated: list[T] = []
        # The context's own conditions, each with the cells it reads.
        self.held: list[tuple[frozenset[Term], T]] = []
        self.rows: list[FVar] = []
        # The rows of each witness binding, one per positive sum.
        self.bindings: list[tuple[FVar, ...]] = []
        self.tables: dict[FVar, tuple[str, ...]] = {}
        self.counts: list[_Count[T]] = []
        self.bags: dict[tuple[Term, tuple[Term, ...]], Term] = {}
        self.scalars: list[Scalar] = []
        # Whether what is read now is the formula's, which the lemmas are of.
        self._formula = True
        self._numbers: dict[Term, T] = {}
        self._positive: dict[tuple[Term, _Mode], T] = {}
        self._reads: dict[Term, Pair[T]] = {}
        self._zero = solver.literal(0, Kind.INT)
        self._one = solver.literal(1, Kind.INT)

    # ---- positive ----------------------------------------------------------------

    def positive(self, u: Term, mode: _Mode) -> T:
        """That the U term `u` is positive, once per term and mode: a term read at
        several places is one existential, witnessed once (§6.6)."""
        found = self._positive.get((u, mode))
        if found is None:
            found = self._positive[(u, mode)] = self._positive_at(u, mode)
        return found

    def _positive_at(self, u: Term, mode: _Mode) -> T:
        """That the U term `u` is positive: a sum by a witness binding of its own
        binders, the Skolemization of the existential it states, outside a lemma; the
        U operators as arithmetic on counts (§6.6)."""
        s = self.solver
        match u:
            case Nat(value=n):
                return s.literal(n >= 1, Kind.BOOL)
            case Indicator():
                found = self.encoder.factor(u)
                if mode is _Mode.HELD:
                    self.held.append((frozenset(_abstracted(u)[1]), found))
                return found
            case Rel(table=table, arg=arg):
                if isinstance(arg, FVar) and arg in self.rows:
                    self.tables.setdefault(arg, table)
                return s.le(self._one, self.number(u))
            case Squash(arg=arg):
                return self.positive(arg, mode)
            case UNot(arg=arg):
                return s.eq(self.number(arg), self._zero)
            case UMonus(left=left, right=right):
                past = s.le(s.add(self.number(right), self._one), self.number(left))
                if mode is _Mode.COUNTED:
                    return past
                return s.and_([self.positive(left, mode), past])
            case UMin(left=left, right=right):
                return s.and_([self.positive(left, mode), self.positive(right, mode)])
            case UMul(args=args):
                return s.and_([self.positive(a, mode) for a in args])
            case UAdd(args=args):
                inner = _Mode.COUNTED if mode is _Mode.COUNTED else _Mode.WITNESSED
                return s.or_([self.positive(a, inner) for a in args])
            case Sigma(bag=Lam()) if mode is not _Mode.COUNTED:
                sorts, body = sigmas(u)
                rows = tuple(fresh(sort, "w") for sort in sorts)
                self.rows.extend(rows)
                self.bindings.append(rows)
                return self.positive(_at(body, rows), mode)
            case App(fn=Lam() as fn, arg=arg):
                return self.positive(instantiate(fn, arg), mode)
            case Sigma() | App():
                # An ordered bag, or a sum in a lemma: by its count, never witnessed.
                return s.le(self._one, self.number(u))
        raise TypeError(f"not a U term of a context: {u}")

    # ---- numbers ------------------------------------------------------------------

    def number(self, u: Term) -> T:
        """The U term `u` as an integer: a sum, a table atom and a bag applied to a row
        by their counts, the U operators as arithmetic on them (§6.6)."""
        s = self.solver
        match u:
            case Nat(value=n):
                return s.literal(n, Kind.INT)
            case Indicator() | Squash() | UNot():
                return s.ite(self._unit(u), self._one, self._zero)
            case UMonus(left=left, right=right):
                d = s.sub(self.number(left), self.number(right))
                return s.ite(s.le(self._zero, d), d, self._zero)
            case UMin(left=left, right=right):
                lesser, greater = self.number(left), self.number(right)
                return s.ite(s.le(lesser, greater), lesser, greater)
            case UAdd(args=args):
                total = self.number(args[0])
                for arg in args[1:]:
                    total = s.add(total, self.number(arg))
                return total
            case UMul(args=args):
                units = [self._unit(a) for a in args if zero_one(a)]
                rest = [a for a in args if not zero_one(a)]
                constant = 1
                for a in rest:
                    if isinstance(a, Nat):
                        constant *= a.value
                varying = [a for a in rest if not isinstance(a, Nat)]
                value = s.literal(constant, Kind.INT)
                if varying:
                    # Two counts multiplied are one count of their product: linear.
                    found = (
                        self.number(varying[0])
                        if len(varying) == 1
                        else self._count(nary(UMul, varying))
                    )
                    value = found if constant == 1 else s.mul(value, found)
                return s.ite(s.and_(units), value, self._zero)
            case App(fn=Lam() as fn, arg=arg):
                return self.number(instantiate(fn, arg))
            case Rel(table=table, arg=arg):
                return self._multiplicity(u, self.facts.schema.table(table), arg)
            case Sigma() | App():
                return self._count(u)
        raise TypeError(f"not a U term of a context: {u}")

    def _unit(self, u: Term) -> T:
        """That the 0/1 factor `u` is 1."""
        s = self.solver
        match u:
            case Indicator():
                return self.encoder.factor(u)
            case Squash(arg=arg):
                return s.le(self._one, self.number(arg))
            case UNot(arg=arg):
                return s.eq(self.number(arg), self._zero)
        raise TypeError(f"not a 0/1 factor: {u}")

    def _count(self, u: Term) -> T:
        """The count of `u`: an integer `≥ 0`, an uninterpreted function of the cells
        outside it that it reads, named by its normal form with those cells abstracted
        in order, so one bag read at two places is one function. A term that
        normalizes to no sum is its number."""
        found = self._numbers.get(u)
        if found is not None:
            return found
        key, cells = _abstracted(u)
        normal = self.normal(key)
        concrete = _filled(normal, cells)
        match normal:
            case Sigma() | App() | UMul():
                pass
            case _:
                found = self._numbers[u] = self.number(concrete)
                return found
        args = [self.encoder.scalar(c) for c in _read_by(normal, cells)]
        name = self.encoder.function(normal)
        s = self.solver
        points = [c for p in args for c in self.encoder.canonical(p)]
        params = [c for p in args for c in (Kind.BOOL, p.kind)]
        value = s.apply(name, params, Kind.INT, points)
        self._numbers[u] = value
        self.stated.append(s.le(self._zero, value))
        # The count stays its function's value, so congruence relates its reads at
        # equal cells in every question; a variable beside it gives a model its
        # value (`Feasibility._decided`).
        held = f"count!{len(self._numbers)}"
        self.stated.append(s.eq(s.variable(held, Kind.INT), value))
        if isinstance(concrete, Sigma) and self._formula and not _ordered(normal):
            self.counts.append(_Count(concrete, value, held))
        return value

    def _multiplicity(self, atom: Term, table: Table, row: Term) -> T:
        """The multiplicity of the row `row` in `table`, an integer `≥ 0`, one unknown
        per table atom: a row that is there meets NOT NULL and each CHECK where it is
        not FALSE, and a row whose key holds no NULL is there at most once (§6.6,
        `integrity.py`)."""
        found = self._numbers.get(atom)
        if found is not None:
            return found
        s = self.solver
        m = self._numbers[atom] = s.variable(f"m{len(self._numbers)}", Kind.INT)
        self.stated.append(s.le(self._zero, m))
        schema = [
            s.not_(self.encoder.scalar(_column(row, j)).null)
            for j, column in enumerate(table.columns)
            if not column.nullable
        ]
        for check in table.checks:
            p = self.encoder.scalar(instantiate(check, _row_term(row, table)))
            schema.append(s.or_([p.null, p.value]))
        self.stated.append(_implies(s, s.le(self._one, m), s.and_(schema)))
        for key in table.key_columns:
            cells = [self.encoder.scalar(_column(row, j)) for j in key]
            whole = s.and_([s.not_(p.null) for p in cells])
            self.stated.append(_implies(s, whole, s.le(m, self._one)))
        return m

    # ---- reads of a bag -----------------------------------------------------------

    def _read(self, term: Term) -> Pair[T]:
        """The scalar `term` that reads a bag, once per term."""
        found = self._reads.get(term)
        if found is None:
            found = self._reads[term] = self._bag_read(term)
        return found

    def _bag_read(self, term: Term) -> Pair[T]:
        """`COUNT` as the count of its non-NULL elements, never NULL; `EXISTS` as its
        bag's count at least `1`; any other aggregate, a scalar subquery and an
        uninterpreted function of a bag as unknowns of their sorts, an aggregate NULL
        exactly where its bag has no non-NULL element, a scalar subquery NULL where its
        bag is empty (§6.6)."""
        s = self.solver
        match term:
            case Count(bag=bag):
                return self.encoder.known(self.number(_elements(bag)), Kind.INT)
            case Exists(bag=bag):
                size = self.number(Sigma(bag))
                return self.encoder.known(s.le(self._one, size), Kind.BOOL)
            case Sum(bag=bag) | Avg(bag=bag) | Min(bag=bag) | Max(bag=bag):
                n = self.number(_elements(bag))
                value = self._unknown(term).value
                if self._formula:
                    key, cells = _abstracted(bag)
                    self.bags.setdefault((key, tuple(cells)), bag)
                return Pair(s.eq(n, self._zero), value, kind(term.sort))
            case Scalar(bag=bag):
                found = self._unknown(term)
                size = self.number(Sigma(bag))
                self.stated.append(_implies(s, s.eq(size, self._zero), found.null))
                if self._formula:
                    self.scalars.append(term)
                return found
            case UninterpretedFunc():
                return self._unknown(term)
        raise TypeError(f"not a read of a bag the abstraction states: {term}")

    def _unknown(self, term: Term) -> Pair[T]:
        """The scalar `term` as an unknown of its sort, a function of the cells outside
        it that it reads."""
        key, cells = _abstracted(term)
        normal = self.normal(key)
        args = [self.encoder.scalar(c) for c in _read_by(normal, cells)]
        return self.encoder.unknown(normal, args, kind(term.sort))

    # ---- lemmas -------------------------------------------------------------------

    def lemmas(self) -> list[T]:
        """What holds on every database of the counts and bags the formula holds, each
        a linear fact: aggregates and scalar subqueries by their elements, whose
        reads join the formula's; then keys, a key's witness rows one, witnesses
        counted and sub-sums; then what every count and aggregate made states (§6.6).
        The sub-sum lemmas are asked on demand (`pairs`, `sub_sum`)."""
        found: list[T] = []
        for bag in list(self.bags.values()):
            found.extend(self._aggregated(bag))
        for term in list(self.scalars):
            found.extend(self._single(term))
        self._formula = False
        found.extend(self._one_row())
        for c in self.counts:
            found.extend(self._key(c))
            found.extend(self._counted(c))
        return [*found, *self.stated]

    def _key(self, c: _Count[T]) -> Iterator[T]:
        """A sum over one table atom, every other factor 0/1, whose factors equate
        every column of a key of its table, never NULL, with values outside the sum, is
        at most `1`."""
        sorts, body = sigmas(c.sum)
        if len(sorts) != 1:
            return
        atoms, others = _split(body, 1)
        if len(atoms) != 1 or not all(zero_one(f) for f in others):
            return
        ((table_name, _),) = atoms
        table = self.facts.schema.table(table_name)
        equated: set[int] = set()
        for f in others:
            equated |= _equated(f, table)
        if any(set(key) <= equated for key in table.key_columns):
            yield self.solver.le(c.value, self._one)

    def _one_row(self) -> Iterator[T]:
        """Two witness rows of one table that agree on every column of a key, never
        NULL there, are one row, the same in every column: one implication per pair
        of the table's witness rows and key (§6.6)."""
        s = self.solver
        for x, y in combinations(self.rows, 2):
            name = self.tables.get(x)
            if name is None or self.tables.get(y) != name:
                continue
            table = self.facts.schema.table(name)
            columns = range(len(table.columns))
            same = s.and_([self.encoder.same(Attr(x, j), Attr(y, j)) for j in columns])
            for key in table.key_columns:
                held = [
                    s.not_(self.encoder.scalar(Attr(r, j)).null)
                    for r in (x, y)
                    for j in key
                ]
                agree = [self.encoder.same(Attr(x, j), Attr(y, j)) for j in key]
                yield _implies(s, s.and_([*held, *agree]), same)

    def _counted(self, c: _Count[T]) -> Iterator[T]:
        """A witness binding that meets a sum's summand makes its count at least `1`,
        and two that meet it apart in a key at least `2`, each stated as an
        implication."""
        s = self.solver
        sorts, body = sigmas(c.sum)
        met: list[tuple[tuple[FVar, ...], T]] = []
        for rows in self._bindings(sorts, body):
            meets = self.positive(_at(body, rows), _Mode.COUNTED)
            met.append((rows, meets))
            yield _implies(s, meets, s.le(self._one, c.value))
        two = s.literal(2, Kind.INT)
        for (a, meets_a), (b, meets_b) in combinations(met, 2):
            apart = [self._apart(x, y) for x, y in zip(a, b) if x is not y]
            keyed = [d for d in apart if d is not None]
            if keyed:
                both = s.and_([meets_a, meets_b, s.or_(keyed)])
                yield _implies(s, both, s.le(two, c.value))

    def _apart(self, x: FVar, y: FVar) -> T | None:
        """That the witness rows `x` and `y` of one table differ in its first key,
        never NULL there, so they are two rows; None for rows of no table with a
        key."""
        name = self.tables.get(x)
        if name is None:
            return None
        table = self.facts.schema.table(name)
        if not table.key_columns:
            return None
        s = self.solver
        key = table.key_columns[0]
        held = [
            s.not_(self.encoder.scalar(Attr(r, j)).null) for r in (x, y) for j in key
        ]
        same = [self.encoder.same(Attr(x, j), Attr(y, j)) for j in key]
        return s.and_([*held, s.not_(s.and_(same))])

    def _bindings(
        self, sorts: Sequence[Sort], body: Term
    ) -> Iterator[tuple[FVar, ...]]:
        """The bindings of a sum over `sorts` whose summand is `body` that a witness
        binding gives: for each binder, a row of that witness binding, of its sort,
        and of its table where a table atom binds it; each once."""
        k = len(sorts)
        bound = {i: t for t, i in _split(body, k)[0]}
        found: dict[tuple[FVar, ...], None] = {}
        for binding in self.bindings:
            choices = [
                [
                    r
                    for r in binding
                    if r.sort == sort and self.tables.get(r) == bound.get(k - 1 - p)
                ]
                for p, sort in enumerate(sorts)
            ]
            found.update(dict.fromkeys(product(*choices)))
        yield from found

    def pairs(self) -> list[tuple[_Count[T], _Count[T]]]:
        """The pairs of counts a sub-sum lemma may relate, `(wider, narrower)`: sums
        with the same table atoms and every other factor 0/1, apart."""
        shapes: dict[
            tuple[tuple[Sort, ...], frozenset[tuple[tuple[str, ...], int]]],
            list[_Count[T]],
        ] = {}
        for c in self.counts:
            sorts, body = sigmas(c.sum)
            atoms, others = _split(body, len(sorts))
            if all(zero_one(f) for f in others):
                shapes.setdefault((sorts, frozenset(atoms)), []).append(c)
        return [
            (wider, narrower)
            for counts in shapes.values()
            for wider, narrower in permutations(counts, 2)
            if wider.sum != narrower.sum
        ]

    def sub_sum(self, wider: _Count[T], narrower: _Count[T]) -> T | None:
        """`H ⇒ c₂ ≤ c₁` for the counts `wider` (`c₁`) and `narrower` (`c₂`), where
        the context's conditions on their outer cells, `H`, and the narrower's factors
        at a fresh binding imply the wider's: one solver question; None where they do
        not. `H` is the context's conditions that reach the cells either sum reads
        through conditions that share a cell (`_on`)."""
        s = self.solver
        sorts, _ = sigmas(wider.sum)
        rows = tuple(fresh(sort, "y") for sort in sorts)
        implied = self._units_at(wider.sum, rows)
        given = self._units_at(narrower.sum, rows)
        held = self._on(wider.sum, narrower.sum)
        match s.check([*held, given], implied):
            case Valid():
                return _implies(s, s.and_(held), s.le(narrower.value, wider.value))
            case Invalid() | Undecided():
                return None

    def _on(self, *sums: Term) -> list[T]:
        """The context's conditions on the cells `sums` read: those that share a cell
        with them, or with a condition so taken, as KLEE slices a query by the
        variables it reads."""
        reached = frozenset().union(*(_abstracted(t)[1] for t in sums))
        taken: list[T] = []
        pending = list(self.held)
        while True:
            left = []
            for cells, h in pending:
                if cells & reached:
                    taken.append(h)
                    reached |= cells
                else:
                    left.append((cells, h))
            if len(left) == len(pending):
                return taken
            pending = left

    def _units_at(self, total: Term, rows: tuple[FVar, ...]) -> T:
        """That every 0/1 factor of the sum `total`'s summand holds at the binding
        `rows`."""
        sorts, body = sigmas(total)
        _, others = _split(body, len(sorts))
        at = [_at(f, rows) for f in others]
        return self.solver.and_([self.positive(f, _Mode.COUNTED) for f in at])

    def _aggregated(self, bag: Term) -> Iterator[T]:
        """Aggregates by their counts: with `n` non-NULL elements, `n ≥ 1` gives
        `MIN ≤ MAX` and every witness's element between them, `n = 1` gives
        `MIN = MAX`; for `Int` and `Decimal`, `MIN ≤ AVG ≤ MAX`, and at `n = 1`,
        `AVG = SUM = MIN`. A `Float`'s `AVG` and `SUM` are bounded by nothing
        (§6.6)."""
        s = self.solver
        sort = bag.sort
        assert isinstance(sort, FnSort) and isinstance(sort.param, ScalarSort)
        if kind(sort.param) is Kind.BOOL:
            return
        n = self.number(_elements(bag))
        some = s.le(self._one, n)
        one = s.eq(n, self._one)
        least = self._read(Min(bag))
        most = self._read(Max(bag))
        yield _implies(s, some, _le(s, least, most))
        yield _implies(s, one, _eq(s, least, most))
        if isinstance(sort.param, IntSort | DecimalSort):
            for cls in (Avg, Sum):
                read = cls(bag)
                if read not in self._reads:
                    continue
                value = self._read(read)
                if cls is Avg:
                    within = s.and_([_le(s, least, value), _le(s, value, most)])
                    yield _implies(s, some, within)
                yield _implies(s, one, _eq(s, value, least))
        for meets, element in self._elements_met(bag):
            e = self.encoder.scalar(element)
            within = s.and_([_le(s, least, e), _le(s, e, most)])
            yield _implies(s, s.and_([meets, s.not_(e.null)]), within)

    def _single(self, term: Scalar) -> Iterator[T]:
        """A scalar subquery over a bag of one row is that row's value: at a witness
        binding that meets the bag's summand, its element."""
        s = self.solver
        size = self.number(Sigma(term.bag))
        value = self._read(term)
        for meets, element in self._elements_met(term.bag):
            match element:
                case Tuple(items=(item,)):
                    pass
                case _:
                    item = Attr(element, 0)
            e = self.encoder.scalar(item)
            yield _implies(
                s, s.and_([s.eq(size, self._one), meets]), _same(s, value, e)
            )

    def _elements_met(self, bag: Term) -> Iterator[tuple[T, Term]]:
        """For each witness binding of the sum in `bag = λv. Σ_x … [v ≡ e]·f`, that
        it meets the summand, and the element `e` it gives; nothing for a bag of
        another shape."""
        match bag:
            case Lam(param=param, body=body):
                pass
            case _:
                return
        sorts, inner = sigmas(body)
        k = len(sorts)
        found = [(f, bound_value(f, k)) for f in factors(inner)]
        defining = [(f, e) for f, e in found if e is not None]
        if not defining:
            return
        definition, element = defining[0]
        rest = [
            replaced(f, {BVar(k, param): element})
            for f in factors(inner)
            if f is not definition
        ]
        rest_body = nary(UMul, rest)
        for rows in self._bindings(sorts, rest_body):
            meets = self.positive(_at(rest_body, rows), _Mode.COUNTED)
            yield meets, _at(element, rows)


# ---- terms ----------------------------------------------------------------------------


def _elements(bag: Term) -> Term:
    """The sum a `COUNT` of `bag` counts: `Σ_y B(y)` for a bag of rows, which are
    never NULL, `Σ_y [NOT y IS NULL]·B(y)` for a bag of values (§6.6)."""
    sort = bag.sort
    assert isinstance(sort, FnSort)
    param = sort.param
    y = BVar(0, param)
    parts = [apply(bag, y)]
    if not isinstance(param, TupleSort):
        parts.insert(0, Indicator(Not3(IsNull(y))))
    return Sigma(Lam(param, nary(UMul, parts)))


def _abstracted(term: Term) -> tuple[Term, list[Term]]:
    """`term` with each cell it reads, a column of a free row or a free scalar, held
    by `@i` in the order first read, and those cells; a free row read whole is its
    columns."""
    cells: dict[Term, FVar] = {}
    done: dict[Term, Term] = {}

    def held(t: Term) -> Term:
        found = done.get(t)
        if found is not None:
            return found
        match t:
            case Attr(row=FVar(sort=TupleSort())) | FVar(sort=ScalarSort()):
                found = cells.get(t)
                if found is None:
                    found = cells[t] = FVar(f"@{len(cells)}", t.sort)
            case FVar(sort=TupleSort(columns=columns)):
                found = Tuple(tuple(held(Attr(t, j)) for j in range(len(columns))))
            case _ if not t.children:
                found = t
            case _:
                found = t.rebuild([held(c) for c in t.children])
        done[t] = found
        return found

    return held(term), list(cells)


@per_term
def _held(term: Term) -> frozenset[int]:
    """The positions `i` of the cells `@i` that `term` holds."""
    if isinstance(term, FVar) and term.name.startswith("@"):
        return frozenset({int(term.name[1:])})
    return frozenset().union(*map(_held, term.children))


def _read_by(normal: Term, cells: Sequence[Term]) -> list[Term]:
    """The `cells` the normal form `normal` still reads, in the order of their `@i`:
    the arguments of the function `normal` names, the same at every read of it,
    whichever cells were abstracted before normalizing (§6.6)."""
    return [cells[i] for i in sorted(_held(normal))]


def _filled(term: Term, cells: Sequence[Term]) -> Term:
    """`term` with each `@i` the `i`th of `cells`: the inverse of `_abstracted`."""
    done: dict[Term, Term] = {}

    def filled(t: Term) -> Term:
        found = done.get(t)
        if found is not None:
            return found
        match t:
            case FVar(name=name) if name.startswith("@"):
                found = cells[int(name[1:])]
            case _ if not t.children:
                found = t
            case _:
                found = t.rebuild([filled(c) for c in t.children])
        done[t] = found
        return found

    return filled(term)


def _at(term: Term, rows: Sequence[Term]) -> Term:
    """`term`, read under the binders of a sum, outermost first, at the binding
    `rows`."""
    k = len(rows)
    mapping: dict[Term, Term] = {BVar(k - 1 - p, r.sort): r for p, r in enumerate(rows)}
    return replaced(term, mapping)


def _split(body: Term, k: int) -> tuple[list[tuple[tuple[str, ...], int]], list[Term]]:
    """The table atoms of a summand under `k` binders that bind one, as their table
    and binder index, and its other factors."""
    atoms: list[tuple[tuple[str, ...], int]] = []
    others: list[Term] = []
    for f in factors(body):
        match f:
            case Rel(table=table, arg=BVar(index=i)) if i < k:
                atoms.append((table, i))
            case _:
                others.append(f)
    return atoms, others


def _equated(factor: Term, table: Table) -> set[int]:
    """The columns of the sum's row `BVar(0)` of `table` that `factor` equates with a
    value outside the sum, never NULL: by `=`, or by `≡` on a NOT NULL column."""
    match factor:
        case (
            Indicator(cond=EQ3(left=left, right=right) as cond)
            | Indicator(cond=NullSafeEQ(left=left, right=right) as cond)
        ):
            pass
        case _:
            return set()
    found: set[int] = set()
    for a, b in column_pairs(left, right):
        for side, other in ((a, b), (b, a)):
            match side:
                case Attr(row=BVar(index=0), index=j) if 0 not in dangling(other):
                    if isinstance(cond, EQ3) or not table.columns[j].nullable:
                        found.add(j)
    return found


def _column(row: Term, j: int) -> Term:
    """The `j`th column of the row `row`."""
    match row:
        case Tuple(items=items):
            return items[j]
    return Attr(row, j)


def _row_term(row: Term, table: Table) -> Term:
    """`row` as a value of `table`'s row sort, which a CHECK reads."""
    return Tuple(tuple(_column(row, j) for j in range(len(table.columns))))


@per_term
def _ordered(term: Term) -> bool:
    """Whether `term` reads the order of rows: an `OrderBy`, a `Limit` or a
    `TieBreak`, whose rows depend on the tie-breaker; its count is outside every
    lemma (§6.6)."""
    match term:
        case OrderBy() | Limit() | TieBreak():
            return True
    return any(_ordered(c) for c in term.children)


# ---- solver terms ---------------------------------------------------------------------


def _implies(s: Solver[T], a: T, b: T) -> T:
    return s.or_([s.not_(a), b])


def _le(s: Solver[T], a: Pair[T], b: Pair[T]) -> T:
    """`a ≤ b` on their values."""
    x, y = unify(s, a, b)
    return s.le(x, y)


def _eq(s: Solver[T], a: Pair[T], b: Pair[T]) -> T:
    """`a = b` on their values."""
    x, y = unify(s, a, b)
    return s.eq(x, y)


def _same(s: Solver[T], a: Pair[T], b: Pair[T]) -> T:
    """`a ≡ b`: both NULL, or both not NULL and equal."""
    x, y = unify(s, a, b)
    return s.or_(
        [
            s.and_([a.null, b.null]),
            s.and_([s.not_(a.null), s.not_(b.null), s.eq(x, y)]),
        ]
    )
