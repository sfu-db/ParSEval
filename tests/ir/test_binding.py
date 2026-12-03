"""Locally nameless binding (design/uexpr.md §3): fresh names, `shift`,
`instantiate` and `abstract` on de Bruijn indices, free variables, and the scope
checks."""

import pytest

from parseval.ir.binding import (
    abstract,
    check_scopes,
    free_vars,
    fresh,
    instantiate,
    shift,
)
from parseval.ir.sorts import INT, STRING, TupleSort
from parseval.ir.terms import (
    Add,
    Attr,
    BVar,
    Const,
    FVar,
    Indicator,
    Lam,
    NullSafeEQ,
    Rel,
    Sigma,
    SortError,
    Term,
)

ROW = TupleSort((INT, STRING))
one = Const(1, INT)


def b(index: int) -> BVar:
    return BVar(index, INT)


def test_fresh_names_are_unique() -> None:
    names = {fresh(INT).name for _ in range(100)}
    assert len(names) == 100
    assert fresh(INT, "t").name.startswith("t#")


def test_shift_moves_dangling_indices_only() -> None:
    term = Add(b(0), Attr(BVar(0, ROW), 0))
    assert shift(term, 2) == Add(b(2), Attr(BVar(2, ROW), 0))
    under_lam = Lam(INT, Add(b(0), b(1)))  # b(0) bound, b(1) dangling
    assert shift(under_lam, 3) == Lam(INT, Add(b(0), b(4)))
    assert shift(Add(b(0), b(1)), 5, cutoff=1) == Add(b(0), b(6))


def test_shifting_by_n_then_back_or_by_zero_gives_the_term_back() -> None:
    term = Lam(INT, Add(b(0), Add(b(1), b(2))))
    assert shift(shift(term, 4), -4) == term
    assert shift(term, 0) == term


def test_shift_below_zero_fails() -> None:
    with pytest.raises(ValueError):
        shift(b(0), -1)


def under_sigma(term: Term) -> Sigma:
    """Σ_r [term ≡ r.0]: `term` sits under one binder, where r = BVar(0)."""
    return Sigma(Lam(ROW, Indicator(NullSafeEQ(term, Attr(BVar(0, ROW), 0)))))


def test_instantiate_shifts_argument_under_inner_binders() -> None:
    # (λx. Σ_r [x ≡ r.0])(z) with a dangling z = BVar(0): under Σ, z becomes BVar(1)
    lam = Lam(INT, under_sigma(b(1)))
    assert instantiate(lam, b(0)) == under_sigma(b(1))
    assert instantiate(lam, b(3)) == under_sigma(b(4))


def test_instantiate_lowers_outer_indices() -> None:
    # λx. x + w, with w = BVar(1) referring outside the Lam
    lam = Lam(INT, Add(b(0), b(1)))
    assert instantiate(lam, one) == Add(one, b(0))
    assert instantiate(Lam(INT, Add(b(0), one)), one) == Add(one, one)


def test_instantiate_checks_the_argument_sort() -> None:
    with pytest.raises(SortError):
        instantiate(Lam(INT, b(0)), Const("a", STRING))


def test_abstract_binds_the_variable_and_raises_dangling_indices() -> None:
    x = fresh(INT, "x")
    assert abstract(x, Add(x, one)) == Lam(INT, Add(b(0), one))
    assert abstract(x, under_sigma(x)) == Lam(INT, under_sigma(b(1)))
    # A dangling index is raised past the new binder.
    assert abstract(x, Add(x, b(0))) == Lam(INT, Add(b(0), b(1)))


def test_abstract_leaves_other_free_variables() -> None:
    x, y = fresh(INT, "x"), fresh(INT, "y")
    lam = abstract(x, Add(x, y))
    assert lam == Lam(INT, Add(b(0), y))
    assert free_vars(lam) == {y}


def test_free_vars_are_the_named_variables_of_a_term() -> None:
    x, y = FVar("x", INT), FVar("y", INT)
    assert free_vars(Lam(INT, Add(Add(x, b(0)), y))) == {x, y}
    assert free_vars(one) == frozenset()


def test_check_scopes_rejects_a_dangling_index_and_a_variable_of_another_sort() -> None:
    check_scopes(
        Lam(ROW, Sigma(Lam(INT, Indicator(NullSafeEQ(b(0), Attr(BVar(1, ROW), 0))))))
    )
    check_scopes(Lam(INT, b(0)))
    with pytest.raises(ValueError):
        check_scopes(Lam(INT, b(1)))
    with pytest.raises(SortError):
        check_scopes(Lam(ROW, Rel(("R",), BVar(0, TupleSort((INT,))))))
    with pytest.raises(SortError):
        check_scopes(Lam(ROW, b(0)))
