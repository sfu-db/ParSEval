"""`context`: a target's context, the path condition of one branch along its
decision's shortest path, built when the branch is proposed (design/generate.md §6.1),
bound at a witness of its path on a database that reaches it (§5.3, §6.1), the counts
it compares with constants (§6.2), and the paths it is built from."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from parseval.generate.decisions.outcomes import Branch
from parseval.ir.binding import dangling, rename, replaced, shift
from parseval.ir.eval import Database, Env, Evaluator, Params, Value
from parseval.ir.sorts import ScalarSort, Sort, TupleSort
from parseval.ir.specs import Schema, Table
from parseval.ir.structure import (
    addends,
    bound_value,
    classes,
    factors,
    nary,
    sigmas,
    summand_term,
)
from parseval.ir.terms import (
    Attr,
    BVar,
    Compare3,
    Const,
    Indicator,
    Lam,
    NullSafeEQ,
    Rel,
    Scalar,
    Squash,
    Term,
    Tuple,
    UMul,
)
from parseval.ir.terms import Count as CountOf
from parseval.ir.terms.base import per_term
from parseval.ir.values import literal


@dataclass(frozen=True, slots=True)
class Target:
    """A branch with its context: its path condition `‖Σ_x path(x)·outcome(x)‖`, a
    closed U term (§6.1). A path's reach has no branch (§5.3)."""

    branch: Branch | None
    condition: Term


def joined(first: Target, second: Target) -> Target:
    """`second` with its path condition joined to `first`'s, `‖Σ_x f‖·‖Σ_y g‖` as
    `‖Σ_x Σ_y f·g‖`: a database covers it where it covers both (§5.1)."""
    xs, fs = _summand(first.condition)
    ys, gs = _summand(second.condition)
    found = [shift(f, len(ys)) for f in fs] + list(gs)
    return replace(second, condition=Squash(summand_term((*xs, *ys), found)))


def _summand(condition: Term) -> tuple[tuple[Sort, ...], list[Term]]:
    """The binders and factors of the path condition `‖Σ_x f‖`."""
    match condition:
        case Squash(arg=arg):
            sorts, body = sigmas(arg)
            return tuple(sorts), list(factors(body))
    raise TypeError(f"not a path condition: {condition}")


# ---- paths ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Level:
    """One step of a path: the binders it adds, outermost first, and its factors,
    read under them."""

    sorts: tuple[Sort, ...]
    factors: tuple[Term, ...]


Path = tuple[Level, ...]


def flat(path: Path) -> tuple[tuple[Sort, ...], tuple[Term, ...]]:
    """The binders of every level of `path`, outermost first, and the factors of
    every level, each shifted past the binders of the levels after its own: all read
    under every binder."""
    sorts = tuple(s for level in path for s in level.sorts)
    found: list[Term] = []
    seen = 0
    for level in path:
        seen += len(level.sorts)
        found.extend(shift(f, len(sorts) - seen) for f in level.factors)
    return sorts, tuple(found)


def path_condition(path: Path) -> Term:
    """`‖Σ_x f₁·…·fₖ‖` over the binders and factors of every level (`flat`)."""
    return Squash(summand_term(*flat(path)))


def binder_count(path: Path) -> int:
    """The number of binders along `path`."""
    return sum(len(level.sorts) for level in path)


def flattened(
    sorts: Sequence[Sort], found: Sequence[Term]
) -> tuple[tuple[Sort, ...], list[Term]]:
    """The binders and factors of a path condition's summand with every squash factor
    of one summand flattened into it: under the path condition's own squash,
    `‖Σ_x f·‖Σ_y g‖‖ = ‖Σ_x Σ_y f·g‖`, so `y` joins the path's binders and its rows
    are path rows (§6.1)."""
    binders, pending = list(sorts), list(found)
    while True:
        for f in pending:
            match f:
                case Squash(arg=arg) if len(addends(arg)) == 1:
                    inner, body = sigmas(arg)
                    rest = [shift(g, len(inner)) for g in pending if g is not f]
                    pending = rest + list(factors(body))
                    binders.extend(inner)
                    break
        else:
            return tuple(binders), pending


