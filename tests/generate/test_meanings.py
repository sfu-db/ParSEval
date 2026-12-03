"""`generate`'s encoding gives the operators the proving policy leaves unknown their
meaning (design/generate.md §7.5): each term below, encoded through the solver, has the
value `eval.py` computes, text written by fields compared and matched by its
characters; an operator it does not state is refused, for the machine to
concretize; and an order between floats, read back as doubles, still holds."""

from __future__ import annotations

import math
from datetime import date, datetime
from fractions import Fraction
from itertools import product

import pytest
from rst import SCHEMA

from parseval.generate.parameters import parameters
from parseval.generate.solving.encode import GeneratingEncoder, decoded, states
from parseval.ir.eval import evaluate_value
from parseval.ir.sorts import (
    DATE,
    DECIMAL,
    FLOAT,
    INT,
    STRING,
    TIMESTAMP,
    DecimalSort,
    StringSort,
)
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    NEQ3,
    Add,
    BVar,
    Cast,
    Const,
    Div,
    Format,
    Indicator,
    Mod,
    Mul,
    Neg,
    Null,
    NullSafeEQ,
    NumericPrefix,
    ReadMoment,
    Sub,
    Substr,
    Term,
    TryCast,
    UninterpretedFunc,
)
from parseval.ir.terms.strings import Like
from parseval.solver import Invalid, Kind, ProvingEncoder, Valid, Z3Adapter
from parseval.solver.encode import name

DAYS = [date(5, 3, 1), date(2000, 2, 29), date(1999, 12, 31)]
MOMENTS = [
    datetime(999, 1, 2, 3, 4, 5),
    datetime(2000, 2, 29, 13, 5, 0, 120),
    datetime(1969, 12, 31, 23, 59, 59, 999999),
]
TEXTS = ["", "a", "abcde"]
# Dyadic, so that floats read as reals compute what doubles do.
FLOATS = [Const(2.0, FLOAT), Const(-0.5, FLOAT), Const(0.25, FLOAT), Null(FLOAT)]


def _cases() -> list[Term]:
    cases: list[Term] = []
    for day in DAYS:
        for text in ("%Y", "%Y-%m-%d", "%j", "%d/%m %%"):
            cases.append(Format(Const(day, DATE), text))
        cases.append(Cast(Const(day, DATE), STRING))
    for moment in MOMENTS:
        cases.append(Format(Const(moment, TIMESTAMP), "%Y%m%d %H:%M:%S"))
        cases.append(Cast(Const(moment, TIMESTAMP), STRING))
        cases.append(Cast(Const(moment, TIMESTAMP), StringSort(7)))
    for n in (-12, 0, 7):
        cases += [Cast(Const(n, INT), STRING), Cast(Const(n, INT), StringSort(1))]
        cases += [Cast(Const(n, INT), DECIMAL), TryCast(Const(n, INT), FLOAT)]
    for q in (Fraction(5, 2), Fraction(-5, 2), Fraction(149, 100)):
        cases += [Cast(Const(q, DecimalSort(5, 2)), INT)]
    cases += [Cast(Const(Fraction(-5, 4), DecimalSort(5, 2)), FLOAT)]
    # A bounded decimal: rounded half away from zero to its scale; with as many
    # digits as its precision, a failed CAST's default and a failed TRY_CAST's NULL.
    for q in (Fraction(1, 4), Fraction(-1, 4), Fraction(3, 20), Fraction(9995, 10)):
        cases += [Cast(Const(q, DecimalSort(5, 2)), DecimalSort(3, 1))]
        cases += [TryCast(Const(q, DecimalSort(5, 2)), DecimalSort(3, 1))]
    for n in (7, -7, 1000):
        cases += [Cast(Const(n, INT), DecimalSort(5, 2))]
        cases += [TryCast(Const(n, INT), DecimalSort(5, 2))]
    for f in (2.5, -2.5, 1.25):
        cases += [Cast(Const(f, FLOAT), INT), Cast(Const(f, FLOAT), DECIMAL)]
    cases += [Cast(Null(INT), STRING), Format(Null(DATE), "%Y")]
    for value, texts in (
        (Const(-7, INT), ["-7", "7", "-07", " -7"]),
        (Const(DAYS[1], DATE), ["2000-02-29", "2000-2-29", "2000-02-29 00:00:00"]),
        (
            Const(MOMENTS[0], TIMESTAMP),
            ["0999-01-02 03:04:05", "0999-01-02 03:04:05.0"],
        ),
        (Const(MOMENTS[1], TIMESTAMP), ["2000-02-29 13:05:00.000120"]),
    ):
        text = Cast(value, STRING)
        for c in texts:
            cases += [op(text, Const(c, STRING)) for op in (EQ3, NEQ3, NullSafeEQ)]
        cases += [op(text, Cast(value, STRING)) for op in (EQ3, NullSafeEQ)]
    cases += _written()
    cases += _read_as_numbers()
    for text, start, length in product(TEXTS, range(-6, 7), (None, -3, -1, 0, 2, 9)):
        given = None if length is None else Const(length, INT)
        cases.append(Substr(Const(text, STRING), Const(start, INT), given))
    for a, b in product(FLOATS, FLOATS):
        cases += [Add(a, b), Sub(a, b), Mul(a, b), LT3(a, b), GT3(a, b)]
        if b != Const(0.0, FLOAT):
            cases += [Div(a, b), Mod(a, b)]
    cases += [Neg(f) for f in FLOATS]
    return cases


