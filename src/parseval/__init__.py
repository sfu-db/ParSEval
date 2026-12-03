"""parseval: find a database that tells two SQL queries apart (design/uexpr.md). Its
public API is `parseval.main`'s (design/api.md), re-exported here and loaded on first
use, so importing a part of the package does not load the whole engine."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from parseval.main import (
        BranchCoverage,
        BranchStatus,
        Counterexample,
        CoverageResult,
        DDLError,
        GenerationResult,
        ParsevalError,
        QueryError,
        RunResult,
        SchemaError,
        UnsupportedError,
        UserFunction,
        Verdict,
        coverage,
        disprove,
        instantiate_db,
    )

__all__ = [
    "BranchCoverage",
    "BranchStatus",
    "Counterexample",
    "CoverageResult",
    "DDLError",
    "GenerationResult",
    "ParsevalError",
    "QueryError",
    "RunResult",
    "SchemaError",
    "UnsupportedError",
    "UserFunction",
    "Verdict",
    "coverage",
    "disprove",
    "instantiate_db",
]


def __getattr__(name: str) -> Any:
    """The public name `name`, from `parseval.main` (PEP 562)."""
    if name not in __all__:
        raise AttributeError(f"module 'parseval' has no attribute {name!r}")
    found = getattr(import_module("parseval.main"), name)
    globals()[name] = found
    return found
