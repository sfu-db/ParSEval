"""The shared encoding agrees with the reference evaluator, through the proving
encoder and `generate`'s alike (design/generate.md §2, §7.5): each closed scalar term
below, encoded through the solver, has the value `eval.py` computes. The values take
every branch: NULL on either side, the orderings of two values, both signs, and whole
truth tables. The proving encoder leaves every other operator uninterpreted."""

from __future__ import annotations

import sys
from collections.abc import Callable
from datetime import date, datetime
from fractions import Fraction
from itertools import product
from typing import Any

import pytest
from rst import SCHEMA

from parseval.generate.solving.encode import GeneratingEncoder, decoded
from parseval.ir.eval import evaluate_value
from parseval.ir.sorts import (
    BOOL,
    DATE,
    FLOAT,
    INT,
    STRING,
    TIMESTAMP,
    DecimalSort,
    StringSort,
    TupleSort,
)
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    NEQ3,
    Add,
    And3,
    At,
    Attr,
    BVar,
    Case,
    Const,
    Div,
    FiniteMap,
    Format,
    Indicator,
    IsNull,
    Like,
    Mod,
    Mul,
    Neg,
    Not3,
    Null,
    NullSafeEQ,
    Or3,
    Sub,
    Term,
    Tuple,
    UninterpretedFunc,
)
from parseval.ir.terms.strings import formatted
from parseval.solver import Core, Invalid, Kind, ProvingEncoder, Valid, Z3Adapter
from parseval.solver.encode import Encoder, name

# Each policy's encoder of a solver; `generate`'s with every cell nullable.
ENCODERS: dict[str, Callable[[Z3Adapter], Encoder[Any]]] = {
    "ProvingEncoder": ProvingEncoder,
    "GeneratingEncoder": lambda solver: GeneratingEncoder(solver, frozenset(), SCHEMA),
}

DECIMAL = DecimalSort(5, 2)
INTS = [Const(-7, INT), Const(2, INT), Const(-2, INT), Const(7, INT), Null(INT)]
DECIMALS = [Const(Fraction(-3, 2), DECIMAL), Const(Fraction(1, 4), DECIMAL)]
TRUTHS = [Const(True, BOOL), Const(False, BOOL), Null(BOOL)]
STRINGS = [Const("a", STRING), Const("ab", STRING), Const("b", STRING), Null(STRING)]
COMPARISONS = (EQ3, NEQ3, LT3, LTE3, GT3, GTE3)
REFERENCES = (
    datetime(1990, 1, 1),
    datetime(2000, 2, 29, 13, 5),
    datetime(1999, 12, 31),
)
FORMATTED = [
    Const(d, DATE)
    for d in (date(1, 1, 1), date(1900, 2, 28), date(2000, 2, 29), date(1999, 12, 31))
] + [
    Const(t, TIMESTAMP)
    for t in (datetime(1969, 12, 31, 23, 59, 59), datetime(2000, 3, 1, 13, 5, 0))
]


def _cases() -> list[Term]:
    cases: list[Term] = []
    for a, b in product(INTS, INTS):
        cases += [Add(a, b), Sub(a, b), Mul(a, b), NullSafeEQ(a, b)]
        cases += [op(a, b) for op in COMPARISONS]
        if b != Const(0, INT):
            cases += [Div(a, b), Mod(a, b)]
    for a, b in product(DECIMALS, DECIMALS):
        cases += [Add(a, b), Mul(a, b), Div(a, b), Mod(a, b), LT3(a, b)]
    for a, b in product(TRUTHS, TRUTHS):
        cases += [And3((a, b)), Or3((a, b)), NullSafeEQ(a, b)]
    for a, b in product(STRINGS, STRINGS):
        cases += [LT3(a, b), EQ3(a, b)]
    cases += [Not3(t) for t in TRUTHS] + [IsNull(t) for t in INTS + TRUTHS]
    cases += [Neg(a) for a in INTS]
    for first, second in product(INTS, INTS[:2]):
        rows = Tuple((first, second)), Tuple((Const(2, INT), Const(-7, INT)))
        cases += [op(*rows) for op in COMPARISONS] + [NullSafeEQ(*rows)]
    for cond in TRUTHS:
        cases.append(Case(((cond, Const(1, INT)),), Const(2, INT)))
    # A map read at a key, NULL among them, met by `≡` and by `=`
    # (design/generate.md §7.5).
    counts = FiniteMap({-7: 2, None: 1, 7: 3}, 0)
    cells = FiniteMap({(2, -7): "a", (None, -7): "b", (-7, None): None}, None)
    for k in INTS:
        cases += [At(counts, k, (strict,), INT) for strict in (False, True)]
    for first, second in product(INTS, INTS[1:]):
        key = Tuple((first, second))
        cases += [
            At(cells, key, strict, STRING)
            for strict in product((False, True), repeat=2)
        ]
    cases += [
        LT3(Const(date(2024, 2, 29), DATE), Const(date(2024, 3, 1), DATE)),
        EQ3(
            Const(datetime(2024, 3, 10, 6, 30), TIMESTAMP),
            Const(datetime(2024, 3, 10, 6, 30, 0, 1), TIMESTAMP),
        ),
    ]
    return cases