def _read_as_numbers() -> list[Term]:
    """Text written by fields read as a number, an integer or a float: the leading
    digits, a sign, spaces, a fraction after `.`, and no digit at all. Floats are
    reals in the encoding, so a float's fraction is one a double holds exactly."""
    formats = ["%Y", "%Y-%m", "%Y%m", "%m", " %d", "-%Y", "+%m", "a%Y", "%Y.5", "%d%%"]
    texts: list[Term] = [Format(Const(day, DATE), f) for day in DAYS for f in formats]
    texts += [Format(Const(m, TIMESTAMP), "%H:%M") for m in MOMENTS]
    texts += [
        Cast(Const(DAYS[0], DATE), STRING),
        Cast(Const(MOMENTS[1], TIMESTAMP), STRING),
        Format(Null(DATE), "%Y"),
    ]
    found = [NumericPrefix(t, sort) for t in texts for sort in (INT, FLOAT)]
    found += [NumericPrefix(Format(Const(day, DATE), "%Y.%m"), INT) for day in DAYS]
    return found


def _written() -> list[Term]:
    """Text written by fields, compared and matched by its characters: patterns and
    constants that take each position, a field's width, both layouts of a
    timestamp's text, and a constant longer or shorter than the text."""
    cases: list[Term] = []
    day, moment, fraction = DAYS[1], MOMENTS[0], MOMENTS[1]
    texts: list[tuple[Term, list[str], list[str]]] = [
        (
            Cast(Const(day, DATE), STRING),
            [
                "2000-02%",
                "%-29",
                "____-__-__",
                "2000%29",
                "%",
                "",
                "2000-02-29",
                "2000-02-2",
                "%x%",
                "2000_02_29",
                "%0%2%",
            ],
            [
                "2000-02-29",
                "2000-03",
                "2000-02-29 ",
                "2000-02-28x",
                "2",
                "",
                "a",
                "1999-12-31",
                "20000",
            ],
        ),
        (
            Cast(Const(moment, TIMESTAMP), STRING),
            ["0999-01-02 03:04:05", "% 03:%", "%.%", "____-__-__ __:__:__"],
            ["0999-01-02 03:04:05", "0999-01-02 03:04:05.000001", "0999"],
        ),
        (
            Cast(Const(fraction, TIMESTAMP), STRING),
            ["%.000120", "%:00.%", "____-__-__ __:__:__"],
            ["2000-02-29 13:05:00", "2000-02-29 13:05:00.000120", "2000-02-29 14"],
        ),
        (
            Format(Const(day, DATE), "%d/%m %%"),
            ["29/02 %", "__/__ _", "29/%"],
            ["29/02 %", "29/02", "3"],
        ),
    ]
    for text, patterns, constants in texts:
        for pattern, fold in product(patterns, (False, True)):
            cases.append(Like(text, Const(pattern, STRING), fold))
        for c in constants:
            cases += [
                op(text, Const(c, STRING))
                for op in (EQ3, NEQ3, LT3, LTE3, GT3, GTE3, NullSafeEQ)
            ]
    a, b = Cast(Const(day, DATE), STRING), Format(Const(DAYS[2], DATE), "%Y-%m-%d")
    cases += [op(a, b) for op in (EQ3, LT3, GT3, NullSafeEQ)]
    cases += [Like(Cast(Null(DATE), STRING), Const("%", STRING), False)]
    return cases


CASES = _cases()


@pytest.mark.parametrize("term", CASES, ids=[str(t) for t in CASES])
def test_the_encoding_has_the_evaluated_value(term: Term) -> None:
    assert states(term, SCHEMA)
    solver = Z3Adapter()
    encoder = GeneratingEncoder(solver, frozenset(), SCHEMA)
    # A failing operator's value is a parameter: `generate`'s, as the encoding states.
    value = evaluate_value(term, {}, parameters(SCHEMA))
    expected = Null(term.sort) if value is None else Const(value, term.sort)
    a, b = encoder.scalar(term), encoder.scalar(expected)
    x, y = (
        (a.value, b.value) if a.kind is b.kind else (a.value, solver.to_real(b.value))
    )
    same = solver.and_(
        [solver.eq(a.null, b.null), solver.or_([a.null, solver.eq(x, y)])]
    )
    assert isinstance(solver.check([], same), Valid)


