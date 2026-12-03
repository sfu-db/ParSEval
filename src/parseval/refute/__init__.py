"""Refuting equivalence (design/refute.md): one database of the suites `generate`
grows for two queries on which the reference evaluator gives them different
outcomes (`refute`), under what the caller gives (`generate.Given`), and judged by a
database system where the caller gives one (`System`)."""

from parseval.refute.pipeline import refute
from parseval.refute.refutation import (
    Agrees,
    Counterexample,
    Fails,
    Judgment,
    Refutation,
    Separates,
    System,
    Unrefuted,
)

__all__ = [
    "Agrees",
    "Counterexample",
    "Fails",
    "Judgment",
    "Refutation",
    "Separates",
    "System",
    "Unrefuted",
    "refute",
]
