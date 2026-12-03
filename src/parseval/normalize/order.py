"""The total order on terms (design/normalize.md §3.1): by class name, then by fields,
with sorts and constants compared by value. De Bruijn indices make it α-invariant."""

from __future__ import annotations

from datetime import date, datetime, time
from enum import Enum
from fractions import Fraction

from parseval.ir.sorts import Sort
from parseval.ir.terms import Term
from parseval.ir.terms.base import per_term


@per_term
def term_key(term: Term) -> tuple[object, ...]:
    """A key whose order is the total order on terms."""
    return (
        type(term).__name__,
        tuple(_field(getattr(term, name)) for name in type(term).__match_args__),  # type: ignore[attr-defined]
    )


def smaller(left: Term, right: Term) -> bool:
    return term_key(left) < term_key(right)


def _field(value: object) -> tuple[int, object]:
    """A key for one field value, tagged by kind so that any two compare."""
    match value:
        case Term():
            return 6, term_key(value)
        case tuple():
            return 7, tuple(_field(item) for item in value)
        case None:
            return 0, 0
        case bool():
            return 1, value
        case int() | float() | Fraction():
            return 2, value
        case str():
            return 3, value
        case datetime():
            return 4, (
                value.date().toordinal(),
                value.time().isoformat(),
                str(value.tzinfo),
            )
        case date():
            return 4, (value.toordinal(), "", "")
        case time():
            return 4, (0, value.isoformat(), "")
        case Sort() | Enum():
            return 5, repr(value)
    raise TypeError(f"no order on the field value {value!r}")
