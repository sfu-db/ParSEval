"""`symbols`: the values of the concolic domain that read an input (design/generate.md
§4.1, §6.5). A **symbol** is a scalar's term over the inputs beside its current value;
a **count** `c + Σᵢ nᵢ·[φᵢ]` is a multiplicity over Boolean symbols, naturals `c` and
`nᵢ`, `[φ]` Iverson's bracket. A value that reads no input is a plain value: the
evaluator's own, a natural for a multiplicity. The U operators keep a count's form, so
the logic a multiplicity encodes stays logic: a product of brackets is the bracket of
the conjunction, `‖·‖` the bracket of the disjunction, `UNot` that of the conjunction
of the negations. A count is a number only where the query reads one, and there `[φ]`
is `CASE WHEN φ THEN 1 ELSE 0 END`. An operation's value is the evaluator's step on
its arguments' current values (`operation`), so a symbol's two halves never
disagree."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TypeVar

from parseval.ir.eval import Value, operation
from parseval.ir.sorts import BOOL, INT, ScalarSort, Sort, TupleSort
from parseval.ir.terms import GTE3, Add, And3, Case, IsNull, Mul, Not3, Or3, Sub, Term
from parseval.ir.terms import Tuple as TupleTerm
from parseval.ir.values import exact_literal


@dataclass(frozen=True, slots=True, eq=False)
class Symbol:
    """A scalar that reads an input: its `term` over the inputs and its current
    `value`. Two symbols are one key where their terms are one term, which means the
    same under every input; SQL equality is an `EQ3` term. It has no Python truth."""

    term: Term
    value: Value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Symbol) and other.term is self.term

    def __hash__(self) -> int:
        return hash(self.term)

    def __bool__(self) -> bool:
        raise TypeError("a symbol has no Python truth: read `.value`, keep `.term`")


def reads(value: Value) -> bool:
    """Whether `value` reads an input: a symbol, a count, or a row holding one."""
    if isinstance(value, Symbol | Count):
        return True
    return type(value) is tuple and any(reads(v) for v in value)


def current(value: Value) -> Value:
    """`value` at the inputs' current values."""
    match value:
        case Symbol(value=found):
            return found
        case Count():
            return value.value
        case tuple():
            return tuple(current(v) for v in value) if reads(value) else value
    return value


def term_of(value: Value, sort: Sort) -> Term | None:
    """The term of a scalar or row `value` of `sort`: a symbol's own, a row of its
    items' terms, a plain value's literal; None for a plain value no literal holds, an
    infinite float or a decimal past its precision."""
    match value:
        case Symbol(term=term):
            return term
        case tuple():
            assert isinstance(sort, TupleSort)
            items = [term_of(v, s) for v, s in zip(value, sort.columns)]
            if any(t is None for t in items):
                return None
            return TupleTerm(tuple(t for t in items if t is not None))
    assert isinstance(sort, ScalarSort)
    return exact_literal(value, sort)


def known(value: Value, sort: Sort) -> Term:
    """`term_of` a value its operations made: a symbol, a count's number, or a plain
    value of a sort with a literal for it."""
    found = term_of(value, sort)
    assert found is not None, f"no literal of {sort} holds {value!r}"
    return found


def result(term: Term, args: Sequence[Value], value: Value) -> Value:
    """`value`, the value of `term`'s operator at its arguments `args`: plain where a
    plain argument decides it alone, FALSE in an AND or TRUE in an OR, else the
    symbol of `term`."""
    match term:
        case And3() if any(a is False for a in args):
            return value
        case Or3() if any(a is True for a in args):
            return value
    return Symbol(term, value)


def operated(term: Term, args: Sequence[Value]) -> Value:
    """The operation `term`, built over the terms of `args`, which read no parameter:
    plain where no argument reads an input (`result`)."""
    if not any(reads(a) for a in args):
        return operation(term, tuple(args), None)
    return result(term, args, operation(term, tuple(current(a) for a in args), None))


# ---- Boolean symbols ------------------------------------------------------------


def conjunction(args: Iterable[Value]) -> Value:
    """`AND` of `args`, three-valued; a TRUE argument left out."""
    kept = [a for a in args if a is not True]
    if any(a is False for a in kept):
        return False
    if len(kept) <= 1:
        return kept[0] if kept else True
    return operated(And3(tuple(known(a, BOOL) for a in kept)), kept)


def disjunction(args: Iterable[Value]) -> Value:
    """`OR` of `args`, three-valued; a FALSE argument left out."""
    kept = [a for a in args if a is not False]
    if any(a is True for a in kept):
        return True
    if len(kept) <= 1:
        return kept[0] if kept else False
    return operated(Or3(tuple(known(a, BOOL) for a in kept)), kept)


def negation(a: Value) -> Value:
    """`NOT a`, three-valued."""
    return operated(Not3(known(a, BOOL)), (a,))


