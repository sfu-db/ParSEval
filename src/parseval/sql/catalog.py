"""`catalog`: the entries of a dialect's catalog of functions (design/dialects.md §3),
each a rewrite into IR terms or a built-in, an `UninterpretedFunc` named for the
dialect whose meaning the schema holds; and every other function, an
`UninterpretedFunc` (design/uexpr.md §5.9) named and typed by sqlglot, with the readers
of a sqlglot call that build one, for the translator's aggregates and windows
too."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from parseval.ir.sorts import ScalarSort
from parseval.ir.specs import BuiltinFunction
from parseval.ir.terms import Term, UninterpretedFunc
from parseval.sql.datatypes import sort_of
from parseval.sql.errors import Feature, UnsupportedError

if TYPE_CHECKING:
    from parseval.sql.expressions import Expressions

# How a rewrite translates a call: the translator, the call (of the entry's class),
# the sort an untyped literal takes; None for a call it does not state, which is
# any other function (§3.2.1).
Translation = Callable[["Expressions", Any, "ScalarSort | None"], Term | None]
# A catalog's key: sqlglot's class of a call, or the upper-case name of a call
# sqlglot does not know (`exp.Anonymous`).
Key = type[exp.Expr] | str


@dataclass(frozen=True, slots=True)
class Rewrite:
    """A function the IR states: `translate` gives its terms (§3.1); `reads`, the
    settings of a call it reads, none by default (§3.2.1)."""

    translate: Translation
    reads: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Builtin:
    """A built-in (§3.2): its signature and meaning, and `casting`, the setting
    that says the system casts a call's operands to the parameters' sorts, as
    sqlglot's `safe` on `||`; None for none (§3.2.1)."""

    function: BuiltinFunction
    casting: str | None = None


# A catalog's entry (§3.1, §3.2).
Entry = Rewrite | Builtin


@dataclass(frozen=True, slots=True)
class UserFunction:
    """A function a caller gives a meaning (§3.4, design/api.md §6): its name as SQL
    calls it, its parameters' and result's SQL types in the dialect, and its value
    from the argument values, as the evaluator holds them (a decimal a `Fraction`);
    `strict`, NULL at a NULL argument without evaluating."""

    name: str
    params: tuple[str, ...]
    returns: str
    evaluate: Callable[..., object]
    strict: bool = True


def key(node: exp.Expr) -> Key:
    """`node`'s key in a catalog: its sqlglot class, or the name of an
    `exp.Anonymous`."""
    return node.name.upper() if isinstance(node, exp.Anonymous) else type(node)


def uninterpreted(expressions: Expressions, node: exp.Expr) -> Term:
    """The `UninterpretedFunc` of the call `node`, of its translated arguments: a
    function the catalog does not list (§3.3)."""
    args = tuple(expressions.translate(arg) for arg in arguments(node))
    return UninterpretedFunc(name(node), args, result_sort(node), options(node))


def covered(
    expressions: Expressions,
    entry: Entry,
    node: exp.Expr,
    expected: ScalarSort | None,
) -> Term | None:
    """The terms of the call `node` by `entry`, `expected` the sort an untyped
    literal takes, None for a call it does not cover,
    which is any other function (§3.2.1): one with a setting the entry does not
    read, a built-in's arguments matching no signature, a rewrite's it does not
    state."""
    given = settings(node)
    match entry:
        case Rewrite(translate=translate, reads=reads):
            if given.keys() - reads:
                return None
            return translate(expressions, node, expected)
        case Builtin(function=function, casting=casting):
            implicit = casting is not None and given.pop(casting, None) == "True"
            if given:
                return None
            found = expressions.called(arguments(node), (function.function,), implicit)
            if found is None:
                return None
            _, args = found
            return UninterpretedFunc(function.name, args, function.result)


def declared_name(node: exp.Expr) -> str:
    """The name a call is declared by (§3): sqlglot's for a function it knows, so
    every spelling of it is one name; a function it does not know, as written."""
    return node.name if isinstance(node, exp.Anonymous) else name(node)


def settings(node: exp.Expr) -> dict[str, str]:
    """The settings of a call, its arguments that are not expressions: `options`,
    but an `exp.Anonymous`'s name."""
    found = dict(options(node))
    if isinstance(node, exp.Anonymous):
        found.pop("this", None)
    return found


# ---- reading a sqlglot call ------------------------------------------------------


def name(node: exp.Expr) -> str:
    """sqlglot's name for a built-in, so dialect spellings coincide; an operator
    that is no function, such as `LIKE` or `||`, by its sqlglot kind."""
    return node.sql_name() if isinstance(node, exp.Func) else node.key.upper()


def options(node: exp.Expr) -> tuple[tuple[str, str], ...]:
    """The settings of a built-in that are not expressions, e.g. TRIM's
    `position=LEADING`, sorted by key."""
    return tuple(
        sorted(
            (k, str(value))
            for k, value in node.args.items()
            if value is not None and not isinstance(value, (exp.Expr, list))
        )
    )


def arguments(node: exp.Expr) -> list[exp.Expr]:
    """The argument expressions of a call, in sqlglot's argument order; an
    `exp.Anonymous`'s `this` is its name."""
    found: list[exp.Expr] = []
    for k in node.arg_types:
        if k == "this" and isinstance(node, exp.Anonymous):
            continue
        value = node.args.get(k)
        if isinstance(value, exp.Expr):
            found.append(value)
        elif isinstance(value, list):
            found.extend(item for item in value if isinstance(item, exp.Expr))
    return found


def result_sort(node: exp.Expr) -> ScalarSort:
    """The sort of a built-in's result, from sqlglot's `annotate_types`; a built-in
    it leaves untyped has no known signature."""
    if node.type is None or node.type.this == exp.DataType.Type.UNKNOWN:
        raise UnsupportedError(Feature.UNKNOWN_FUNCTION, node.sql())
    return sort_of(node.type)