def _formats() -> list[Term]:
    """`Format`s against constants and against each other: a function, which
    `refute`'s encoding states."""
    cases: list[Term] = []
    for value in FORMATTED:
        for text in ("%Y", "%Y-%m", "%m", "%j", "%Y-%m-%d", "%H:%M", "%Y%m%d %H:%M:%S"):
            if text[1] in "HMS" and not isinstance(value.value, datetime):
                continue
            for reference in REFERENCES:
                c = Const(formatted(reference, text), STRING)
                cases += [op(Format(value, text), c) for op in COMPARISONS]
                cases.append(NullSafeEQ(c, Format(value, text)))
            cases.append(NullSafeEQ(Format(value, text), Const("no date", STRING)))
            cases += [
                op(Format(value, text), Const("no date", STRING)) for op in (EQ3, NEQ3)
            ]
            for other in FORMATTED:
                if type(other.value) is type(value.value):
                    cases += [
                        op(Format(value, text), Format(other, text))
                        for op in (*COMPARISONS, NullSafeEQ)
                    ]
            cases.append(NullSafeEQ(Format(Null(value.sort), text), Const("1", STRING)))
    return cases


CASES = _cases()
FORMATS = _formats()


@pytest.mark.parametrize("owner", ENCODERS)
@pytest.mark.parametrize("term", CASES, ids=[str(t) for t in CASES])
def test_the_shared_encoding_has_the_evaluated_value(term: Term, owner: str) -> None:
    """The IR's logic, through either policy's encoder."""
    _has_the_evaluated_value(term, ENCODERS[owner])


@pytest.mark.parametrize("term", FORMATS, ids=[str(t) for t in FORMATS])
def test_refutes_encoding_gives_a_format_the_evaluated_value(term: Term) -> None:
    """A function `refute` states, here `Format`, has the evaluator's meaning
    (design/generate.md §7.5)."""
    _has_the_evaluated_value(term, ENCODERS["GeneratingEncoder"])


def _has_the_evaluated_value(
    term: Term, owner: Callable[[Z3Adapter], Encoder[Any]]
) -> None:
    solver = Z3Adapter()
    encoder = owner(solver)
    value = evaluate_value(term, {})
    expected = Null(term.sort) if value is None else Const(value, term.sort)
    a, b = encoder.scalar(term), encoder.scalar(expected)
    same = solver.and_(
        [
            solver.eq(a.null, b.null),
            solver.or_([a.null, solver.eq(a.value, b.value)]),
        ]
    )
    assert isinstance(solver.check([], same), Valid)


def test_a_model_under_the_domains_holds_values_of_the_sorts() -> None:
    """Conditions that a string longer than `VARCHAR(1)`, day zero or a decimal past
    its precision would meet: with the encoder's domains, every value of the model
    decodes into its sort (design/generate.md §7.4)."""
    row = BVar(0, TupleSort((StringSort(1), DATE, DecimalSort(3, 1))))
    text, day, amount = (Attr(row, i) for i in range(3))
    conditions = [
        Indicator(NEQ3(text, Const("a", StringSort(1)))),
        Indicator(LT3(day, Const(date(1, 1, 3), DATE))),
        Indicator(GT3(amount, Const(Fraction(99), DecimalSort(3, 1)))),
    ]
    solver = Z3Adapter()
    encoder = GeneratingEncoder(solver, frozenset(), SCHEMA)
    hypotheses = [encoder.factor(c) for c in conditions]
    hypotheses += encoder.domains(conditions)
    false = solver.literal(False, Kind.BOOL)
    assert isinstance(solver.check(hypotheses, false), Invalid)
    model = solver.model(hypotheses, false)
    assert isinstance(model, dict)
    for cell in (text, day, amount):
        assert decoded(model[name(cell)], cell.sort) is not None


def test_no_float_past_the_doubles_is_in_the_domains() -> None:
    """`x > max double` holds for no float: the domains make it unsatisfiable, so the
    solver never answers a real that no double reads back (design/generate.md §7.4)."""
    x = BVar(0, FLOAT)
    solver = Z3Adapter()
    encoder = GeneratingEncoder(solver, frozenset(), SCHEMA)
    beyond = Indicator(GT3(x, Const(sys.float_info.max, FLOAT)))
    hypotheses = [encoder.factor(beyond), *encoder.domains([beyond])]
    assert isinstance(solver.check(hypotheses, solver.literal(False, Kind.BOOL)), Valid)