def is_null(a: Value, sort: ScalarSort) -> Value:
    """`a IS NULL`."""
    return operated(IsNull(known(a, sort)), (a,))


def not_true(a: Value) -> Value:
    """`a IS NOT TRUE`: FALSE or UNKNOWN."""
    return disjunction((negation(a), is_null(a, BOOL)))


def ite(condition: Value, then: Value, otherwise: Value, sort: ScalarSort) -> Value:
    """`CASE WHEN condition THEN then ELSE otherwise END`: the arm the condition
    selects; plain where the condition is, or both arms are one term."""
    if not isinstance(condition, Symbol):
        return then if condition is True else otherwise
    chosen = then if condition.value is True else otherwise
    a, b = known(then, sort), known(otherwise, sort)
    if a is b:
        return then
    return Symbol(Case(((condition.term, a),), b), current(chosen))


def weight(condition: Value) -> Value:
    """`CASE WHEN condition THEN 1 ELSE 0 END`: how often a condition counts."""
    return ite(condition, 1, 0, INT)


def plus(a: Value, b: Value) -> Value:
    """`a + b` on integers."""
    return operated(Add(known(a, INT), known(b, INT)), (a, b))


def minus(a: Value, b: Value) -> Value:
    """`a - b` on integers."""
    return operated(Sub(known(a, INT), known(b, INT)), (a, b))


def times(a: Value, n: int) -> Value:
    """`a * n` on integers."""
    return a if n == 1 else operated(Mul(known(a, INT), known(n, INT)), (a, n))


def at_least(a: Value, j: int) -> Value:
    """`a >= j` on integers."""
    return operated(GTE3(known(a, INT), known(j, INT)), (a, j))


_T = TypeVar("_T")


def balanced(combine: Callable[[_T, _T], _T], items: Sequence[_T]) -> _T:
    """`items` combined pairwise into a balanced tree, so that a term's depth grows
    with the logarithm of their number."""
    if len(items) == 1:
        return items[0]
    middle = len(items) // 2
    return combine(balanced(combine, items[:middle]), balanced(combine, items[middle:]))


# ---- counts ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Count:
    """`constant + Σ n·[φ] + Σ w·t·[g]` over `parts`, each `n > 0` and `φ` a Boolean
    symbol, and `terms`, each `w > 0`, `t` an integer symbol never negative, a group's
    multiplicity or a product of them, and `g` its guard, TRUE or a Boolean symbol: a
    bracket times a term stays logic in its guard (§6.5). It has a part or a term: a
    multiplicity no input decides is a natural, never a count, so a count is truthy,
    some input may make it positive."""

    constant: int
    parts: tuple[tuple[int, Symbol], ...]
    terms: tuple[tuple[int, Symbol, Value], ...] = ()

    @property
    def value(self) -> int:
        """The multiplicity under the inputs' current values."""
        logic = sum(n for n, cond in self.parts if cond.value is True)
        counted = sum(w * t.value for w, t, g in self.terms if current(g) is True)
        return self.constant + logic + counted

    def __bool__(self) -> bool:
        return True

    def __add__(self, other: Multiplicity) -> Multiplicity:
        return total((self, other))

    def __radd__(self, other: Multiplicity) -> Multiplicity:
        return total((other, self))

    def __mul__(self, other: Multiplicity) -> Multiplicity:
        return product(self, other)

    def __rmul__(self, other: Multiplicity) -> Multiplicity:
        return product(other, self)


Multiplicity = int | Count


def bracket(cond: Value) -> Multiplicity:
    """`[cond]`: `1` where `cond` is TRUE, else `0`."""
    if isinstance(cond, Symbol):
        return Count(0, ((1, cond),))
    return 1 if cond is True else 0


def integer(value: Value) -> Multiplicity:
    """A multiplicity that is the integer `value`, never negative: a natural, or the
    count of one term."""
    if isinstance(value, Symbol):
        return Count(0, (), ((1, value, True),))
    assert isinstance(value, int)
    return value


def total(counts: Iterable[Multiplicity]) -> Multiplicity:
    """The sum of `counts`; brackets of one condition, and terms that are one term,
    add their coefficients."""
    parts: dict[Term, tuple[int, Symbol]] = {}
    terms: dict[tuple[Term, object], tuple[int, Symbol, Value]] = {}
    c = 0
    for count in counts:
        if isinstance(count, int):
            c += count
            continue
        c += count.constant
        for n, cond in count.parts:
            k, _ = parts.get(cond.term, (0, cond))
            parts[cond.term] = (k + n, cond)
        for w, t, g in count.terms:
            key = (t.term, g.term if isinstance(g, Symbol) else g)
            v, _, _ = terms.get(key, (0, t, g))
            terms[key] = (v + w, t, g)
    if not parts and not terms:
        return c
    return Count(c, tuple(parts.values()), tuple(terms.values()))


