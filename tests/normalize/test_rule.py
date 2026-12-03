"""Patterns and rules (design/normalize.md §2)."""

import pytest
from examples import R
from rst import FACTS
from rst import R as TABLE_R

from parseval.ir.facts import NotNull
from parseval.ir.sorts import INT, U
from parseval.ir.terms import (
    EQ3,
    Attr,
    BVar,
    Const,
    FVar,
    Indicator,
    IsNull,
    Lam,
    Nat,
    NullSafeEQ,
    Rel,
    Sigma,
    UMul,
)
from parseval.normalize import Rule
from parseval.normalize.pattern import SortParam
from parseval.normalize.rules.semiring import MUL_ONE

x = BVar(0, R)


def applications(rule, term):
    return list(rule.apply(term, FACTS))


def test_products_match_modulo_order_with_a_rest_parameter():
    term = UMul((Rel(TABLE_R, x), Nat(1), Indicator(EQ3(Attr(x, 1), Attr(x, 2)))))
    assert applications(MUL_ONE, term) == [
        UMul((Rel(TABLE_R, x), Indicator(EQ3(Attr(x, 1), Attr(x, 2)))))
    ]


def test_a_rest_of_one_argument_is_that_argument():
    assert applications(MUL_ONE, UMul((Nat(1), Rel(TABLE_R, x)))) == [Rel(TABLE_R, x)]


def test_a_rule_does_not_apply_where_its_condition_does_not_hold():
    a = FVar("a", INT)
    is_null = Rule(
        "is_null", (a,), Indicator(IsNull(a)), Nat(0), conditions=(NotNull(a),)
    )
    assert not applications(is_null, Indicator(IsNull(Attr(x, 1))))
    assert applications(is_null, Indicator(IsNull(Const(1, INT)))) == [Nat(0)]


def test_sort_parameters_match_any_sort():
    a = FVar("a", SortParam("T"))
    same = Rule("same", (a,), Indicator(NullSafeEQ(a, a)), Nat(1))
    assert applications(same, Indicator(NullSafeEQ(Attr(x, 0), Attr(x, 0))))
    assert applications(same, Indicator(NullSafeEQ(x, x)))
    assert not applications(same, Indicator(NullSafeEQ(Attr(x, 0), Attr(x, 1))))


def test_a_parameter_under_a_binder_of_a_pattern_is_rejected():
    """A parameter stands outside the binders of `lhs` (design/normalize.md §2.1)."""
    a = FVar("a", U)
    with pytest.raises(ValueError, match="under a binder"):
        Rule("escape", (a,), Sigma(Lam(SortParam("T"), a)), a)
