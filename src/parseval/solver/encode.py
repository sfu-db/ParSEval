"""`encode`: conditions as solver terms, the part the proving and the generating
policies read alike (design/generate.md §2, §7.5). A scalar is a pair, whether it
is NULL and its value; a condition is TRUE, FALSE or UNKNOWN by Kleene's tables. The IR's
logic, which `stated` lists, is encoded exactly as `eval.py` computes it; a function
goes to the owner's policy, `Encoder.other`: the proving policy makes it an
uninterpreted function, the generating one gives it its meaning. What reads a bag
is already a variable, made so by the caller (feasibility's abstraction, the
concolic run), so the encoding knows nothing of the instance. The variables a term reads
split constraints into components that share none (KLEE's constraint
independence), which both slice their questions by."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from fractions import Fraction
from typing import Generic

from parseval.ir import terms
from parseval.ir.facts import fits_sort
from parseval.ir.sorts import (
    BoolSort,
    DateSort,
    DecimalSort,
    FloatSort,
    IntSort,
    ScalarSort,
    Sort,
    StringSort,
    TimeSort,
    TimestampSort,
    TimestampTZSort,
    TupleSort,
)
from parseval.ir.structure import equivalence, hole
from parseval.ir.terms import (
    EQ3,
    NEQ3,
    Add,
    And3,
    Arithmetic,
    At,
    Attr,
    BVar,
    Case,
    Cast,
    Compare3,
    Const,
    Div,
    FiniteMap,
    FVar,
    Indicator,
    IsNull,
    Mul,
    Neg,
    Not3,
    Null,
    NullSafeEQ,
    Or3,
    Sub,
    Term,
    TryCast,
    Tuple,
)
from parseval.ir.terms.base import per_term
from parseval.solver.interface import Kind, Literal, Solver, T

EPOCH = datetime(1970, 1, 1)
DEFAULTS: dict[Kind, Literal] = {
    Kind.BOOL: False,
    Kind.INT: 0,
    Kind.REAL: Fraction(0),
    Kind.STRING: "",
}


@dataclass(frozen=True, slots=True)
class Pair(Generic[T]):
    """A scalar: whether it is NULL, and its value, which means nothing when it is."""

    null: T
    value: T
    kind: Kind


def kind(sort: Sort) -> Kind:
    """The solver's sort for the values of the scalar sort `sort` (design/generate.md §7.5)."""
    match sort:
        case BoolSort():
            return Kind.BOOL
        case IntSort() | DateSort() | TimeSort() | TimestampSort() | TimestampTZSort():
            return Kind.INT
        case DecimalSort() | FloatSort():
            return Kind.REAL
        case StringSort():
            return Kind.STRING
    raise TypeError(f"not a scalar sort: {sort!r}")


def _literal(value: object) -> Literal:
    """A constant's value in the solver's sort: dates as days, times and timestamps
    as microseconds."""
    match value:
        case bool() | int() | str() | Fraction():
            return value
        case float():
            return Fraction(value)
        case datetime():
            epoch = EPOCH if value.tzinfo is None else EPOCH.replace(tzinfo=UTC)
            return (value - epoch) // MICROSECOND
        case date():
            return value.toordinal()
        case time():
            return (
                (value.hour * 60 + value.minute) * 60 + value.second
            ) * 1_000_000 + value.microsecond
    raise TypeError(f"not a constant value: {value!r}")


MICROSECOND = datetime(1970, 1, 1, 0, 0, 0, 1) - EPOCH
DAY = 86_400_000_000  # microseconds


