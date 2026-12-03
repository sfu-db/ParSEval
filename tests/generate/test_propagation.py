"""Constraint propagation (design/generate.md §7.2–§7.3): equated cells become one
variable, requirements split into components, the CSP's answers are checked by the
evaluator, its *infeasible* is exact, it agrees with the solver on what is
satisfiable, and it gives cells no requirement equates different fresh values."""

from __future__ import annotations

from datetime import time

import pytest
from rst import SCHEMA
from seeded import seeded_params

from parseval.generate import parameters
from parseval.generate.instance.fresh import FreshValues
from parseval.generate.solving.cells import asks_null, classes
from parseval.generate.solving.encode import GeneratingEncoder
from parseval.generate.solving.formulas import cell_tested, in_fragment
from parseval.generate.solving.propagation import (
    Answer,
    Infeasible,
    Solved,
    Unsolved,
    environment,
    propagate,
)
from parseval.generate.solving.solution import Encodings, solve
from parseval.ir.eval import Value, evaluate_value
from parseval.ir.sorts import BOOL, DATE, INT, STRING, TIME, ScalarSort, TupleSort
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    NEQ3,
    Add,
    And3,
    Attr,
    BVar,
    Case,
    Cast,
    Const,
    Format,
    Indicator,
    IsNull,
    Like,
    Not3,
    Null,
    NullSafeEQ,
    Or3,
    Substr,
    Term,
    UninterpretedFunc,
)
from parseval.solver import Invalid, Kind, Valid, Z3Adapter
from parseval.solver.encode import components

PARAMS = seeded_params(0)
ROW = TupleSort((INT, INT, STRING, BOOL, DATE))
X, Y = BVar(0, ROW), BVar(1, ROW)
XA, XB, XS, XP, XD = (Attr(X, j) for j in range(5))
YA, YB, YS, YP, YD = (Attr(Y, j) for j in range(5))


def _encodings() -> Encodings:
    """A search's terms, as each test's one search has them (§7.4)."""
    return Encodings(Z3Adapter, SCHEMA)


def _fresh(sort: ScalarSort, taken: object) -> Value:
    assert hasattr(taken, "__contains__")
    return FreshValues(lambda _: ()).first(sort, taken)


def _propagate(requirements: list[Term]) -> Answer:
    return propagate(requirements, {}, PARAMS, {}, _fresh, frozenset())


def c(v: object) -> Const:
    return Const(v, STRING if isinstance(v, str) else INT)


def count(*conds: Term) -> Term:
    """`0 + Σ CASE WHEN φ THEN 1 ELSE 0 END`, as the machine counts rows (§6.5)."""
    found: Term = c(0)
    for cond in conds:
        found = Add(found, Case(((cond, c(1)),), c(0)))
    return found


def req(cond: Term) -> Term:
    return Indicator(cond)


# ---- classes and components -------------------------------------------------------


def test_equated_cells_are_one_variable_and_a_strict_equality_keeps_not_null() -> None:
    found = classes([req(EQ3(XA, YA)), req(NullSafeEQ(XB, YB)), req(GT3(YA, c(1)))])
    assert found.representative == {YA: XA, YB: XB}
    assert set(found.requirements) == {req(Not3(IsNull(XA))), req(GT3(XA, c(1)))}


def test_a_row_equated_with_a_row_equates_their_columns() -> None:
    found = classes([req(NullSafeEQ(X, Y))])
    assert found.representative == {Attr(Y, j): Attr(X, j) for j in range(5)}
    assert found.requirements == ()


def test_requirements_that_share_no_cell_are_apart() -> None:
    parts = components([req(GT3(XA, c(1))), req(LT3(YA, c(2))), req(EQ3(XA, XB))])
    assert sorted(map(len, parts)) == [1, 2]


# ---- the CSP ---------------------------------------------------------------------

SATISFIABLE = [
    ("a bound", [req(GT3(XA, c(3)))]),
    ("between", [req(GT3(XA, c(3))), req(LT3(XA, c(5)))]),
    ("unknown", [req(IsNull(GT3(XA, c(3))))]),
    ("false", [req(Not3(GT3(XA, c(3))))]),
    ("a disjunction", [req(Or3((EQ3(XA, c(1)), EQ3(XA, c(7))))), req(GT3(XA, c(3)))]),
    ("cells apart", [req(NEQ3(XA, XB)), req(EQ3(XA, c(2))), req(GT3(XB, c(1)))]),
    (
        "equal cells under both bounds",
        [req(GT3(XA, c(3))), req(LT3(XB, c(5))), req(EQ3(XA, XB))],
    ),
    ("a string", [req(EQ3(XS, c("ab")))]),
    ("a pattern", [req(Like(XS, c("Riverside%"), True))]),
    ("a pattern missed", [req(Not3(Like(XS, c("a%"), False)))]),
    (
        "apart from fifty keys",
        [req(Or3((Not3(EQ3(XA, c(k))), IsNull(EQ3(XA, c(k)))))) for k in range(-25, 25)]
        + [req(Not3(IsNull(XA)))],
    ),
]

