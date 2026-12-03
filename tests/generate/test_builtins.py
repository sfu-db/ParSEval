"""A dialect's built-ins and a caller's functions (design/dialects.md §3.2, §3.4,
design/uexpr.md §5.11): a call is an `UninterpretedFunc` named for its declaration,
whose meaning the schema holds; `generate` evaluates it by its meaning, NULL at a NULL argument, and states it by
its `encode` where it has one, so a difference `refute` finds through it is
confirmed. A caller's function is declared as `CREATE FUNCTION` declares, by
sqlglot's name for a function it knows, and changes none of the dialect's. The
common built-ins' `encode`s give their `evaluate`s' values."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlglot import exp

from parseval.generate import generate, parameters
from parseval.generate.solving.encode import states
from parseval.ir.eval import evaluate
from parseval.ir.sorts import INT, STRING
from parseval.ir.specs import BuiltinFunction, Function, SchemaError
from parseval.ir.terms import Null, Term, UninterpretedFunc
from parseval.refute import Counterexample, refute
from parseval.solver import Kind, Valid, Z3Adapter
from parseval.sql import UserFunction, read_schema, translate
from parseval.sql.catalog import Builtin
from parseval.sql.dialects.dialect import BUILTINS

UPPER = UserFunction("upper", ("TEXT",), "TEXT", str.upper)
MY_FN = UserFunction("my_fn", ("TEXT",), "INT", len)
DDL = "CREATE TABLE p (id INT PRIMARY KEY, s VARCHAR(8))"
SCHEMA = read_schema(DDL, "postgres", [UPPER])
SHORT = "SELECT id FROM p WHERE LENGTH(s) = 3"


def _query(sql: str) -> Term:
    return translate(sql, SCHEMA)


def _subterms(term: Term) -> Iterator[Term]:
    yield term
    for child in term.children:
        yield from _subterms(child)


def _called(term: Term) -> set[str]:
    return {t.name for t in _subterms(term) if isinstance(t, UninterpretedFunc)}


def test_a_callers_function_is_called_by_every_spelling_of_its_name() -> None:
    """`UCASE` is MySQL's spelling of sqlglot's `UPPER`: one declaration names both;
    MySQL's function names are case-insensitive, though its identifiers are not
    (design/dialects.md §3.4, §6.6)."""
    assert _called(_query("SELECT LENGTH(s), UPPER(s) FROM p")) == {
        "length",
        "public.upper",
    }
    mysql = read_schema(DDL, "mysql", [UPPER, MY_FN])
    assert _called(translate("SELECT UCASE(s), MY_FN(s) FROM p", mysql)) == {
        "upper",
        "my_fn",
    }


@pytest.mark.parametrize(
    ("function", "dialect"),
    [
        (UserFunction("length", ("TEXT",), "INT", len), "postgres"),
        (UserFunction("instr", ("TEXT", "TEXT"), "INT", str.find), "sqlite"),
        (UserFunction("random", (), "REAL", float), "sqlite"),
    ],
    ids=["a built-in", "a spelling of a built-in", "a volatile function"],
)
def test_a_caller_changes_none_of_the_dialects_functions(
    function: UserFunction, dialect: str
) -> None:
    """A name whose calls the dialect's catalog reads, under any spelling, or a
    volatile one, would never reach a caller's meaning (design/dialects.md §3.4)."""
    with pytest.raises(SchemaError, match="reads its calls as"):
        read_schema(DDL, dialect, [function])


@pytest.mark.parametrize(
    "declared",
    [
        (
            "CREATE FUNCTION nvl(a INT, b INT) RETURNS INT AS 'select 1' "
            "LANGUAGE sql IMMUTABLE"
        ),
        (
            "CREATE FUNCTION soundex(a TEXT, b TEXT) RETURNS INT AS 'select 1' "
            "LANGUAGE sql IMMUTABLE"
        ),
    ],
    ids=["a name the catalog reads", "an arity sqlglot does not read"],
)
def test_ddl_declares_any_function_it_creates(declared: str) -> None:
    """DDL is read as given: a declaration whose calls the catalog reads, or that
    sqlglot reads with another arity, is no fault of the schema (design/dialects.md
    §3)."""
    assert read_schema(f"{DDL}; {declared}", "postgres").functions


COVERED = [
    ("SELECT STRPOS(s, 'a') FROM p", "postgres", "strpos"),
    ("SELECT INSTR(s, 'a') FROM p", "sqlite", "strpos"),
    ("SELECT s || id FROM p", "postgres", "concat"),
    ("SELECT INSTR(s, 'a', 2) FROM p", "duckdb", "STR_POSITION"),
    ("SELECT LENGTH(s) FROM p", "mysql", "LENGTH"),
    ("SELECT POSITION('a' IN s) FROM p", "snowflake", "STR_POSITION"),
    ("SELECT LENGTH(id) FROM p", "postgres", "LENGTH"),
]