class Encoder(ABC, Generic[T]):
    """The encoding of conditions over variables, at the depth of a summand's body: a
    variable `x` is `v<index>` (`v<index>.<column>` for a row), and a free variable is
    its name (`<name>.<column>`). Each term is encoded
    once for the run. An operator `stated` does not list goes to `other`, the owner's
    policy (design/generate.md §2)."""

    def __init__(self, solver: Solver[T]) -> None:
        self.solver = solver
        self._factors: dict[Term, T] = {}
        self._scalars: dict[Term, Pair[T]] = {}
        self._rows: dict[Term, tuple[Pair[T], ...]] = {}
        self._maps: dict[
            tuple[FiniteMap, tuple[ScalarSort, ...], ScalarSort],
            tuple[list[tuple[list[T], Pair[T]]], Pair[T]],
        ] = {}

    # ---- factors ----------------------------------------------------------------------

    def factor(self, factor: Term) -> T:
        """That the abstract 0/1 factor `[b]` is 1: `b` is TRUE."""
        found = self._factors.get(factor)
        if found is None:
            match factor:
                case Indicator(cond=cond):
                    found = self._factors[factor] = self.true(self.scalar(cond))
                case _:
                    raise TypeError(f"not an abstract 0/1 factor: {factor}")
        return found

    @abstractmethod
    def other(self, term: Term) -> Pair[T]:
        """The scalar `term`, whose operator `stated` does not list, by the owner's
        policy."""

    @abstractmethod
    def undefined(self, term: Term, args: Sequence[T], k: Kind, failing: T) -> T:
        """The value of the partial operator `term` where it fails, at its arguments'
        values `args`, by the owner's policy: `undefined:<operator>` (design/uexpr.md
        §5.4). `failing` is the condition under which it fails there."""

    # ---- truth ------------------------------------------------------------------------

    def true(self, p: Pair[T]) -> T:
        """That the truth value `p` is TRUE."""
        return self.solver.and_([self.solver.not_(p.null), p.value])

    def _false(self, p: Pair[T]) -> T:
        return self.solver.and_([self.solver.not_(p.null), self.solver.not_(p.value)])

    def _truth(self, true: T, false: T) -> Pair[T]:
        """The truth value that is TRUE where `true` holds, FALSE where `false` holds,
        and UNKNOWN elsewhere."""
        s = self.solver
        return Pair(s.and_([s.not_(true), s.not_(false)]), true, Kind.BOOL)

    def known(self, value: T, kind: Kind) -> Pair[T]:
        return Pair(self.solver.literal(False, Kind.BOOL), value, kind)

    # ---- scalars ----------------------------------------------------------------------

    def scalar(self, term: Term) -> Pair[T]:
        """The scalar `term` as a pair."""
        found = self._scalars.get(term)
        if found is None:
            found = self._scalars[term] = self._scalar(term)
        return found

    def _scalar(self, term: Term) -> Pair[T]:
        s = self.solver
        match term:
            case BVar(sort=ScalarSort() as sort) | FVar(sort=ScalarSort() as sort):
                return self.variable(term, sort)
            case Attr(row=row, index=index):
                return self._columns(row)[index]
            case Const(value=value, sort=sort):
                return self.known(s.literal(_literal(value), kind(sort)), kind(sort))
            case Null(sort=sort):
                k = kind(sort)
                return Pair(s.literal(True, Kind.BOOL), s.literal(DEFAULTS[k], k), k)
            case And3(args=args):
                pairs = [self.scalar(arg) for arg in args]
                return self._truth(
                    s.and_([self.true(p) for p in pairs]),
                    s.or_([self._false(p) for p in pairs]),
                )
            case Or3(args=args):
                pairs = [self.scalar(arg) for arg in args]
                return self._truth(
                    s.or_([self.true(p) for p in pairs]),
                    s.and_([self._false(p) for p in pairs]),
                )
            case Not3(arg=arg):
                p = self.scalar(arg)
                return Pair(p.null, s.not_(p.value), Kind.BOOL)
            case IsNull(arg=arg):
                return self.known(self._null(arg), Kind.BOOL)
            case NullSafeEQ(left=left, right=right):
                return self.known(self.same(left, right), Kind.BOOL)
            case Compare3(left=left, right=right):
                return self.compare(term, left, right)
            case Case(branches=branches, default=default):
                return self._case(branches, default)
            case At():
                return self._at(term)
            case Cast(arg=arg, sort=sort) | TryCast(arg=arg, sort=sort) if fits_sort(
                arg.sort, sort
            ):
                return self.scalar(arg)
            case Neg(arg=arg) if stated(term):
                p = self.scalar(arg)
                return Pair(p.null, s.neg(p.value), p.kind)
            case Arithmetic(left=left, right=right) if stated(term):
                return self.arithmetic(term, left, right)
        if hole(term):
            raise TypeError(f"reads a bag; abstract it first: {term}")
        return self.other(term)

    def _columns(self, term: Term) -> tuple[Pair[T], ...]:
        """The row `term` as one pair per column."""
        found = self._rows.get(term)
        if found is None:
            found = self._rows[term] = self._row(term)
        return found

    def _row(self, term: Term) -> tuple[Pair[T], ...]:
        match term:
            case (
                BVar(sort=TupleSort(columns=columns))
                | FVar(sort=TupleSort(columns=columns))
            ):
                return tuple(
                    self.variable(Attr(term, i), sort) for i, sort in enumerate(columns)
                )
            case Tuple(items=items):
                return tuple(self.scalar(item) for item in items)
        raise TypeError(f"not a row of variables or values: {term}")

    def values(self, term: Term) -> tuple[Pair[T], ...]:
        """A scalar as one pair, a row as its columns."""
        if isinstance(term.sort, TupleSort):
            return self._columns(term)
        return (self.scalar(term),)

    def variable(self, cell: Term, sort: ScalarSort) -> Pair[T]:
        """The variable `cell` of `sort`, a scalar variable or a column `x.i`:
        whether it is NULL, and its value, named by `name`."""
        k = kind(sort)
        s = self.solver
        key = name(cell)
        return Pair(s.variable(f"{key}?", Kind.BOOL), s.variable(key, k), k)

    # ---- predicates -------------------------------------------------------------------

    def _null(self, term: Term) -> T:
        values = self.values(term)
        return self.solver.and_([p.null for p in values])

    def same(self, left: Term, right: Term) -> T:
        """`left ≡ right`: both NULL, or both not NULL and equal, column by column."""
        s = self.solver
        parts = []
        for a, b in zip(self.values(left), self.values(right), strict=True):
            a_value, b_value = unify(s, a, b)
            parts.append(
                s.or_(
                    [
                        s.and_([a.null, b.null]),
                        s.and_(
                            [s.not_(a.null), s.not_(b.null), s.eq(a_value, b_value)]
                        ),
                    ]
                )
            )
        return s.and_(parts)

    def compare(self, term: Term, left: Term, right: Term) -> Pair[T]:
        """A comparison by `eval.py`'s `_compare`: UNKNOWN on NULL; rows compared
        column by column, `=` and `<>` by Kleene's `AND`, an order from the left at
        the first pair that is not equal."""
        op = type(term)
        if not isinstance(left.sort, TupleSort):
            for side, other, oriented in (
                (left, right, op),
                (right, left, _FLIPPED[op]),
            ):
                match side, other:
                    case (Term(sort=StringSort()), Const(value=str(c))) if (
                        oriented in ORDERS and not isinstance(side, Const)
                    ):
                        return self._text_order(oriented, self.scalar(side), c)
            return self._compare_pair(op, self.scalar(left), self.scalar(right))
        pairs = list(zip(self._columns(left), self._columns(right), strict=True))
        if op not in (EQ3, NEQ3):
            return self._ordered(op, pairs)
        s = self.solver
        columns = [self._compare_pair(EQ3, a, b) for a, b in pairs]
        equal = self._truth(
            s.and_([self.true(c) for c in columns]),
            s.or_([self._false(c) for c in columns]),
        )
        return equal if op is EQ3 else Pair(equal.null, s.not_(equal.value), Kind.BOOL)

    def _text_order(self, op: type[Term], p: Pair[T], c: str) -> Pair[T]:
        """The string `p` against the constant `c` in the order `op`, by the first
        position where they differ: `p` begins with the first `i` characters of `c`,
        then ends or has a smaller (greater) character at `i` (design/generate.md
        §7.5)."""
        s = self.solver
        n = len(c)
        length = s.length(p.value)

        def at(i: int) -> T:
            return s.literal(i, Kind.INT)

        below = []
        above = []
        for i in range(n):
            here = s.starts(p.value, c[:i])
            code = s.code(p.value, i)
            longer = s.lt(at(i), length)
            below.append(
                s.and_(
                    [
                        here,
                        s.or_(
                            [
                                s.eq(length, at(i)),
                                s.and_([longer, s.lt(code, at(ord(c[i])))]),
                            ]
                        ),
                    ]
                )
            )
            above.append(s.and_([here, longer, s.lt(at(ord(c[i])), code)]))
        whole = s.starts(p.value, c)
        equal = s.and_([whole, s.eq(length, at(n))])
        above.append(s.and_([whole, s.lt(at(n), length)]))
        match op:
            case terms.LT3:
                value = s.or_(below)
            case terms.LTE3:
                value = s.or_([*below, equal])
            case terms.GT3:
                value = s.or_(above)
            case terms.GTE3:
                value = s.or_([*above, equal])
            case _:
                raise TypeError(f"not an order: {op.__name__}")
        return Pair(p.null, value, Kind.BOOL)

    def _compare_pair(self, op: type[Term], a: Pair[T], b: Pair[T]) -> Pair[T]:
        """The comparison `op` of two scalars."""
        s = self.solver
        x, y = unify(s, a, b)
        match op:
            case terms.EQ3:
                value = s.eq(x, y)
            case terms.NEQ3:
                value = s.not_(s.eq(x, y))
            case terms.LT3:
                value = s.lt(x, y)
            case terms.LTE3:
                value = s.le(x, y)
            case terms.GT3:
                value = s.lt(y, x)
            case terms.GTE3:
                value = s.le(y, x)
            case _:
                raise TypeError(f"not a comparison: {op.__name__}")
        return Pair(s.or_([a.null, b.null]), value, Kind.BOOL)

    def _ordered(self, op: type[Term], pairs: list[tuple[Pair[T], Pair[T]]]) -> Pair[T]:
        """An order on rows: at the first pair of columns that is not equal, or past
        the last, UNKNOWN if a column before it is NULL."""
        s = self.solver
        if not pairs:
            zero = self.known(s.literal(0, Kind.INT), Kind.INT)
            return self._compare_pair(op, zero, zero)
        (a, b), rest = pairs[0], pairs[1:]
        x, y = unify(s, a, b)
        here = self._compare_pair(op, a, b)
        later = self._ordered(op, rest)
        null = s.or_([a.null, b.null])
        differ = s.not_(s.eq(x, y))
        return Pair(
            s.or_([null, s.and_([s.not_(differ), later.null])]),
            s.ite(differ, here.value, later.value),
            Kind.BOOL,
        )

    def _case(self, branches: Sequence[tuple[Term, Term]], default: Term) -> Pair[T]:
        s = self.solver
        result = self.scalar(default)
        for cond, value in reversed(branches):
            taken = self.true(self.scalar(cond))
            p = self.scalar(value)
            x, y = unify(s, p, result)
            k = Kind.REAL if Kind.REAL in (p.kind, result.kind) else p.kind
            result = Pair(s.ite(taken, p.null, result.null), s.ite(taken, x, y), k)
        return result

    # ---- maps -------------------------------------------------------------------------

    def _at(self, term: At) -> Pair[T]:
        """`At(m, k)` (design/generate.md §7.5): the value of the entry whose key `k` is,
        an `ite` over the map's entries, the default where it is none. A key is its
        NULL part and its value, the value fixed to its sort's default where it is
        NULL, so a NULL key is one entry under `≡`; under `=` a key whose NULL part is
        true reads the default. The entries are encoded once per map (`_entries`);
        cases, not arrays, as §7.5 measured."""
        s = self.solver
        columns = _key_sorts(term.key.sort)
        keys = self.values(term.key)
        index: list[T] = []
        for p, sort in zip(keys, columns, strict=True):
            k = kind(sort)
            assert p.kind is k, f"a key of kind {p.kind} at a column of kind {k}"
            index.extend((p.null, s.ite(p.null, s.literal(DEFAULTS[k], k), p.value)))
        entries, fallback = self._entries(term.map, columns, term.sort)
        null, value = fallback.null, fallback.value
        for at, held in reversed(entries):
            hit = s.and_([s.eq(a, b) for a, b in zip(index, at, strict=True)])
            null = s.ite(hit, held.null, null)
            value = s.ite(hit, held.value, value)
        missed = s.or_([p.null for p, strict in zip(keys, term.strict) if strict])
        return Pair(
            s.ite(missed, fallback.null, null),
            s.ite(missed, fallback.value, value),
            fallback.kind,
        )

    def _entries(
        self, found: FiniteMap, columns: tuple[ScalarSort, ...], sort: ScalarSort
    ) -> tuple[list[tuple[list[T], Pair[T]]], Pair[T]]:
        """The map `found`'s entries over keys of `columns`, each key as its parts'
        NULL parts and values, and its default; built once for the run."""
        key = (found, columns, sort)
        cached = self._maps.get(key)
        if cached is None:
            entries = [
                (
                    [
                        part
                        for v, c in zip(_key_parts(k), columns, strict=True)
                        for p in (self._held(v, c),)
                        for part in (p.null, p.value)
                    ],
                    self._held(v, sort),
                )
                for k, v in found.entries.items()
            ]
            cached = self._maps[key] = (entries, self._held(found.default, sort))
        return cached

    def _held(self, value: object, sort: ScalarSort) -> Pair[T]:
        """A value a map holds, of `sort`, as a pair, its value its sort's default
        where it is NULL."""
        s = self.solver
        k = kind(sort)
        if value is None:
            return Pair(s.literal(True, Kind.BOOL), s.literal(DEFAULTS[k], k), k)
        return self.known(s.literal(_literal(value), k), k)

    # ---- arithmetic -------------------------------------------------------------------

    def arithmetic(self, term: Term, left: Term, right: Term) -> Pair[T]:
        """`+`, `-`, `*`, `/` and `%` on numbers, as `eval.py`'s
        `_arithmetic`: NULL on NULL; `/` on `Int` and `%` truncate toward zero; at a
        zero divisor, `/` and `%` are the owner's `undefined` (design/uexpr.md §5.4)."""
        s = self.solver
        a, b = self.scalar(left), self.scalar(right)
        x, y = unify(s, a, b)
        k = kind(term.sort)
        null = s.or_([a.null, b.null])
        match term:
            case Add():
                return Pair(null, s.add(x, y), k)
            case Sub():
                return Pair(null, s.sub(x, y), k)
            case Mul():
                return Pair(null, s.mul(x, y), k)
        if isinstance(term, Div):
            value = self._truncated(x, y, k) if k is Kind.INT else s.div(x, y)
        else:
            value = s.sub(x, s.mul(y, self._truncated(x, y, k)))
        zero = s.eq(y, s.literal(0, k))
        # A NULL argument gives NULL before the divisor is read, as `eval.py` does.
        failing = s.and_([s.not_(null), zero])
        failed = self.undefined(term, [x, y], k, failing)
        return Pair(null, s.ite(zero, failed, value), k)

    def _truncated(self, x: T, y: T, k: Kind) -> T:
        """`x / y` truncated toward zero: on integers from Euclidean division, on
        reals from the floor of the quotient, an integer."""
        s = self.solver
        if k is Kind.REAL:
            q = s.div(x, y)
            zero = s.literal(Fraction(0), Kind.REAL)
            whole = s.ite(s.le(zero, q), s.to_int(q), s.neg(s.to_int(s.neg(q))))
            return s.to_real(whole)
        non_negative = s.le(s.literal(0, Kind.INT), x)
        return s.ite(non_negative, s.div(x, y), s.neg(s.div(s.neg(x), y)))


