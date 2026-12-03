"""Checks of the examples (tests/examples.py): their sorts and scopes, round trips
through the binding operations, and the de Bruijn `left_join` against the same term
built from named variables."""

import pytest
from examples import (
    EXAMPLES,
    INT1,
    JOINED,
    LAMBDAS,
    SET_OPERATIONS,
    R,
    S,
    combine,
    left_join,
    mul,
    row,
    s_b,
    same,
    select_where,
    set_operation,
)

from parseval.ir.binding import (
    abstract,
    check_scopes,
    free_vars,
    fresh,
    instantiate,
)
from parseval.ir.sorts import INT
from parseval.ir.terms import (
    EQ3,
    App,
    Attr,
    BVar,
    Indicator,
    Lam,
    Null,
    Rel,
    Sigma,
    Term,
    UAdd,
    UNot,
)

# The examples no translation is compared with (tests/sql/test_translate.py); the
# translation checks the scopes of the others. The set operations differ only in
# the combinator, so one stands for all.
UNTRANSLATED = ["left_join", "correlated_exists", SET_OPERATIONS[0]]


@pytest.mark.parametrize("name", UNTRANSLATED)
def test_an_untranslated_example_is_closed_well_scoped_and_of_its_sort(
    name: str,
) -> None:
    term, sort = EXAMPLES[name]
    assert term.sort == sort
    check_scopes(term)
    assert free_vars(term) == frozenset()


@pytest.mark.parametrize(
    "name", [name for name in LAMBDAS if name not in SET_OPERATIONS[1:]]
)
def test_open_then_abstract_round_trips(name: str) -> None:
    query = EXAMPLES[name][0]
    assert isinstance(query, Lam)
    var = fresh(query.param)
    body = instantiate(query, var)
    assert free_vars(body) == {var}
    assert abstract(var, body) == query
    # Instantiating with its own bound variable is the identity.
    assert instantiate(query, BVar(0, query.param)) == query.body


# ---- rebuilt with named variables: α-equivalence ------------------------------


def test_the_left_join_built_from_named_variables_is_the_de_bruijn_one() -> None:
    t, r, s, s2 = fresh(JOINED, "t"), fresh(R, "r"), fresh(S, "s"), fresh(S, "s")
    on = Indicator(EQ3(Attr(r, 2), Attr(s, 1)))
    out = row(*(Attr(r, i) for i in range(3)), Attr(s, 0), Attr(s, 1))
    matched = Sigma(
        abstract(
            r, Sigma(abstract(s, mul(Rel(("r",), r), Rel(("s",), s), on, same(t, out))))
        )
    )
    inner_on = Indicator(EQ3(Attr(r, 2), Attr(s2, 1)))
    no_match = UNot(Sigma(abstract(s2, mul(Rel(("s",), s2), inner_on))))
    padded = row(*(Attr(r, i) for i in range(3)), Null(INT), Null(INT))
    unmatched = Sigma(abstract(r, mul(Rel(("r",), r), no_match, same(t, padded))))
    assert abstract(t, UAdd((matched, unmatched))) == left_join()


# ---- inlining needs shifting ------------------------------------------------


def test_inlining_a_set_operation_shifts_its_argument() -> None:
    """β-reduce Q1(t) and Q2(t) in place under λt: `t = BVar(0)` must shift under
    the inner binders of Q1 and Q2. The combinator binds nothing, so one stands for
    all."""
    op = SET_OPERATIONS[0]
    query = set_operation(op)
    t0 = BVar(0, INT1)

    def inline(term: Term) -> Term:
        if isinstance(term, App) and isinstance(term.fn, Lam):
            return instantiate(term.fn, term.arg)
        return term.rebuild(tuple(inline(child) for child in term.children))

    inlined = Lam(INT1, inline(query.body))
    check_scopes(inlined)

    t = fresh(INT1, "t")
    q1, q2 = instantiate(select_where(), t), instantiate(s_b(), t)
    expected_body = combine(op, q1, q2)
    assert inlined == abstract(t, expected_body)
    assert instantiate(select_where(), t0) == select_where().body
