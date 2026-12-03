"""The rules, in the order `spnf` tries them (design/normalize.md §1, §3)."""

from parseval.normalize.rule import AnyRule
from parseval.normalize.rules import (
    beta,
    canonical,
    empty,
    indicator,
    logic,
    order,
    scalar,
    semiring,
    sigma,
    squash,
    support,
)

SPNF: tuple[AnyRule, ...] = (
    *beta.RULES,
    *scalar.RULES,
    *logic.RULES,
    *indicator.RULES,
    *squash.RULES,
    *support.RULES,
    *semiring.RULES,
    *sigma.RULES,
    *empty.RULES,
    *order.RULES,
    *canonical.RULES,
)
