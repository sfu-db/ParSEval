"""The term catalogue (design/uexpr.md §4): each class's sort, equality, children
and rebuild; the sorts operands meet at; constants and casts; and the errors the
constructors raise for ill-sorted or invalid fields."""

from datetime import UTC, date, datetime, time, timedelta, timezone
from fractions import Fraction

import pytest

from parseval.ir import terms as T
from parseval.ir.sorts import (
    BOOL,
    DATE,
    DECIMAL,
    FLOAT,
    INT,
    STRING,
    TIME,
    TIMESTAMP,
    TIMESTAMPTZ,
    DecimalSort,
    FnSort,
    ScalarSort,
    StringSort,
    TupleSort,
    U,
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
    App,
    Asc,
    At,
    Attr,
    Avg,
    BVar,
    Case,
    Cast,
    Const,
    Count,
    DateAdd,
    DateDiff,
    DatePart,
    DateTrunc,
    Desc,
    Div,
    Exists,
    Extract,
    FiniteMap,
    Format,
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
    Now,
    Null,
    NullSafeEQ,
    NumericPrefix,
    Or3,
    OrderBy,
    ReadMoment,
    Rel,
    Round,
    Scalar,
    Sigma,
    SortError,
    Squash,
    Sub,
    Substr,
    Sum,
    Term,
    TieBreak,
    TimeUnit,
    Trunc,
    TryCast,
    Tuple,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UninterpretedFunc,
    UNot,
)

ROW = TupleSort((INT, STRING))
MONEY = DecimalSort(10, 2)
r = BVar(0, ROW)
one = Const(1, INT)
cents = Const(Fraction(1, 4), MONEY)
true = Const(True, BOOL)
day = Const(date(2024, 1, 31), DATE)
bag = Lam(ROW, Rel(("R",), r))
ints = Lam(INT, Nat(1))
key = Lam(ROW, Attr(r, 0))