@per_term
def variables(term: Term) -> frozenset[Term]:
    """The solver's variables an abstract term reads: each scalar variable, and each
    column of a row variable, as `x.i` (design/generate.md §7.2); `generate`'s inputs and
    cells (design/generate.md §6.5, §7.2)."""
    match term:
        case BVar(sort=TupleSort(columns=columns)):
            return frozenset(Attr(term, i) for i in range(len(columns)))
        case BVar():
            return frozenset({term})
        case Attr(row=BVar()):
            return frozenset({term})
    return frozenset().union(*map(variables, term.children))


def name(variable: Term) -> str:
    """The solver's name of a variable at the depth of a summand's body: `v<index>`,
    or `v<index>.<column>` for a column of a row; a free variable's own name, with
    `.<column>` for a column of a row."""
    match variable:
        case BVar(index=index):
            return f"v{index}"
        case Attr(row=BVar(index=index), index=column):
            return f"v{index}.{column}"
        case FVar(name=found):
            return found
        case Attr(row=FVar(name=found), index=column):
            return f"{found}.{column}"
    raise TypeError(f"not a variable: {variable}")


def components(constraints: Sequence[Term]) -> list[list[Term]]:
    """The constraints in groups that share no variable, each group in the order
    given, the groups in the order of their first constraint; a constraint that reads
    no variable is a group of its own. A group is independent of the others: KLEE's
    constraint independence (Cadar et al., OSDI 2008;
    design/generate.md §7.2)."""
    reads = [sorted(variables(c), key=name) for c in constraints]
    least = equivalence(((found[0], v) for found in reads for v in found[1:]), name)
    groups: dict[Term, list[Term]] = {}
    for c, found in zip(constraints, reads, strict=True):
        key = least.get(found[0], found[0]) if found else c
        groups.setdefault(key, []).append(c)
    return list(groups.values())