INFEASIBLE = [
    ("empty interval", [req(GT3(XA, c(3))), req(LT3(XA, c(2)))]),
    ("NULL and equal", [req(IsNull(XA)), req(EQ3(XA, c(1)))]),
    ("an atom never unknown", [req(IsNull(IsNull(XA)))]),
    ("true and false", [req(GT3(XA, c(1))), req(Not3(GT3(XA, c(1))))]),
    ("equal and apart", [req(EQ3(XA, XB)), req(NEQ3(XA, XB))]),
    (
        "equal cells, one a value the other excludes",
        [req(EQ3(XS, c("TR346"))), req(NEQ3(YS, c("TR346"))), req(EQ3(XS, YS))],
    ),
    (
        "equal cells under disjoint bounds",
        [req(GT3(XA, c(5))), req(LT3(XB, c(5))), req(EQ3(XA, XB))],
    ),
    (
        "cells apart that must both equal one value",
        [req(EQ3(XA, c(7))), req(EQ3(XB, c(7))), req(NEQ3(XA, XB))],
    ),
    (
        "a pattern the value misses",
        [req(Like(XS, c("a%"), False)), req(EQ3(XS, c("b")))],
    ),
    (
        "a conjunction of comparisons on non-NULL cells unknown",
        [
            req(IsNull(And3((GT3(XA, c(1)), EQ3(XB, c(1)))))),
            req(Not3(IsNull(XA))),
            req(Not3(IsNull(XB))),
        ],
    ),
]


@pytest.mark.parametrize(
    "requirements", [r for _, r in SATISFIABLE], ids=[n for n, _ in SATISFIABLE]
)
def test_the_csp_finds_values_the_evaluator_confirms(requirements: list[Term]) -> None:
    assert all(in_fragment(r) for r in requirements)
    assert isinstance(_propagate(requirements), Solved)


@pytest.mark.parametrize(
    "requirements", [r for _, r in INFEASIBLE], ids=[n for n, _ in INFEASIBLE]
)
def test_the_csp_proves_a_contradiction_infeasible(requirements: list[Term]) -> None:
    assert all(in_fragment(r) for r in requirements)
    assert isinstance(_propagate(requirements), Infeasible)


@pytest.mark.parametrize(
    "requirements",
    [r for _, r in (*SATISFIABLE, *INFEASIBLE)],
    ids=[n for n, _ in (*SATISFIABLE, *INFEASIBLE)],
)
def test_the_csp_and_the_solver_agree_on_satisfiability(
    requirements: list[Term],
) -> None:
    solver = Z3Adapter()
    encoder = GeneratingEncoder(solver, frozenset(), SCHEMA)
    answer = solver.check(
        [encoder.factor(r) for r in requirements], solver.literal(False, Kind.BOOL)
    )
    found = _propagate(requirements)
    assert isinstance(answer, Invalid) == isinstance(found, Solved)
    assert isinstance(answer, Valid) == isinstance(found, Infeasible)


def test_arithmetic_between_cells_is_outside_the_fragment() -> None:
    assert not in_fragment(req(GT3(Add(XA, XB), c(1))))
    assert not in_fragment(req(GT3(Add(count(GT3(XA, c(1))), XB), c(1))))
    assert not in_fragment(req(LT3(XA, XB)))
    assert not in_fragment(req(EQ3(UninterpretedFunc("f", (XA, XB), INT), c(1))))


@pytest.mark.parametrize(
    "condition",
    [
        GT3(count(GT3(XA, c(1))), c(0)),
        EQ3(UninterpretedFunc("f", (XA,), INT), c(1)),
        GT3(Add(XA, c(2)), c(5)),
    ],
    ids=str,
)
def test_a_condition_on_one_cell_is_a_test(condition: Term) -> None:
    """Any condition whose only input is one cell is a test of the CSP (§7.3), and
    the CSP finds a value the evaluator confirms when one of its candidates passes
    it."""
    assert cell_tested(condition) == XA and in_fragment(req(condition))


def test_a_test_takes_a_value_its_constants_offer() -> None:
    """`CAST(SUBSTR(s, 1, 4) AS INT) > 1990` on the string cell `s`: the test's
    constants, as text, offer `'1991'`, which passes (§7.3)."""
    four = Substr(XS, c(1), c(4))
    condition = GT3(Cast(four, INT), c(1990))
    found = _propagate([req(condition)])
    assert isinstance(found, Solved)
    assert evaluate_value(condition, {}, PARAMS, environment(found.values)) is True


