"""The invariants of the terms the strategy produces
(design/normalize.md §5): what the chase, the keys and canonical summands rely on.
The soundness tests assert them after every step, so a rule that breaks one fails
a test instead of making another component loop."""

from __future__ import annotations

from parseval.ir.binding import check_scopes
from parseval.ir.terms import BVar, Rel, Term


def problems(term: Term) -> list[str]:
    """The invariants the closed term `term` breaks: each `BVar` points at an
    enclosing `Lam` of its sort, and each table atom applies to a variable."""
    check_scopes(term)
    found: list[str] = []
    seen: set[Term] = set()
    stack = [term]
    while stack:
        t = stack.pop()
        if t in seen:
            continue
        seen.add(t)
        if isinstance(t, Rel) and not isinstance(t.arg, BVar):
            found.append(f"a table atom over a term that is no variable: {t}")
        stack.extend(t.children)
    return found
