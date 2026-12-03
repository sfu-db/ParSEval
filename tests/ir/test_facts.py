"""Facts: analyses, what positive factors show, and `establish` (design/normalize.md
§5)."""

import math

from examples import EXAMPLES, mul, same, sigma
from rst import EXAMPLE_FACTS, FACTS, SCHEMA, R, S

from parseval.ir.facts import (
    AtMostOne,
    Facts,
    Fits,
    NotNull,
    Rows,
    fits_sort,
)
from parseval.ir.sorts import (
    BOOL,
    DECIMAL,
    INT,
    STRING,
    DecimalSort,
    StringSort,
    TupleSort,
)
from parseval.ir.structure import classes
from parseval.ir.terms import (
    EQ3,
    GT3,
    Add,
    And3,
    Attr,
    BVar,
    Const,
    Indicator,
    IsNull,
    Lam,
    Nat,
    Not3,
    Null,
    Or3,
    Rel,
    Squash,
    Tuple,
    UAdd,
    UninterpretedFunc,
    UNot,
)

ONE = Const(1, INT)
ROW_R = SCHEMA.table(R).row_sort
ROW_S = SCHEMA.table(S).row_sort
x = BVar(0, ROW_R)
y = BVar(0, ROW_S)


def upper(arg):
    return UninterpretedFunc("UPPER", (arg,), STRING)


# ---- NULL ----


def test_not_null_holds_of_what_is_never_null():
    assert FACTS.establish(NotNull(Add(ONE, ONE)))
    assert not FACTS.establish(NotNull(Add(Attr(x, 1), ONE)))
    assert not FACTS.establish(NotNull(Null(INT)))
    assert FACTS.establish(NotNull(IsNull(Attr(x, 1))))
    assert FACTS.establish(NotNull(Attr(Tuple((ONE, Null(INT))), 0)))


def test_an_uninterpreted_function_may_be_null_on_values_that_are_not():
    assert not FACTS.establish(NotNull(upper(Const("a", STRING))))


# ---- multiplicities ----


def test_bounds_are_the_least_and_most_copies_a_term_counts():
    assert FACTS.bounds(Squash(Rel(S, y))) == (0, 1)
    assert FACTS.bounds(UNot(Nat(2))) == (0, 0)
    assert FACTS.bounds(UAdd((Nat(1), Nat(2)))) == (3, 3)
    assert FACTS.bounds(Rel(R, x)) == (0, 1)  # a primary key
    assert FACTS.bounds(Rel(S, y)) == (0, math.inf)


def test_rows_bound_the_number_of_rows_of_a_query():
    count, _ = EXAMPLES["count_star"]
    assert EXAMPLE_FACTS.rows(count) == (1, 1)  # an aggregate without GROUP BY
    where, _ = EXAMPLES["select_where"]
    assert EXAMPLE_FACTS.rows(where) == (0, math.inf)
    limited, _ = EXAMPLES["order_by_limit"]
    assert EXAMPLE_FACTS.rows(limited) == (0, 10)


def test_a_binding_to_a_value_that_may_not_fit_gives_no_lower_bound():
    sort = TupleSort((StringSort(2),))
    t = BVar(0, sort)
    exact = Lam(sort, same(t, Tuple((Const("ab", STRING),))))
    too_long = Lam(sort, same(t, Tuple((Const("abc", STRING),))))
    assert FACTS.rows(exact) == (1, 1)
    assert FACTS.rows(too_long) == (0, 1)


def test_projecting_a_key_is_at_most_one():
    u = BVar(1, TupleSort((INT,)))
    keyed = sigma(ROW_R, mul(Rel(R, x), same(u, Tuple((Attr(x, 0),)))))
    not_keyed = sigma(ROW_R, mul(Rel(R, x), same(u, Tuple((Attr(x, 1),)))))
    assert FACTS.at_most_one(keyed)
    assert not FACTS.at_most_one(not_keyed)


def test_a_sort_fits_a_wider_one_of_its_family():
    assert fits_sort(StringSort(3), StringSort(5))
    assert fits_sort(StringSort(3), STRING)
    assert not fits_sort(STRING, StringSort(5))
    assert fits_sort(DecimalSort(4, 2), DecimalSort(6, 3))
    assert not fits_sort(DecimalSort(4, 2), DecimalSort(4, 3))
    assert fits_sort(DecimalSort(4, 2), DECIMAL)


# ---- establish ----


def test_conditions_established_by_analysis():
    assert FACTS.establish(AtMostOne(Squash(Nat(3))))
    assert FACTS.establish(Fits(Const("ab", STRING), StringSort(2)))
    assert not FACTS.establish(Fits(Const("abc", STRING), StringSort(2)))
    count, _ = EXAMPLES["count_star"]
    assert EXAMPLE_FACTS.establish(Rows(count, 1))