_FLIPPED: dict[type[Term], type[Term]] = {
    terms.EQ3: terms.EQ3,
    terms.NEQ3: terms.NEQ3,
    terms.LT3: terms.GT3,
    terms.LTE3: terms.GTE3,
    terms.GT3: terms.LT3,
    terms.GTE3: terms.LTE3,
}
ORDERS = (terms.LT3, terms.LTE3, terms.GT3, terms.GTE3)


def stated(term: Term) -> bool:
    """Whether the shared encoding states the operator at the root of the scalar
    `term` exactly, as `Encoder.scalar` does; any other goes to the owner's policy
    (design/generate.md §2)."""
    match term:
        case (
            BVar()
            | FVar()
            | Attr()
            | Const()
            | Null()
            | And3()
            | Or3()
            | Not3()
            | IsNull()
            | NullSafeEQ()
            | Compare3()
            | Case()
            | At()
        ):
            return True
        case Cast(arg=arg, sort=sort) | TryCast(arg=arg, sort=sort):
            return fits_sort(arg.sort, sort)
        case Neg() | Arithmetic():
            return _exact(term.sort)
    return False


def _key_sorts(sort: Sort) -> tuple[ScalarSort, ...]:
    """The sorts of the columns of a map's key: a row's, or a scalar's one."""
    if isinstance(sort, TupleSort):
        return sort.columns
    assert isinstance(sort, ScalarSort)
    return (sort,)


def _key_parts(key: object) -> tuple[object, ...]:
    """A map's key value column by column: a row's items, or a scalar alone."""
    return key if isinstance(key, tuple) else (key,)


def _exact(sort: Sort) -> bool:
    """Whether arithmetic on `sort` is exact, as on `Int` and `Decimal`."""
    return isinstance(sort, IntSort | DecimalSort)


def unify(s: Solver[T], a: Pair[T], b: Pair[T]) -> tuple[T, T]:
    """The values of `a` and `b` in one kind: an integer beside a real becomes a
    real."""
    if a.kind is b.kind:
        return a.value, b.value
    if {a.kind, b.kind} == {Kind.INT, Kind.REAL}:
        x = s.to_real(a.value) if a.kind is Kind.INT else a.value
        y = s.to_real(b.value) if b.kind is Kind.INT else b.value
        return x, y
    raise TypeError(f"cannot compare {a.kind} with {b.kind}")