def read_context(condition: Term) -> Term:
    """A target's context with what its outcome reads (§6.5): its own summand, its
    squashes flattened, without each definition `[x ≡ v]` no other factor reads and
    the binders only those bind, a query's output columns, which the evaluator
    computes after solving."""
    match condition:
        case Squash(arg=arg):
            pass
        case _:
            raise TypeError(f"not a path condition: {condition}")
    sorts, body = sigmas(arg)
    sorts, own = flattened(sorts, factors(body))
    width = len(sorts)
    kept = _read(own, width)
    used = sorted(frozenset().union(*map(dangling, kept)) & set(range(width)))
    index = {old: new for new, old in enumerate(used)}
    binders = [sorts[width - 1 - i] for i in reversed(used)]
    return Squash(summand_term(binders, [rename(f, index) for f in kept]))


def _read(found: Sequence[Term], width: int) -> list[Term]:
    """The factors among `found`, those of a summand with `width` binders, that its
    outcome reads: every factor but a definition `[x ≡ v]`, and a definition when a
    factor the outcome reads reads `x`. Of two factors that define one `x`, the first
    is its definition and the second a condition, that the two values are equal: an
    outcome `[x IS NULL]` beside `[x ≡ v]`."""
    defines: dict[Term, int] = {}
    defined: set[int] = set()
    for f in found:
        for i in range(width):
            if bound_value(f, i) is not None:
                if i not in defined:
                    defines[f] = i
                    defined.add(i)
                break
    kept = [f for f in found if f not in defines]
    reads = frozenset().union(*(dangling(f) for f in kept))
    pending = dict(defines)
    while True:
        more = [f for f, i in pending.items() if i in reads]
        if not more:
            break
        for f in more:
            del pending[f]
            reads |= dangling(f)
    return [f for f in found if f not in pending]


def witness(path: Path, database: Database, params: Params) -> Env | None:
    """The first binding of `path`'s flattened binders where every factor of `path`
    holds on `database`, by the evaluator's join; None where `database` does not
    reach `path` (§5.3)."""
    sorts, found = flattened(*flat(path))
    product = nary(UMul, list(found))
    evaluator = Evaluator(database, params)
    for env, _ in evaluator.near(product, (), len(sorts), frozenset()):
        return env
    return None


def bound(path: Path, outcome: Path, at: Env, schema: Schema) -> Term | None:
    """The context of `outcome`'s levels after `path`, bound at `path`'s witness `at`:
    `‖Σ_{x_S} Π f[β/x_B]‖` over the outcome's factors, the path's that read a binder
    of the slice `S`, and the table atoms of the others, every other binder replaced
    by its value at `at`; None when no table atom binds a binder outside the slice,
    so that the witness keeps no row (§6.1)."""
    sorts, found = flattened(*flat(path))
    added = tuple(s for level in outcome for s in level.sorts)
    _, every = flat((*path, *outcome))
    own_count = sum(len(level.factors) for level in outcome)
    lifted = len(sorts) - binder_count(path)
    # The outcome's factors read the path's binders past the flattened ones.
    own = [shift(f, lifted, len(added)) for f in every[len(every) - own_count :]]
    wide = (*sorts, *added)
    found_all = [shift(f, len(added)) for f in found] + own
    kept = _slice(wide, found_all, own, len(added), schema)
    width = len(wide)
    values: dict[Term, Term] = {}
    for p, value in enumerate(at):
        i = width - 1 - p
        if i not in kept:
            values.update(_valued(BVar(i, wide[p]), value))
    if not any(_bound_row(f, kept) for f in found_all):
        return None
    order = sorted(kept, reverse=True)
    renumbered = {i: len(order) - 1 - k for k, i in enumerate(order)}
    # The outcome's factors always; the bound rows' table atoms hold on the
    # database, and are the rows a reading binds to (§6.3).
    path_count = len(found_all) - len(own)
    body = [
        rename(replaced(f, values), renumbered)
        for k, f in enumerate(found_all)
        if k >= path_count or dangling(f) & kept or _bound_row(f, kept)
    ]
    return Squash(summand_term([wide[width - 1 - i] for i in order], body))