SAMPLES: dict[type[Term], tuple[Term, object]] = {
    BVar: (r, ROW),
    FVar: (FVar("x", INT), INT),
    Lam: (bag, FnSort(ROW, U)),
    App: (App(bag, Tuple((one, Const("a", STRING)))), U),
    Const: (cents, MONEY),
    Null: (Null(STRING), STRING),
    Tuple: (Tuple((one, Null(STRING))), ROW),
    Attr: (Attr(r, 1), STRING),
    UninterpretedFunc: (UninterpretedFunc("upper", (Attr(r, 1),), STRING), STRING),
    Case: (Case(((true, one),), Null(INT)), INT),
    Scalar: (Scalar(Lam(TupleSort((INT,)), Nat(1))), INT),
    At: (At(FiniteMap({1: "a"}, None), one, (False,), STRING), STRING),
    Cast: (Cast(one, MONEY), MONEY),
    TryCast: (TryCast(Const("x", STRING), DATE), DATE),
    Add: (Add(one, one), INT),
    Sub: (Sub(cents, cents), DECIMAL),
    Mul: (Mul(one, one), INT),
    Div: (Div(one, one), INT),
    Mod: (Mod(one, one), INT),
    Neg: (Neg(cents), MONEY),
    Round: (Round(cents, one), DECIMAL),
    Trunc: (Trunc(Const(1.5, FLOAT), one), FLOAT),
    EQ3: (EQ3(one, one), BOOL),
    NEQ3: (NEQ3(one, one), BOOL),
    LT3: (LT3(one, one), BOOL),
    LTE3: (LTE3(one, one), BOOL),
    GT3: (GT3(one, one), BOOL),
    GTE3: (GTE3(one, one), BOOL),
    And3: (And3((true, true)), BOOL),
    Or3: (Or3((true, true)), BOOL),
    Not3: (Not3(true), BOOL),
    IsNull: (IsNull(one), BOOL),
    NullSafeEQ: (NullSafeEQ(r, r), BOOL),
    TieBreak: (TieBreak(r, r), BOOL),
    Exists: (Exists(bag), BOOL),
    Nat: (Nat(2), U),
    UAdd: (UAdd((Nat(1), Nat(2))), U),
    UMul: (UMul((Nat(1), Nat(2))), U),
    Sigma: (Sigma(bag), U),
    Squash: (Squash(Nat(2)), U),
    UNot: (UNot(Nat(0)), U),
    UMin: (UMin(Nat(1), Nat(2)), U),
    UMonus: (UMonus(Nat(1), Nat(2)), U),
    Indicator: (Indicator(true), U),
    Rel: (Rel(("R",), r), U),
    Count: (Count(bag), INT),
    Sum: (Sum(ints), INT),
    Avg: (Avg(ints), DECIMAL),
    Min: (Min(ints), INT),
    Max: (Max(ints), INT),
    Asc: (Asc(key, nulls_first=True), FnSort(ROW, INT)),
    Desc: (Desc(key, nulls_first=False), FnSort(ROW, INT)),
    OrderBy: (OrderBy(bag, (Asc(key, True),), 1), FnSort(TupleSort((INT,)), U)),
    Limit: (Limit(bag, Const(10, INT), Const(0, INT)), FnSort(ROW, U)),
    DateAdd: (DateAdd(day, one, TimeUnit.MONTH), DATE),
    DateDiff: (DateDiff(day, day, TimeUnit.DAY), INT),
    DateTrunc: (DateTrunc(day, TimeUnit.QUARTER), DATE),
    Extract: (Extract(day, DatePart.DOW), INT),
    Now: (Now(), TIMESTAMPTZ),
    Like: (Like(Const("ab", STRING), Const("a%", STRING), True), BOOL),
    Substr: (Substr(Const("ab", STRING), one, None), STRING),
    Format: (Format(day, "%Y-%m"), STRING),
    NumericPrefix: (NumericPrefix(Const("12abc", STRING), INT), INT),
    ReadMoment: (ReadMoment(Const("2024-01-31", STRING)), TIMESTAMP),
}

ABSTRACT = {
    T.Term,
    T.Arithmetic,
    T.Rounding,
    T.Compare3,
    T.Connector3,
    T.Predicate,
    T.Aggregate,
    T.SortKey,
}


def test_samples_cover_every_concrete_term_class() -> None:
    exported = {getattr(T, name) for name in T.__all__}
    concrete = {
        cls for cls in exported if isinstance(cls, type) and issubclass(cls, Term)
    } - ABSTRACT
    assert concrete == set(SAMPLES)


@pytest.mark.parametrize("cls", list(SAMPLES), ids=lambda cls: cls.__name__)
def test_each_term_class_has_its_sort(cls: type[Term]) -> None:
    term, sort = SAMPLES[cls]
    assert type(term) is cls
    assert term.sort == sort


def test_terms_built_alike_are_equal_and_hash_alike() -> None:
    a = Indicator(EQ3(Attr(BVar(0, ROW), 0), Const(1, INT)))
    b = Indicator(EQ3(Attr(BVar(0, ROW), 0), Const(1, INT)))
    assert a == b and hash(a) == hash(b)
    assert EQ3(one, one) != NEQ3(one, one)  # type: ignore[comparison-overlap]
    assert Now() == Now()
    assert Lam(INT, Nat(1)) != Lam(FLOAT, Nat(1))


def test_children_flatten_nested_tuples_in_field_order() -> None:
    cond, value, default = true, one, Null(INT)
    assert Case(((cond, value),), default).children == (cond, value, default)
    assert Rel(("R",), r).children == (r,)
    assert DateAdd(day, one, TimeUnit.DAY).children == (day, one)
    assert Nat(3).children == ()