def product(a: Multiplicity, b: Multiplicity) -> Multiplicity:
    """`a · b`, distributed: `[φ]·[ψ] = [φ ∧ ψ]`, a term times a bracket or a term the
    term of their product; linear in the parts and terms of each."""
    if isinstance(a, int) and isinstance(b, int):
        return a * b
    if isinstance(a, int) or isinstance(b, int):
        k, count = (a, b) if isinstance(a, int) else (b, a)
        assert isinstance(k, int) and isinstance(count, Count)
        return _scaled(count, k)
    found: list[Multiplicity] = [
        a.constant * b.constant,
        _scaled(Count(0, b.parts, b.terms), a.constant),
        _scaled(Count(0, a.parts, a.terms), b.constant),
    ]
    for n, phi in a.parts:
        for m, psi in b.parts:
            both = phi if phi.term is psi.term else conjunction((phi, psi))
            found.append(_scaled_bracket(both, n * m))
    guarded: list[tuple[int, Symbol, Value]] = []
    for left, right in ((a, b), (b, a)):
        for n, cond in left.parts:
            for w, t, g in right.terms:
                guarded.append((n * w, t, conjunction((cond, g))))
    for v, s, f in a.terms:
        for w, t, g in b.terms:
            product_term = _times_term(s, t)
            assert isinstance(product_term, Symbol)
            guarded.append((v * w, product_term, conjunction((f, g))))
    kept = tuple(e for e in guarded if e[2] is not False)
    return total([*found, Count(0, (), kept)] if kept else found)


def positive(a: Multiplicity) -> Value:
    """Whether `a > 0`: plain for a natural or a positive constant, else whether any
    addend is, every addend being never negative: the disjunction of its conditions
    and of `t > 0` for its terms."""
    if isinstance(a, int):
        return a > 0
    if a.constant > 0:
        return True
    return disjunction(
        [
            *(cond for _, cond in a.parts),
            *(conjunction((g, at_least(t, 1))) for _, t, g in a.terms),
        ]
    )


def squash(a: Multiplicity) -> Multiplicity:
    """`‖a‖ = [a > 0]`."""
    return bracket(positive(a))


def absent(a: Multiplicity) -> Multiplicity:
    """`UNot(a) = [a = 0]`: no addend positive."""
    return bracket(not_true(positive(a))) if isinstance(a, Count) else int(a == 0)


def monus(a: Multiplicity, b: Multiplicity) -> Multiplicity:
    """`a ∸ b = max(a − b, 0)`, an integer term."""
    if isinstance(a, int) and isinstance(b, int):
        return max(a - b, 0)
    difference = minus(number(a), number(b))
    return integer(ite(at_least(difference, 1), difference, 0, INT))


def least(a: Multiplicity, b: Multiplicity) -> Multiplicity:
    """`min(a, b)`, an integer term."""
    if isinstance(a, int) and isinstance(b, int):
        return min(a, b)
    x, y = number(a), number(b)
    return integer(ite(at_least(minus(y, x), 0), x, y, INT))


def at_most_one(a: Multiplicity) -> Value:
    """Whether `a ≤ 1`: with terms, as integers; else as logic, past a constant `1` no
    condition TRUE, else no two TRUE together and none TRUE whose coefficient is `2`
    or more (§6.5)."""
    if isinstance(a, int):
        return a <= 1
    if a.terms:
        return at_least(minus(1, number(a)), 0)
    if a.constant > 1:
        return False
    alone = [c for n, c in a.parts if n > 1 or a.constant == 1]
    single = [c for n, c in a.parts if n == 1 and a.constant == 0]
    kept = [not_true(c) for c in alone] + [
        not_true(conjunction((x, y)))
        for i, x in enumerate(single)
        for y in single[i + 1 :]
    ]
    return conjunction(kept)


def number(a: Multiplicity) -> Value:
    """`a` as an integer: `c + Σ n · CASE WHEN φ THEN 1 ELSE 0 END + Σ w·t`."""
    if isinstance(a, int):
        return a
    found = [times(weight(cond), n) for n, cond in a.parts]
    found.extend(times(ite(g, t, 0, INT), w) for w, t, g in a.terms)
    return balanced(plus, [a.constant, *found])


def _times_term(a: Value, b: Value) -> Value:
    """`a * b` on integers."""
    return operated(Mul(known(a, INT), known(b, INT)), (a, b))


def _scaled(a: Count, k: int) -> Multiplicity:
    if k == 0:
        return 0
    return Count(
        a.constant * k,
        tuple((n * k, c) for n, c in a.parts),
        tuple((w * k, t, g) for w, t, g in a.terms),
    )


def _scaled_bracket(cond: Value, k: int) -> Multiplicity:
    found = bracket(cond)
    return found * k if isinstance(found, int) else _scaled(found, k)
