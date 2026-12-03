"""Generating databases for a query (design/generate.md): its generation, an iterator
of its databases as proposals are kept (`generation`), its suite (`generate`), the
parameters it evaluates under and what a caller gives them (`Given`: a statement
moment, `NOW` by default, and an oracle)."""

from parseval.generate.generation import Generation, Suite, generate, generation
from parseval.generate.parameters import (
    GIVEN,
    NOW,
    Answer,
    Given,
    Oracle,
    parameters,
)

__all__ = [
    "GIVEN",
    "NOW",
    "Answer",
    "Generation",
    "Given",
    "Oracle",
    "Suite",
    "generate",
    "generation",
    "parameters",
]
