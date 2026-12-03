"""`parameters`: what the evaluator reads besides a database, as `generate` evaluates
(design/generate.md §1): τ by the printed row, one statement moment and zone, the
schema's built-ins by their meanings (design/dialects.md §3.2, §3.4), and every other
uninterpreted function by the caller's oracle where it answers, else at its sort's
default, the points so read recorded; and what the caller gives (`Given`)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from parseval.ir.eval import FAILING, Params, Value
from parseval.ir.specs import Schema
from parseval.ir.terms import UninterpretedFunc
from parseval.ir.values import MOMENT, default

Point = tuple[str, tuple[Value, ...]]

# The statement moment unless a caller gives a system's (design/api.md §3).
NOW = MOMENT.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Answer:
    """An oracle's value of a function at a point (design/generate.md §2)."""

    value: Value


# A caller's values of the functions no meaning states, at a point; None where it
# gives none (design/generate.md §2).
Oracle = Callable[[UninterpretedFunc, tuple[Value, ...]], Answer | None]


@dataclass(frozen=True, slots=True)
class Given:
    """What a caller gives the evaluation besides the database (design/generate.md §1):
    the statement moment, and an oracle for the functions no meaning states, a
    system's with a connection (design/api.md §3, §6)."""

    now: datetime = NOW
    oracle: Oracle | None = None


GIVEN = Given()


def parameters(
    schema: Schema, points: list[Point] | None = None, given: Given = GIVEN
) -> Params:
    """The parameters `generate` evaluates under, for databases of `schema`: τ by the
    printed row, the statement moment `given.now` in UTC, each of the schema's
    built-ins by its `evaluate`, NULL at a NULL argument when it is strict, and every
    other uninterpreted function by `given.oracle` where it answers, else at its
    sort's default, the points of those so read appended to `points`. A failing
    partial operation (`undefined:…`, design/uexpr.md §5.4) is no function a system
    has: the oracle is never asked it, so its point marks the failure."""
    oracle = given.oracle

    def functions(f: UninterpretedFunc, args: tuple[Value, ...]) -> Value:
        builtin = schema.builtin(f.name)
        if builtin is not None:
            if builtin.strict and None in args:
                return None
            return builtin.evaluate(*args)
        answer = None
        if oracle is not None and not f.name.startswith(FAILING):
            answer = oracle(f, args)
        if answer is not None:
            return answer.value
        if points is not None:
            points.append((f.name, args))
        return default(f.sort)

    return Params(tiebreak=repr, now=given.now, zone=UTC, functions=functions)