@pytest.mark.parametrize(
    "fact",
    [
        EQ3(Cast(Const(7, INT), STRING), Const("7", STRING)),
        LT3(Format(Const(DAYS[1], DATE), "%Y"), Format(Const(DAYS[1], DATE), "%Y-%m")),
        EQ3(Div(Const(7, INT), Const(0, INT)), Const(0, INT)),
    ],
    ids=str,
)
def test_generate_states_what_proving_leaves_unknown(fact: Term) -> None:
    """Facts that hold only by the operators' meanings hold in `generate`'s encoding,
    and the proving policy, which leaves those operators uninterpreted, does not prove
    them: a division by zero is its sort's default, as `generate`'s parameters
    evaluate it (design/generate.md §7.5)."""
    for generating, answer in ((True, Valid), (False, Invalid)):
        solver = Z3Adapter()
        encoder = (
            GeneratingEncoder(solver, frozenset(), SCHEMA)
            if generating
            else ProvingEncoder(solver)
        )
        goal = encoder.factor(Indicator(fact))
        assert isinstance(solver.check([], goal), answer)


@pytest.mark.parametrize(
    "term",
    [
        UninterpretedFunc("ABS", (BVar(0, INT),), INT),
        Cast(BVar(0, STRING), INT),
        Cast(BVar(0, STRING), DECIMAL),
        Substr(BVar(0, STRING), BVar(1, INT), None),
    ],
    ids=str,
)
def test_an_operator_generate_does_not_state_is_refused(term: Term) -> None:
    assert not states(term, SCHEMA)
    with pytest.raises(TypeError):
        GeneratingEncoder(Z3Adapter(), frozenset(), SCHEMA).scalar(term)


def test_a_cast_to_text_against_text_no_value_has_is_unsatisfiable() -> None:
    """`CAST(x AS String) ≡ '… 20:29:39.0'`: no timestamp's canonical text ends in
    `.0`, which the values cast show at once, with no string theory (BIRD's
    codebase_community-563 took the 30 s by strings)."""
    x = BVar(0, TIMESTAMP)
    fact = NullSafeEQ(Cast(x, STRING), Const("2014-04-23 20:29:39.0", STRING))
    solver = Z3Adapter()
    hypothesis = GeneratingEncoder(solver, frozenset(), SCHEMA).factor(Indicator(fact))
    assert isinstance(
        solver.check([hypothesis], solver.literal(False, Kind.BOOL)), Valid
    )


def test_a_text_read_as_a_moment_is_written_by_a_moments_fields() -> None:
    """`FORMAT('%Y', READ_MOMENT(x)) ≡ '2020'` for a text `x`: the solver chooses the
    text a moment of 2020 writes, which the evaluator reads back as that moment; the
    encoding leaves out the other texts SQLite reads (design/generate.md §7.5)."""
    x = BVar(0, STRING)
    fact = NullSafeEQ(Format(ReadMoment(x), "%Y"), Const("2020", STRING))
    solver = Z3Adapter()
    encoder = GeneratingEncoder(solver, frozenset(), SCHEMA)
    hypothesis = encoder.factor(Indicator(fact))
    model = solver.model([hypothesis], solver.literal(False, Kind.BOOL))
    assert isinstance(model, dict)
    text = decoded(model[name(x)], STRING)
    assert evaluate_value(fact, {}, parameters(SCHEMA), (text,)) is True


@pytest.mark.parametrize("low", [0.1, 1.0, -3.75, 1e20, 1e-20])
def test_an_order_between_floats_holds_between_the_doubles_read_back(
    low: float,
) -> None:
    """`low < x < high`, `high` eight doubles above `low`: the solver's `x`, read
    back as the nearest double, lies strictly between them."""
    high = low
    for _ in range(8):
        high = math.nextafter(high, math.inf)
    x = BVar(0, FLOAT)
    conditions = [
        Indicator(LT3(Const(low, FLOAT), x)),
        Indicator(LT3(x, Const(high, FLOAT))),
    ]
    solver = Z3Adapter()
    encoder = GeneratingEncoder(solver, frozenset(), SCHEMA)
    hypotheses = [encoder.factor(c) for c in conditions]
    false = solver.literal(False, Kind.BOOL)
    model = solver.model(hypotheses, false)
    assert isinstance(model, dict)
    found = decoded(model[name(x)], FLOAT)
    assert isinstance(found, float)
    assert low < found < high


def test_a_dates_text_matches_a_like_pattern_without_strings() -> None:
    """`CAST(x AS String) LIKE '2012-01%'` is solved by the characters `x` writes:
    the solver's `x`, read back, is a day of January 2012 (BIRD's
    debit_card_specializing-1504 took the 30 s by strings)."""
    x = BVar(0, DATE)
    fact = Like(Cast(x, STRING), Const("2012-01%", STRING), True)
    solver = Z3Adapter()
    encoder = GeneratingEncoder(solver, frozenset(), SCHEMA)
    hypotheses = [encoder.factor(Indicator(fact)), *encoder.domains([fact])]
    model = solver.model(hypotheses, solver.literal(False, Kind.BOOL))
    assert isinstance(model, dict)
    found = decoded(model[name(x)], DATE)
    assert isinstance(found, date) and (found.year, found.month) == (2012, 1)