@pytest.mark.parametrize(
    ("sql", "dialect", "name"),
    COVERED,
    ids=[
        "strpos",
        "instr",
        "a number cast to text by ||",
        "a start position",
        "bytes",
        "clamped",
        "of a number",
    ],
)
def test_a_builtin_covers_the_calls_its_signature_matches(
    sql: str, dialect: str, name: str
) -> None:
    """A built-in's signature covers a call with its number of arguments, each of
    its parameter's sort, and no setting that selects another meaning; any other
    call stays uninterpreted (design/dialects.md §3.2, §3.3)."""
    schema = read_schema(DDL, dialect)
    assert _called(translate(sql, schema)) == {name}


def test_the_schema_holds_the_meanings_of_its_builtins_and_functions() -> None:
    entry = BUILTINS[exp.Length]
    assert isinstance(entry, Builtin) and SCHEMA.builtin("length") is entry.function
    found = SCHEMA.builtin("public.upper")
    assert found is not None and found.evaluate("ab") == "AB"
    assert read_schema(DDL, "postgres").builtin("public.upper") is None


def test_an_encode_needs_a_strict_builtin() -> None:
    with pytest.raises(ValueError, match="strict"):
        BuiltinFunction(
            Function(("f",), (STRING,), INT), evaluate=len, encode=len, strict=False
        )


def test_generate_evaluates_a_function_by_its_meaning_and_null_without_it() -> None:
    """`str.upper(None)` would fail: a strict function is NULL without evaluating."""
    found = parameters(SCHEMA).functions
    call = UninterpretedFunc("public.upper", (Null(STRING),), STRING)
    assert found(call, ("ab",)) == "AB"
    assert found(call, (None,)) is None


def test_generate_states_a_builtin_that_has_an_encode() -> None:
    """`length` has an `encode`; a caller's function has none (design/dialects.md
    §3.4)."""
    calls = {
        t.name: t
        for t in _subterms(_query("SELECT LENGTH(s), UPPER(s) FROM p"))
        if isinstance(t, UninterpretedFunc)
    }
    assert states(calls["length"], SCHEMA) and not states(calls["public.upper"], SCHEMA)


def test_a_suite_reaches_a_condition_on_an_encoded_builtin() -> None:
    """The solver chooses `s` of length 3, by `encode`: some database of the suite
    gives the query a row."""
    q = _query(SHORT)
    suite = generate(q, SCHEMA, Z3Adapter)
    assert any(evaluate(q, d, parameters(SCHEMA)) for d in suite.databases)


def test_a_difference_through_a_builtin_is_confirmed() -> None:
    found = refute(_query(SHORT), _query("SELECT id FROM p"), SCHEMA, Z3Adapter)
    assert isinstance(found, Counterexample) and found.confirmed


def test_a_difference_through_a_callers_function_is_confirmed() -> None:
    """`UPPER(s)` and `s || 'x'` differ on every row; the difference reads `upper` by
    the caller's meaning, no default (design/api.md §6, design/refute.md §1)."""
    found = refute(
        _query("SELECT UPPER(s) FROM p"),
        _query("SELECT s || 'x' FROM p"),
        SCHEMA,
        Z3Adapter,
    )
    assert isinstance(found, Counterexample) and found.confirmed


# ---- the common built-ins -------------------------------------------------------------

TEXTS = ["", "a", "ab", "abcab", "ba", "é1", "  "]
BUILTINS_OF = {
    cls: entry.function for cls, entry in BUILTINS.items() if isinstance(entry, Builtin)
}
CALLS = [
    *((BUILTINS_OF[exp.DPipe], (a, b)) for a in TEXTS for b in TEXTS),
    *((BUILTINS_OF[exp.Length], (a,)) for a in TEXTS),
    *((BUILTINS_OF[exp.StrPosition], (a, b)) for a in TEXTS for b in TEXTS),
]


@pytest.mark.parametrize(
    ("builtin", "args"), CALLS, ids=[f"{b.name}{args}" for b, args in CALLS]
)
def test_a_common_builtin_encodes_what_it_evaluates(
    builtin: BuiltinFunction, args: tuple[str, ...]
) -> None:
    solver = Z3Adapter()
    assert builtin.encode is not None
    values = [solver.literal(a, Kind.STRING) for a in args]
    found = builtin.encode(solver, *values)
    result = builtin.evaluate(*args)
    kind = Kind.STRING if isinstance(result, str) else Kind.INT
    goal = solver.eq(found, solver.literal(result, kind))
    assert isinstance(solver.check([], goal), Valid)