def test_a_table_shows_its_not_null_columns():
    assert FACTS.establish(NotNull(Attr(x, 0), (Rel(R, x),)))
    assert not FACTS.establish(NotNull(Attr(x, 1), (Rel(R, x),)))
    assert not FACTS.establish(NotNull(Attr(x, 0)))


def test_a_true_comparison_shows_its_operands():
    cond = Indicator(GT3(Attr(y, 0), ONE))
    assert FACTS.establish(NotNull(EQ3(Attr(y, 0), ONE), (cond,)))
    assert FACTS.establish(NotNull(Attr(y, 0), (Indicator(Not3(IsNull(Attr(y, 0)))),)))


def test_a_true_comparison_shows_what_its_operands_read_through_strict_operators():
    """`[b + 1 > 1]` shows `b` never NULL, as `+` is NULL whenever an operand is; a
    disjunction is not strict, so `[(b > 1) OR TRUE]` shows nothing of `b`."""
    b = Attr(y, 0)
    assert b in FACTS.shows(Indicator(GT3(Add(b, ONE), ONE)))
    assert b in FACTS.shows(Indicator(Not3(IsNull(Add(b, ONE)))))
    assert b not in FACTS.shows(
        Indicator(Not3(IsNull(Or3((GT3(b, ONE), Const(True, BOOL))))))
    )


def test_given_products_show_what_their_factors_show():
    given = mul(Rel(S, y), Indicator(GT3(Attr(y, 0), ONE)))
    assert FACTS.establish(NotNull(Attr(y, 0), (given,)))


def test_a_squash_shows_what_its_body_shows_of_the_variables_outside_it():
    """`‖[y.0 > 1]·S(y)‖` is positive only where `y.0 > 1`, so it shows `y.0` never
    NULL; under `‖Σ_z [z.0 > 1]·S(z)‖` some row `z` has `z.0 > 1`, which says
    nothing of `y` (design/normalize.md §5)."""
    given = Squash(mul(Indicator(GT3(Attr(y, 0), ONE)), Rel(S, y)))
    assert FACTS.establish(NotNull(Attr(y, 0), (given,)))
    z = BVar(0, ROW_S)
    some = Squash(sigma(ROW_S, mul(Indicator(GT3(Attr(z, 0), ONE)), Rel(S, z))))
    assert not FACTS.establish(NotNull(Attr(y, 0), (some,)))


# ---- what a product shows ----


def test_a_scalar_equal_to_a_shown_one_is_shown_beside_the_equality():
    """`x.b ≡ x.a` with `R(x)`: `x.a` is NOT NULL, so `x.b` is never NULL."""
    equal = same(Attr(x, 1), Attr(x, 0))
    product = mul(Rel(R, x), equal)
    assert FACTS.not_null_beside(Attr(x, 1), FACTS.shown_by(product), equal)
    assert not FACTS.not_null_beside(Attr(x, 2), FACTS.shown_by(product), equal)


def test_a_factor_does_not_use_what_it_shows_itself():
    greater = Indicator(GT3(Attr(y, 0), ONE))
    product = mul(Rel(S, y), greater)
    assert not FACTS.not_null_beside(Attr(y, 0), FACTS.shown_by(product), greater)
    assert FACTS.not_null_beside(Attr(y, 0), FACTS.shown_by(product), Rel(S, y))


def test_a_scalar_equal_to_a_constant_is_shown_by_it():
    equal = same(Attr(y, 0), ONE)
    assert FACTS.not_null_beside(
        Attr(y, 0), FACTS.shown_by(mul(Rel(S, y), equal)), equal
    )


def test_what_a_product_shows_does_not_depend_on_its_order_or_its_sub_bags():
    """One analysis for the factors that show something or entail an equality."""
    facts = Facts(SCHEMA)
    equal = same(Attr(x, 1), Attr(y, 0))
    sub_bag = sigma(ROW_S, Rel(S, BVar(0, ROW_S)))
    found = facts.shown_by(mul(Rel(R, x), equal))
    assert facts.shown_by(mul(equal, Rel(R, x))) is found
    assert facts.shown_by(mul(Rel(R, x), sub_bag, equal, Nat(2))) is found


def test_a_disjunction_equates_what_every_disjunct_equates():
    """`(a = b ∧ b = c) ∨ a = c` equates `a` and `c`, whatever the order of the
    members."""
    a, b, c = (Attr(x, i) for i in range(3))
    both = Indicator(Or3((And3((EQ3(a, b), EQ3(b, c))), EQ3(a, c))))
    assert [set(c) for c in classes([both])] == [{a, c}]