def test_rebuild_replaces_the_children_and_checks_the_result() -> None:
    case = Case(((true, one),), Null(INT))
    assert case.rebuild(case.children) is case
    two = Const(2, INT)
    assert case.rebuild((true, two, Null(INT))) == Case(((true, two),), Null(INT))
    shifted = DateAdd(day, one, TimeUnit.DAY).rebuild((day, two))
    assert shifted == DateAdd(day, two, TimeUnit.DAY)
    # The rebuilt term is checked like a new one.
    with pytest.raises(SortError):
        case.rebuild((one, one, Null(INT)))
    with pytest.raises(ValueError):
        case.rebuild((true,))


def test_operands_of_different_families_are_not_promoted() -> None:
    with pytest.raises(SortError):
        Add(one, cents)
    with pytest.raises(SortError):
        EQ3(one, Const(1.0, FLOAT))
    with pytest.raises(SortError):
        Case(((true, one),), Const(1.0, FLOAT))
    assert Add(Cast(one, MONEY), cents).sort == DECIMAL


def test_decimals_of_different_parameters_meet() -> None:
    other = Const(Fraction(3), DecimalSort(5, 0))
    assert Add(cents, other).sort == DECIMAL
    assert Case(((true, cents),), other).sort == DECIMAL
    assert Case(((true, cents),), cents).sort == MONEY
    EQ3(cents, other)


def test_strings_of_different_lengths_meet() -> None:
    short, long = Const("a", StringSort(1)), Const("abc", StringSort(3))
    assert Case(((true, short),), long).sort == STRING
    assert Case(((true, short),), short).sort == StringSort(1)
    EQ3(short, long)


def test_an_aggregate_has_the_result_sort_of_its_values() -> None:
    money = Lam(MONEY, Nat(1))
    floats = Lam(FLOAT, Nat(1))
    assert Sum(money).sort == DECIMAL
    assert Sum(floats).sort == FLOAT
    assert Avg(money).sort == DECIMAL
    assert Avg(floats).sort == FLOAT
    assert Max(money).sort == MONEY
    assert Min(Lam(DATE, Nat(1))).sort == DATE


def test_tuples_compare_only_at_one_width() -> None:
    EQ3(Tuple((one, Const("a", STRING))), r)
    with pytest.raises(SortError):
        EQ3(Tuple((one,)), r)


@pytest.mark.parametrize(
    ("value", "sort"),
    [
        (True, BOOL),
        (-7, INT),
        (Fraction(-12345678, 100), MONEY),
        (Fraction(1, 3), DECIMAL),
        (0.1, FLOAT),
        ("", STRING),
        ("abc", StringSort(3)),
        (date(2024, 2, 29), DATE),
        (time(23, 59, 59, 999999), TIME),
        (datetime(2024, 1, 1, 12), TIMESTAMP),
        (datetime(2024, 1, 1, 12, tzinfo=UTC), TIMESTAMPTZ),
    ],
)
def test_a_const_takes_a_value_of_its_sort(value: object, sort: object) -> None:
    assert Const(value, sort).sort == sort  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "sort"),
    [
        (True, INT),
        (1, DECIMAL),
        (1.5, DECIMAL),
        (1, FLOAT),
        (datetime(2024, 1, 1), DATE),
        (date(2024, 1, 1), TIMESTAMP),
    ],
)
def test_a_const_rejects_a_value_of_another_type(value: object, sort: object) -> None:
    with pytest.raises(TypeError):
        Const(value, sort)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "sort"),
    [
        (Fraction(1, 1000), MONEY),
        (Fraction(10**8), MONEY),
        (Fraction(1, 3), DecimalSort(5, 4)),
        ("abcd", StringSort(3)),
        (float("nan"), FLOAT),
        (float("inf"), FLOAT),
        (time(1, tzinfo=UTC), TIME),
        (datetime(2024, 1, 1, tzinfo=UTC), TIMESTAMP),
        (datetime(2024, 1, 1), TIMESTAMPTZ),
        (datetime(2024, 1, 1, tzinfo=timezone(timedelta(hours=1))), TIMESTAMPTZ),
    ],
)
def test_a_const_rejects_a_value_its_sort_cannot_hold(
    value: object, sort: object
) -> None:
    with pytest.raises(ValueError):
        Const(value, sort)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (one, FLOAT),
        (Const(1.5, FLOAT), INT),
        (cents, DecimalSort(4, 1)),
        (Const("abc", STRING), StringSort(2)),
        (day, StringSort(10)),
        (day, STRING),
        (Const("2024-01-01", STRING), TIMESTAMPTZ),
        (day, TIMESTAMP),
        (Const(datetime(2024, 1, 1), TIMESTAMP), TIME),
        (Now(), DATE),
        (true, INT),
        (one, BOOL),
    ],
)
def test_a_cast_between_convertible_sorts_has_the_target_sort(
    source: Term, target: ScalarSort
) -> None:
    assert Cast(source, target).sort == target
    assert TryCast(source, target).sort == target


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (day, INT),
        (true, STRING),
        (day, TIME),
        (day, TIMESTAMPTZ),
        (Const(time(1), TIME), DATE),
        (Const(1.5, FLOAT), BOOL),
    ],
)
def test_a_cast_between_inconvertible_sorts_is_a_sort_error(
    source: Term, target: ScalarSort
) -> None:
    with pytest.raises(SortError):
        Cast(source, target)


