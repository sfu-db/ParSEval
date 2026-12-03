"""The packages of `parseval` form layers (design/refute.md §2): each imports only the
packages below it."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1] / "src" / "parseval"

# What each top-level package or module of `parseval` may import (design/refute.md §2).
BELOW: dict[str, frozenset[str]] = {
    "ir": frozenset(),
    "normalize": frozenset({"ir"}),
    "solver": frozenset({"ir"}),
    "sql": frozenset({"ir", "solver"}),
    "generate": frozenset({"ir", "normalize", "solver"}),
    "refute": frozenset({"generate", "ir", "solver"}),
    "cover": frozenset({"db_manager", "generate", "ir", "normalize", "sql"}),
    "db_manager": frozenset({"generate", "ir", "sql"}),
    "main": frozenset(
        {"cover", "db_manager", "generate", "ir", "refute", "solver", "sql"}
    ),
    "__init__": frozenset({"main"}),
}


def _layer(path: Path) -> str:
    return path.relative_to(ROOT).parts[0].removesuffix(".py")


def _imported(path: Path) -> set[str]:
    """The top-level packages of `parseval` that the module at `path` imports."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        match node:
            case ast.ImportFrom(module="parseval", names=names, level=0):
                found.update(alias.name for alias in names)
            case ast.ImportFrom(module=str(module), level=0) if module.startswith(
                "parseval."
            ):
                found.add(module.split(".")[1])
            case ast.Import(names=names):
                found.update(
                    a.name.split(".")[1]
                    for a in names
                    if a.name.startswith("parseval.")
                )
    return found


MODULES = sorted(ROOT.rglob("*.py"))


def test_every_layer_is_listed() -> None:
    assert {_layer(path) for path in MODULES} == set(BELOW)


@pytest.mark.parametrize(
    "path", MODULES, ids=[str(p.relative_to(ROOT)) for p in MODULES]
)
def test_a_module_imports_only_the_layers_below_its_own(path: Path) -> None:
    layer = _layer(path)
    assert _imported(path) - {layer} <= BELOW[layer]


# The modules that may build or read `At`: the IR that defines and evaluates it, the
# shared encoding that states it, and the concolic run and the core that build maps
# of the database's rows (design/uexpr.md §4.2, design/generate.md §6.5).
AT_READERS = frozenset(
    {
        "ir/terms/__init__.py",
        "ir/terms/scalar.py",
        "ir/eval.py",
        "ir/printer.py",
        "solver/encode.py",
        "generate/propose/concolic.py",
        "generate/solving/rows.py",
    }
)


def test_only_the_concolic_run_and_what_reads_its_terms_name_at() -> None:
    """`At` appears only in the concolic run's terms: the translation, `spnf` and its
    rules, the walk and the abstraction never meet one, so none of them names it."""
    naming = {
        str(path.relative_to(ROOT))
        for path in MODULES
        if any(
            isinstance(node, ast.ImportFrom)
            and any(alias.name in ("At", "FiniteMap") for alias in node.names)
            for node in ast.walk(ast.parse(path.read_text()))
        )
        or path.name == "scalar.py"
        and "class At(" in path.read_text()
    }
    assert naming <= AT_READERS, naming - AT_READERS