def _bound_row(f: Term, kept: frozenset[int]) -> bool:
    """Whether `f` is the table atom of a binder outside the slice `kept`."""
    match f:
        case Rel(arg=BVar(index=i)):
            return i not in kept
    return False


def _slice(
    sorts: Sequence[Sort],
    found: Sequence[Term],
    own: Sequence[Term],
    added: int,
    schema: Schema,
) -> frozenset[int]:
    """The slice of a context over `sorts` with the factors `found`, `own` its
    outcome's, which adds the innermost `added` binders: those binders, the binders
    read, through the definitions, by the outcome's factors that read none of them,
    each binder whose definition reads the slice, and those that a key of a slice
    row frees (`_new_key`) (§6.1)."""
    width = len(sorts)
    substituted = Substitution(_definitions(found))
    found_slice = set(range(added))
    for f in own:
        reads = dangling(f) | dangling(substituted(f))
        # A factor over binders the outcome adds is met by them beside the bound
        # values; one over the path's alone is met only by changing them.
        if not reads & frozenset(range(added)):
            found_slice |= reads
    rows = {
        f.arg.index: schema.table(f.table)
        for f in found
        if isinstance(f, Rel) and isinstance(f.arg, BVar)
    }
    by_cell = {m: c for c in classes(found) for m in c}
    while True:
        grown = set(found_slice)
        for i in range(width):
            if i in grown:
                continue
            for f in found:
                value = bound_value(f, i)
                if value is not None and dangling(value) & grown:
                    grown.add(i)
                    break
        for i in list(grown):
            table = rows.get(i)
            if table is not None:
                grown |= _new_key(BVar(i, sorts[width - 1 - i]), table, by_cell, grown)
        if grown == found_slice:
            return frozenset(found_slice)
        found_slice = grown


def _new_key(
    row: BVar, table: Table, by_cell: Mapping[Term, Sequence[Term]], kept: set[int]
) -> set[int]:
    """The binders outside `kept` to free so that each key of the slice row `row`,
    of `table`, is new in one column: none when a column's class holds no other
    binder, else those of the column whose class holds the fewest; a column held
    equal to a constant is never new (§6.1)."""
    freed: set[int] = set()
    for key in table.key_columns:
        choices: list[frozenset[int]] = []
        for j in key:
            cell = Attr(row, j)
            members = by_cell.get(cell, (cell,))
            if any(not dangling(m) for m in members):
                continue
            others = frozenset(b for m in members for b in dangling(m)) - kept
            if not others:
                break
            choices.append(others)
        else:
            if choices:
                freed |= min(choices, key=len)
    return freed


def _valued(variable: BVar, value: Value) -> dict[Term, Term]:
    """The variable, and each of its columns, as the literals of `value`."""
    match variable.sort:
        case TupleSort(columns=columns):
            assert isinstance(value, tuple)
            cells = [literal(v, c) for v, c in zip(value, columns)]
            found: dict[Term, Term] = {
                Attr(variable, j): cell for j, cell in enumerate(cells)
            }
            found[variable] = Tuple(tuple(cells))
            return found
        case ScalarSort() as sort:
            return {variable: literal(value, sort)}
    raise TypeError(f"no literal of {variable.sort!r}")


def resolved(term: Term, found: Sequence[Term]) -> Term:
    """`term` read through the definitions among `found`, outside every `λ`: `A` for
    `x.j` under `[x ≡ (…, A, …)]`, `v` for `x` under `[x ≡ v]`."""
    return Substitution(_definitions(found))(term)