@pytest.mark.parametrize("c", ["", "a", "TR030", "b0"])
@pytest.mark.parametrize("op", (LT3, LTE3, GT3, GTE3), ids=lambda op: op.__name__)
def test_a_string_against_a_constant_orders_by_its_first_difference(c, op) -> None:
    """The first-difference encoding of `x op 'c'` is the solver's string order
    (design/generate.md §7.5)."""
    solver = Z3Adapter()
    x = BVar(0, STRING)
    found = (
        GeneratingEncoder(solver, frozenset(), SCHEMA)
        .scalar(op(x, Const(c, STRING)))
        .value
    )
    v, k = solver.variable(name(x), Kind.STRING), solver.literal(c, Kind.STRING)
    native = {
        LT3: solver.lt(v, k),
        LTE3: solver.le(v, k),
        GT3: solver.lt(k, v),
        GTE3: solver.le(k, v),
    }[op]
    same = solver.or_(
        [
            solver.and_([found, native]),
            solver.and_([solver.not_(found), solver.not_(native)]),
        ]
    )
    assert isinstance(solver.check([], same), Valid)


@pytest.mark.parametrize(
    "text", ["\\u{41}", "\U00020d23", "é", "\\", "a\\\\u{20d23}b"], ids=repr
)
def test_a_string_reaches_the_solver_and_its_model_unchanged(text) -> None:
    """A string literal goes into the solver and a model's string comes out with the
    same characters: no escape is read into or written from them (design/generate.md
    §7.4)."""
    solver = Z3Adapter()
    x = solver.variable("x", Kind.STRING)
    hypotheses = [solver.eq(x, solver.literal(text, Kind.STRING))]
    false = solver.literal(False, Kind.BOOL)
    assert solver.model(hypotheses, false) == {"x": text}


def test_assumptions_are_never_given_up_and_a_core_names_them() -> None:
    """`x > 1` with `x < 0` assumed and `x = 5` preferred: the preference is given up,
    the assumption never, and the answer is a core naming it; with `x < 9` assumed
    instead, a model that keeps it; with no assumption in the way, `Valid`
    (design/generate.md §6.5, §7.4)."""
    solver = Z3Adapter()
    x = solver.variable("x", Kind.INT)
    false = solver.literal(False, Kind.BOOL)
    above = solver.lt(solver.literal(1, Kind.INT), x)
    prefer = [solver.eq(x, solver.literal(5, Kind.INT))]
    below = solver.lt(x, solver.literal(0, Kind.INT))
    within = solver.lt(x, solver.literal(9, Kind.INT))
    assert solver.model([above], false, prefer, [within, below]) == Core((1,))
    model = solver.model([above], false, prefer, [within])
    assert isinstance(model, dict) and model["x"] == 5
    assert isinstance(solver.model([above, below], false, prefer, [within]), Valid)


# ---- the proving policy --------------------------------------------------------------

X, Y = BVar(0, INT), BVar(1, INT)
F, G = BVar(0, FLOAT), BVar(1, FLOAT)
TEXT = BVar(2, STRING)
SIGN = UninterpretedFunc("sign", (X,), INT)
A_AND_B = And3(
    (Like(TEXT, Const("a%", STRING), False), Like(TEXT, Const("b%", STRING), False))
)


@pytest.mark.parametrize(
    ("fact", "refuted"),
    [
        (And3((EQ3(Add(X, Y), Const(3, INT)), EQ3(Sub(X, Y), Const(3, INT)))), False),
        (NEQ3(Sub(Add(X, Y), Y), X), True),
        (NEQ3(Sub(Add(F, G), G), F), False),
        (And3((EQ3(SIGN, Const(1, INT)), EQ3(SIGN, Const(2, INT)))), True),
        (A_AND_B, True),
    ],
    ids=[
        "linear-integers",
        "integer-arithmetic-cancels",
        "float-arithmetic-uninterpreted",
        "a-function-by-congruence",
        "like-a-constant-pattern",
    ],
)
def test_the_proving_policy_states_the_logic_and_leaves_the_rest_unknown(
    fact: Term, refuted: bool
) -> None:
    """Integer arithmetic and `LIKE` with a constant pattern are exact, so a
    contradiction among them is refuted; a float's arithmetic is an uninterpreted
    function, as a database's doubles round, which refutes nothing but by
    congruence (design/generate.md §7.5)."""
    solver = Z3Adapter()
    hypothesis = ProvingEncoder(solver).factor(Indicator(fact))
    found = solver.check([hypothesis], solver.literal(False, Kind.BOOL))
    assert isinstance(found, Valid) is refuted
