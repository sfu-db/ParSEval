"""`formulas`: the CSP's fragment (design/generate.md §7.3): requirements over cells
compared with constants or each other and tested for NULL, string cells matched
against patterns, and tests, any other condition on one cell, rewritten exactly by
Kleene's tables as positive formulas of atoms."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import Enum

from parseval.generate.solving.cells import is_cell
from parseval.ir.eval import compare
from parseval.ir.sorts import (
    BOOL,
    BoolSort,
)
from parseval.ir.structure import column_pairs
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    NEQ3,
    And3,
    Compare3,
    Const,
    Indicator,
    IsNull,
    Not3,
    Null,
    NullSafeEQ,
    Or3,
    Term,
)
from parseval.ir.terms.base import memo, per_term
from parseval.ir.terms.strings import Like
from parseval.solver.encode import variables

Truth = bool | None  # an outcome of a condition: TRUE, FALSE or UNKNOWN (None)


class Op(Enum):
    """What an atom says of its cell."""

    NULL = "null"
    NOT_NULL = "not null"
    EQ = "="  # not NULL and equal to the value
    NE = "!="  # not NULL and different from it
    DISTINCT = "distinct"  # NULL, or different from the value
    LT = "<"
    LE = "<="
    GT = ">"
    GE = ">="
    SAME = "same"  # equal to another cell, both not NULL
    APART = "apart"  # different from another cell, both not NULL
    LIKE = "like"  # not NULL, matching the value `(pattern, fold)`
    UNLIKE = "unlike"  # not NULL, not matching it
    TEST = "test"  # the condition `(cell, term, outcome)` of this one cell has outcome


@dataclass(frozen=True, slots=True)
class Atom:
    cell: Term
    op: Op
    value: object = None  # a constant, or the other cell of SAME and APART


@dataclass(frozen=True, slots=True)
class Conjunction:
    items: tuple[Formula, ...]


@dataclass(frozen=True, slots=True)
class Disjunction:
    items: tuple[Formula, ...]


Formula = bool | Atom | Conjunction | Disjunction

_COMPARE: dict[type[Compare3], Op] = {
    EQ3: Op.EQ,
    NEQ3: Op.NE,
    LT3: Op.LT,
    LTE3: Op.LE,
    GT3: Op.GT,
    GTE3: Op.GE,
}
_KIND = {op: kind for kind, op in _COMPARE.items()}
_NEGATE = {Op.EQ: Op.NE, Op.NE: Op.EQ, Op.LT: Op.GE, Op.LE: Op.GT, Op.GT: Op.LE}
_NEGATE[Op.GE] = Op.LT
_FLIP = {Op.EQ: Op.EQ, Op.NE: Op.NE, Op.LT: Op.GT, Op.LE: Op.GE, Op.GT: Op.LT}
_FLIP[Op.GE] = Op.LE


@per_term
def in_fragment(requirement: Term) -> bool:
    """Whether the CSP decides `requirement`, a `[b]`: `truth` states it."""
    match requirement:
        case Indicator(cond=cond):
            return truth(cond, True) is not None
    return False


@per_term
def cell_tested(t: Term) -> Term | None:
    """The cell of `t` when `t` is a test (§7.3): a Boolean leaf that the fragment's
    atoms do not state, whose only input is one cell; None otherwise."""
    if t.sort != BOOL or isinstance(t, And3 | Or3 | Not3 | Const | Null):
        return None
    if _atom(t):
        return None
    found = variables(t)
    return next(iter(found)) if len(found) == 1 else None


@per_term
def _atom(t: Term) -> bool:
    """Whether the Boolean leaf `t` is an atom of the fragment."""
    match t:
        case IsNull(arg=arg):
            return _operand(arg) or (arg.sort == BOOL and truth(arg, True) is not None)
        case Compare3(left=left, right=right) if type(t) in _COMPARE:
            if not (_operand(left) and _operand(right)):
                return False
            return not (is_cell(left) and is_cell(right)) or isinstance(t, EQ3 | NEQ3)
        case NullSafeEQ(left=left, right=right):
            return all(
                _operand(a) and _operand(b) for a, b in column_pairs(left, right)
            )
        case Like(arg=arg, pattern=Const()):
            return is_cell(arg)
    return is_cell(t) and t.sort == BOOL


def _operand(t: Term) -> bool:
    return is_cell(t) or isinstance(t, Const | Null)


def truth(t: Term, outcome: Truth) -> Formula | None:
    """The atoms under which the Boolean `t` has `outcome`, by Kleene's tables; a
    test is one atom of its cell. None when `t` is outside the fragment: this is
    the fragment's one definition. Computed once per term and outcome, as a
    requirement shares its subterms (§7.3)."""
    return memo(t, (truth, outcome), lambda: _truth(t, outcome))


def _truth(t: Term, outcome: Truth) -> Formula | None:
    cell = cell_tested(t)
    if cell is not None:
        return Atom(cell, Op.TEST, (cell, t, outcome))
    match t:
        case Const(sort=BoolSort(), value=v):
            return outcome is v
        case Null(sort=BoolSort()):
            return outcome is None
        case And3(args=args):
            return _junction(args, outcome, False, True)
        case Or3(args=args):
            return _junction(args, outcome, True, False)
        case Not3(arg=arg):
            return truth(arg, None if outcome is None else not outcome)
    if not _atom(t):
        return None
    match t:
        case IsNull(arg=arg):
            return _is_null(arg, outcome)
        case Compare3(left=left, right=right):
            return _compare(_COMPARE[type(t)], left, right, outcome)
        case Like(arg=arg, pattern=Const(value=str(pattern)), fold=fold):
            match outcome:
                case None:
                    return Atom(arg, Op.NULL)
                case True:
                    return Atom(arg, Op.LIKE, (pattern, fold))
            return Atom(arg, Op.UNLIKE, (pattern, fold))
        case NullSafeEQ(left=left, right=right):
            same = all_of(_same(a, b) for a, b in column_pairs(left, right))
            match outcome:
                case True:
                    return same
                case False:
                    return any_of(_distinct(a, b) for a, b in column_pairs(left, right))
            return False
    match outcome:  # a Boolean cell
        case None:
            return Atom(t, Op.NULL)
    return Atom(t, Op.EQ, outcome is True)


def _junction(
    args: Sequence[Term], outcome: Truth, absorbing: Truth, neutral: Truth
) -> Formula | None:
    """`And3` (absorbing FALSE) or `Or3` (absorbing TRUE) with `outcome`; None when
    an argument is outside the fragment."""
    if outcome is absorbing:
        found = _each(args, absorbing)
        return None if found is None else any_of(found)
    if outcome is neutral:
        found = _each(args, neutral)
        return None if found is None else all_of(found)
    kept, unknown = _each(args, neutral), _each(args, None)
    if kept is None or unknown is None:
        return None
    not_absorbing = [any_of(pair) for pair in zip(kept, unknown)]
    return all_of((*not_absorbing, any_of(unknown)))


def _each(args: Sequence[Term], outcome: Truth) -> list[Formula] | None:
    """`truth` of each of `args` with `outcome`; None when one is outside."""
    found: list[Formula] = []
    for a in args:
        f = truth(a, outcome)
        if f is None:
            return None
        found.append(f)
    return found


def _is_null(arg: Term, outcome: Truth) -> Formula | None:
    if outcome is None:
        return False
    null = outcome is True
    match arg:
        case Const():
            return not null
        case Null():
            return null
    if is_cell(arg):
        return Atom(arg, Op.NULL if null else Op.NOT_NULL)
    if null:
        return truth(arg, None)
    true, false = truth(arg, True), truth(arg, False)
    if true is None or false is None:
        return None
    return any_of((true, false))


def _compare(op: Op, left: Term, right: Term, outcome: Truth) -> Formula:
    if not is_cell(left):
        if not is_cell(right):
            return _constants(op, left, right, outcome)
        return _compare(_FLIP[op], right, left, outcome)
    if isinstance(right, Null):
        return outcome is None
    if outcome is None:
        nulls = [Atom(left, Op.NULL)]
        if is_cell(right):
            nulls.append(Atom(right, Op.NULL))
        return any_of(nulls)
    if outcome is False:
        op = _NEGATE[op]
    if is_cell(right):
        link = Op.SAME if op is Op.EQ else Op.APART
        return all_of(
            (Atom(left, Op.NOT_NULL), Atom(right, Op.NOT_NULL), Atom(left, link, right))
        )
    assert isinstance(right, Const)
    return Atom(left, op, right.value)


def _constants(op: Op, left: Term, right: Term, outcome: Truth) -> bool:
    if isinstance(left, Null) or isinstance(right, Null):
        return outcome is None
    assert isinstance(left, Const) and isinstance(right, Const)
    return outcome is compare(_KIND[op], left.value, right.value)


def _same(a: Term, b: Term) -> Formula:
    """`a ≡ b`: both NULL, or both not NULL and equal."""
    if not is_cell(a):
        a, b = b, a
    match b:
        case Null():
            return is_cell(a) and Atom(a, Op.NULL) or isinstance(a, Null)
        case Const(value=v):
            return Atom(a, Op.EQ, v) if is_cell(a) else a == b
    return any_of(
        (
            all_of((Atom(a, Op.NULL), Atom(b, Op.NULL))),
            all_of((Atom(a, Op.NOT_NULL), Atom(b, Op.NOT_NULL), Atom(a, Op.SAME, b))),
        )
    )


def _distinct(a: Term, b: Term) -> Formula:
    """`a ≢ b`."""
    if not is_cell(a):
        a, b = b, a
    match b:
        case Null():
            return Atom(a, Op.NOT_NULL) if is_cell(a) else not isinstance(a, Null)
        case Const(value=v):
            return Atom(a, Op.DISTINCT, v) if is_cell(a) else a != b
    return any_of(
        (
            all_of((Atom(a, Op.NULL), Atom(b, Op.NOT_NULL))),
            all_of((Atom(a, Op.NOT_NULL), Atom(b, Op.NULL))),
            all_of((Atom(a, Op.NOT_NULL), Atom(b, Op.NOT_NULL), Atom(a, Op.APART, b))),
        )
    )


def all_of(items: Iterator[Formula] | Sequence[Formula]) -> Formula:
    found: list[Formula] = []
    for item in items:
        if item is False:
            return False
        if item is not True:
            found.extend(item.items if isinstance(item, Conjunction) else (item,))
    return (
        True
        if not found
        else found[0]
        if len(found) == 1
        else Conjunction(tuple(found))
    )


def any_of(items: Iterator[Formula] | Sequence[Formula]) -> Formula:
    found: list[Formula] = []
    for item in items:
        if item is True:
            return True
        if item is not False:
            found.extend(item.items if isinstance(item, Disjunction) else (item,))
    found = _merged(found)
    return (
        False
        if not found
        else found[0]
        if len(found) == 1
        else Disjunction(tuple(found))
    )


def _merged(options: list[Formula]) -> list[Formula]:
    """`x IS NULL ∨ x ≠ c` as one atom, `x` DISTINCT from `c`: a key apart from a
    fixed row's is then a value excluded, not a choice."""
    nulls = {o.cell for o in options if isinstance(o, Atom) and o.op is Op.NULL}
    found: list[Formula] = []
    for o in options:
        if isinstance(o, Atom) and o.op is Op.NE and o.cell in nulls:
            found.append(Atom(o.cell, Op.DISTINCT, o.value))
        else:
            found.append(o)
    merged = {o.cell for o in found if isinstance(o, Atom) and o.op is Op.DISTINCT}
    return [
        o
        for o in found
        if not (isinstance(o, Atom) and o.op is Op.NULL and o.cell in merged)
    ]


def holds(op: Op, a: object, b: object) -> bool:
    """Whether the comparison `op` holds between the values `a` and `b`, by the
    evaluator's comparison."""
    return compare(_KIND[op], a, b) is True  # type: ignore[arg-type]