def sized(found: Sequence[Term]) -> frozenset[Term]:
    """The `COUNT(B)`s the factors `found` of one summand compare with an integer
    constant, directly or through a definition, and read no other way: their
    comparisons the rows opened decide (§6.2, §7.5). A definition is read through
    the factors that read what it defines."""
    substituted = Substitution(_definitions(found))
    compared: set[Term] = set()
    other: set[Term] = set()
    for f in found:
        if _defines(f) is None:
            some, rest = _counts(substituted(f))
            compared |= some
            other |= rest
    return frozenset(compared - other)


@per_term
def _counts(term: Term) -> tuple[frozenset[Term], frozenset[Term]]:
    """The counts `term` compares with a constant (`compared_count`), and those it
    reads any other way."""
    found = compared_count(term)
    if found is not None:
        count, _ = found
        compared, other = _within(count.children)
        return compared | {count}, other
    compared, other = _within(term.children)
    if isinstance(term, CountOf):
        other |= {term}
    return compared, other


def _within(terms: Sequence[Term]) -> tuple[frozenset[Term], frozenset[Term]]:
    """`_counts` of each of `terms`, together."""
    found = [_counts(t) for t in terms]
    return (
        frozenset().union(*(c for c, _ in found)),
        frozenset().union(*(o for _, o in found)),
    )


def compared_count(cond: Term) -> tuple[Term, Term] | None:
    """The `COUNT` one side of the comparison `cond` is (`count_of`), where the other
    side is a constant, an integer as the count's sort asks, with that side; None
    for any other term (§6.2)."""
    match cond:
        case Compare3(left=left, right=right) | NullSafeEQ(left=left, right=right):
            for side, other in ((left, right), (right, left)):
                count = count_of(side)
                if count is not None and isinstance(other, Const):
                    return count, side
    return None


def _defines(f: Term) -> tuple[int, Term] | None:
    """The variable a definition `[x ≡ v]` binds and its value; None for any other
    factor."""
    match f:
        case (
            Indicator(cond=NullSafeEQ(left=BVar(index=i), right=value))
            | Indicator(cond=NullSafeEQ(left=value, right=BVar(index=i)))
        ):
            return i, value
    return None


def _definitions(found: Sequence[Term]) -> dict[int, Term]:
    """The value each definition among `found` gives its variable, the first one."""
    defined: dict[int, Term] = {}
    for f in found:
        found_definition = _defines(f)
        if found_definition is not None:
            defined.setdefault(*found_definition)
    return defined


class Substitution:
    """A term read through the definitions, outside every `λ`, where the summand's
    indices are read: `A` for `x.j` under `[x ≡ (…, A, …)]`, `v` for `x` under
    `[x ≡ v]`; each subterm read once. One call's state."""

    def __init__(self, definitions: Mapping[int, Term]) -> None:
        self._definitions = definitions
        self._done: dict[Term, Term] = {}

    def __call__(self, term: Term) -> Term:
        found = self._done.get(term)
        if found is None:
            found = self._done[term] = self._read(term)
        return found

    def _read(self, term: Term) -> Term:
        match term:
            case Attr(row=BVar(index=i), index=j):
                match self._definitions.get(i):
                    case Tuple(items=items):
                        return self(items[j])
                return term
            case BVar(index=i) if i in self._definitions:
                return self(self._definitions[i])
        if not term.children or isinstance(term, Lam):
            return term
        return term.rebuild([self(c) for c in term.children])


def count_of(term: Term) -> Term | None:
    """The `COUNT` that `term` is: itself, or the one value of a scalar subquery of
    it, `(SELECT COUNT(*) …)`."""
    match term:
        case CountOf():
            return term
        case Scalar(
            bag=Lam(
                body=Indicator(
                    cond=NullSafeEQ(
                        left=BVar(index=0), right=Tuple(items=(CountOf() as c,))
                    )
                )
            )
        ):
            return c
    return None