def test_a_test_no_candidate_passes_proves_nothing() -> None:
    """Under `generate`'s parameters an uninterpreted function is a constant: no value
    passes `f(a) = 1`, and the component stays open, not infeasible."""
    requirement = req(EQ3(UninterpretedFunc("f", (XA,), INT), c(1)))
    found = propagate([requirement], {}, parameters(SCHEMA), {}, _fresh, frozenset())
    assert isinstance(found, Unsolved)


@pytest.mark.parametrize("test_first", [True, False], ids=["test first", "eq first"])
def test_a_test_before_an_equality_proves_nothing_either(test_first: bool) -> None:
    """A test narrows no space, whatever the order its atoms arrive in: `f(a) = 1`
    and `a = 3`, which no value passes, leave the component open (§7.3)."""
    test, equality = EQ3(UninterpretedFunc("f", (XA,), INT), c(1)), EQ3(XA, c(3))
    atoms = (test, equality) if test_first else (equality, test)
    found = propagate(
        [req(And3(atoms))], {}, parameters(SCHEMA), {}, _fresh, frozenset()
    )
    assert isinstance(found, Unsolved)


def test_a_time_walks_up_from_its_lower_bound() -> None:
    """`t > 12:00:00` with `12:00:01` excluded: the walk starts at the bound and takes
    `12:00:02`, a second later, within the values it may try (§7.3)."""
    t = BVar(0, TIME)
    noon, after = Const(time(12), TIME), Const(time(12, 0, 1), TIME)
    found = _propagate([req(GT3(t, noon)), req(NEQ3(t, after))])
    assert isinstance(found, Solved) and found.values[t] == time(12, 0, 2)


@pytest.mark.parametrize(
    ("cond", "value"),
    [
        (GT3(XA, c(5)), 6),
        (GTE3(XA, c(5)), 5),
        (LT3(XA, c(5)), 4),
        (EQ3(XA, c(5)), 5),
        (NEQ3(XA, c(5)), 6),
    ],
    ids=[">", ">=", "<", "=", "<>"],
)
def test_a_cell_a_literal_bounds_takes_the_literal_moved_by_a_step(
    cond: Term, value: int
) -> None:
    """Only values at a literal tell `x > 5` from `x >= 5` (design/generate.md §7.2)."""
    found = propagate([req(cond)], {}, PARAMS, {XA: [9]}, _fresh, frozenset())
    assert isinstance(found, Solved) and found.values[XA] == value


@pytest.mark.parametrize(
    ("cond", "value"),
    [
        (Like(XS, c("Riverside%"), True), "Riverside"),
        (Not3(Like(XS, c("abc%"), False)), "abd"),
    ],
    ids=["like", "not like"],
)
def test_a_string_atom_takes_its_literal_as_reference(
    cond: Term, value: object
) -> None:
    """A pattern solved from its literal (design/generate.md §7.3)."""
    found = propagate([req(cond)], {}, PARAMS, {}, _fresh, frozenset())
    assert isinstance(found, Solved)
    assert value in found.values.values()


@pytest.mark.parametrize(
    "conditions",
    [
        [EQ3(Substr(XS, c(2), c(3)), c("ive"))],
        [GT3(Substr(XS, c(1), c(4)), c("1991"))],
        [Like(XS, c("R%"), False), EQ3(Substr(XS, c(2), c(1)), c("x"))],
        [GT3(Format(XD, "%Y"), c("1991"))],
        [LT3(Format(XD, "%Y-%m"), c("2012-03")), NullSafeEQ(Format(XD, "%d"), c("31"))],
    ],
    ids=["piece", "piece above", "pattern and piece", "year above", "month and day"],
)
def test_a_piece_or_a_format_has_one_meaning(conditions: list[Term]) -> None:
    """`SUBSTR` and `Format` mean in `generate` what the evaluator computes and the
    encoding states, nothing of the CSP's own: a test there, solved exactly by the
    solver where no candidate passes (design/generate.md §7.3, §7.5)."""
    requirements = [req(cond) for cond in conditions]
    found = solve(
        requirements, {}, SCHEMA, PARAMS, _encodings(), {}, {}, _fresh, frozenset()
    )
    assert isinstance(found, dict)
    env = environment(found)
    assert all(evaluate_value(r, {}, PARAMS, env) == 1 for r in requirements)


def test_cells_no_requirement_equates_take_different_fresh_values() -> None:
    """Fresh values are per family, not per column (§8.1)."""
    found = _propagate(
        [req(Not3(IsNull(XA))), req(Not3(IsNull(XB))), req(Not3(IsNull(YA)))]
    )
    assert isinstance(found, Solved)
    values = [found.values[c] for c in (XA, XB, YA)]
    assert len(set(values)) == 3


# ---- concrete and nullable cells -------------------------------------------------


