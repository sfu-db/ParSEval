"""`order.*`: a LIMIT that keeps every row (design/normalize.md §3.2)."""

from __future__ import annotations

from collections.abc import Iterator

from parseval.ir.facts import Facts, Rows
from parseval.ir.terms import Const, Limit, Null, Term
from parseval.normalize.rule import Procedure
from parseval.normalize.rules.common import one


def _keep_all(term: Term, facts: Facts) -> Iterator[Term]:
    """`Limit(B, n, o)` → `B` for no offset `o`, 0 or NULL, and a count `n` that is
    NULL, no limit, or a constant `B` has at most `n` rows of (design/normalize.md
    §3.2)."""
    if not isinstance(term, Limit):
        return
    offset = term.offset
    if not (isinstance(offset, Const) and offset.value == 0) and not isinstance(
        offset, Null
    ):
        return
    match term.count:
        case Null():
            yield from one(term.bag, facts)
        case Const(value=int(n)) if n >= 0:
            yield from one(term.bag, facts, Rows(term.bag, n))


RULES = (Procedure("order.limit", _keep_all, (Limit,)),)