@pytest.mark.parametrize(
    "build",
    [
        lambda: Indicator(one),
        lambda: TieBreak(one, one),
        lambda: TieBreak(r, Tuple((one,))),
        lambda: Indicator(Nat(1)),
        lambda: Squash(true),
        lambda: EQ3(one, Const("a", STRING)),
        lambda: Add(one, Const("a", STRING)),
        lambda: Sum(Lam(STRING, Nat(1))),
        lambda: Avg(Lam(DATE, Nat(1))),
        lambda: Min(bag),
        lambda: Exists(Lam(ROW, true)),
        lambda: App(bag, one),
        lambda: Rel(("R",), one),
        lambda: Scalar(Lam(ROW, Nat(1))),
        lambda: At(FiniteMap({}, 0), one, (False, True), INT),
        lambda: Lam(ROW, bag),
        lambda: Case(((one, one),), Null(INT)),
        lambda: Case(((true, Const("a", STRING)),), Null(INT)),
        lambda: Round(one, cents),
        lambda: Cast(one, ROW),  # type: ignore[arg-type]
        lambda: OrderBy(bag, (Asc(Lam(TupleSort((INT,)), Nat(1)), True),), 1),
        lambda: OrderBy(bag, (Asc(Lam(TupleSort((INT,)), one), True),), 1),
        lambda: Limit(bag, Const(Fraction(1), DECIMAL), Const(0, INT)),
    ],
)
def test_an_ill_sorted_term_is_a_sort_error(build: object) -> None:
    with pytest.raises(SortError):
        build()  # type: ignore[operator]


@pytest.mark.parametrize(
    "build",
    [
        lambda: BVar(-1, INT),
        lambda: Nat(-1),
        lambda: UAdd((Nat(1),)),
        lambda: Case((), Null(INT)),
        lambda: OrderBy(bag, (), 1),
        lambda: Tuple(()),
        lambda: Attr(r, 2),
        lambda: OrderBy(bag, (Asc(key, True),), 0),
        lambda: OrderBy(bag, (Asc(key, True),), 3),
    ],
)
def test_a_term_with_invalid_fields_is_a_value_error(build: object) -> None:
    with pytest.raises(ValueError):
        build()  # type: ignore[operator]


def test_only_free_variables_range_over_bags_and_functions() -> None:
    """Bound variables range over values; free ones are rule parameters of any sort."""
    with pytest.raises(SortError):
        BVar(0, U)
    assert FVar("e", U).sort == U
    assert FVar("q", FnSort(INT, U)).sort == FnSort(INT, U)