@pytest.mark.parametrize(
    ("condition", "asked"),
    [
        (IsNull(XA), {XA}),
        (Not3(IsNull(XA)), set()),
        (IsNull(GT3(XA, c(0))), {XA}),
        (NullSafeEQ(XA, Null(INT)), {XA}),
        (NullSafeEQ(XA, XB), set()),
        (And3((GT3(XA, c(0)), Not3(Not3(IsNull(XB))))), {XB}),
        (Or3((GT3(XA, c(0)), IsNull(GT3(XA, c(0))))), {XA}),
    ],
    ids=[
        "is null",
        "not null",
        "unknown",
        "≡ NULL",
        "≡ cell",
        "twice negated",
        "check",
    ],
)
def test_a_cell_is_nullable_where_a_requirement_can_ask_it(
    condition: Term, asked: set[Term]
) -> None:
    """Only an `IS NULL` no `NOT` negates, or `≡` against NULL, can ask a cell to be
    NULL; a CHECK's `c OR c IS NULL` errs toward nullable (design/generate.md §7.2)."""
    assert asks_null(req(condition)) == asked


def test_a_cell_no_requirement_asks_to_be_null_takes_a_value() -> None:
    """Outside the CSP's fragment, the solver may make `a` NULL, which meets the
    requirement through `b`; a concrete cell is never NULL (§7.2, §7.4)."""
    requirements = [req(Or3((GT3(Add(XA, XB), c(3)), EQ3(XB, c(1)))))]
    found = solve(
        requirements, {}, SCHEMA, PARAMS, _encodings(), {}, {}, _fresh, frozenset()
    )
    assert isinstance(found, dict)
    assert all(found.get(cell) is not None for cell in (XA, XB))


def test_a_null_no_term_asks_for_is_found_by_the_second_stage() -> None:
    """`CASE WHEN a > 0 THEN 1 WHEN a <= 0 THEN 1 ELSE 2 END = 2` holds only where `a`
    is NULL, and reads no `IS NULL`: blocked with `a` concrete, solved with every
    cell nullable (§7.4)."""
    one, two = c(1), c(2)
    arms = ((GT3(XA, c(0)), one), (LTE3(XA, c(0)), one))
    requirements = [req(EQ3(Case(arms, two), two))]
    found = solve(
        requirements, {}, SCHEMA, PARAMS, _encodings(), {}, {}, _fresh, frozenset()
    )
    assert isinstance(found, dict) and found[XA] is None


def test_a_component_solved_twice_gets_the_same_values() -> None:
    """Each component is solved by a solver in a context of its own, so its values do
    not depend on what was solved before (§7.4)."""
    requirements = [
        req(GT3(Add(XA, XB), c(3))),
        req(Or3((EQ3(XS, c("x")), EQ3(YS, c("y"))))),
        req(LT3(Add(YA, XA), c(9))),
    ]
    current = {XA: 0, XB: 0, YA: 0, XS: "a", YS: "b"}
    found = [
        solve(
            requirements,
            {},
            SCHEMA,
            PARAMS,
            _encodings(),
            {},
            current,
            _fresh,
            frozenset(),
        )
        for _ in range(3)
    ]
    assert found[0] == found[1] == found[2]


# ---- readable strings ------------------------------------------------------------


def test_the_solver_prefers_a_readable_string() -> None:
    """A piece above `'zzz'` has a printable one, `'{'`; left alone, Z3 picks a code
    point past ASCII (design/generate.md §7.4)."""
    requirements = [req(GT3(Substr(XS, c(2), c(3)), c("zzz")))]
    found = solve(
        requirements, {}, SCHEMA, PARAMS, _encodings(), {}, {}, _fresh, frozenset()
    )
    assert isinstance(found, dict)
    assert all(" " <= ch <= "~" for ch in found[XS])


def test_a_requirement_may_need_another_character() -> None:
    """Readability is preferred, not held: a piece equal to `'é'` is still met
    (design/generate.md §7.4)."""
    requirements = [req(EQ3(Substr(XS, c(2), c(1)), c("é")))]
    found = solve(
        requirements, {}, SCHEMA, PARAMS, _encodings(), {}, {}, _fresh, frozenset()
    )
    assert isinstance(found, dict) and found[XS][1] == "é"


@pytest.mark.parametrize(
    "condition",
    [LT3(XS, c("a")), NEQ3(Substr(XS, c(2), c(1)), c("q"))],
    ids=["a step below 'a'", "a piece of the solver's"],
)
def test_no_string_is_empty_unless_the_query_gives_it(condition: Term) -> None:
    """`''` is no candidate of its own, and the solver prefers a readable string,
    which is not empty (design/generate.md §7.3, §7.4)."""
    found = solve(
        [req(condition)], {}, SCHEMA, PARAMS, _encodings(), {}, {}, _fresh, frozenset()
    )
    assert isinstance(found, dict) and found[XS] != ""
