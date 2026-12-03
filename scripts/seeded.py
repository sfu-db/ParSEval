"""Seeded random inputs for the reference evaluator: parameters (τ, `Now()`, ζ and
an interpretation of the uninterpreted functions) and small databases that satisfy
a schema's constraints (design/normalize.md §9), and what a term observes on them."""

from __future__ import annotations

import hashlib
import random
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta, timezone
from fractions import Fraction
from zoneinfo import ZoneInfo

from parseval.generate.instance.integrity import Constraints, keyed
from parseval.ir.eval import (
    Database,
    Params,
    Row,
    Value,
    evaluate,
    evaluate_value,
)
from parseval.ir.sorts import (
    BoolSort,
    DateSort,
    DecimalSort,
    FloatSort,
    FnSort,
    IntSort,
    ScalarSort,
    StringSort,
    TimeSort,
    TimestampSort,
    TimestampTZSort,
)
from parseval.ir.specs import Schema, Table
from parseval.ir.terms import Term, UninterpretedFunc

ZONES = (UTC, ZoneInfo("America/New_York"), timezone(timedelta(hours=5, minutes=30)))
STRINGS = ("", "a", "b", "ab", "B", "ba")


def _random_value(sort: ScalarSort, rng: random.Random) -> Value:
    """A non-NULL value of `sort` from a small domain, so values repeat."""
    match sort:
        case BoolSort():
            return rng.random() < 0.5
        case IntSort():
            return rng.randint(-2, 3)
        case DecimalSort(precision=p, scale=s):
            scale = 2 if s is None else s
            value = Fraction(rng.randint(-300, 300), 100)
            value = Fraction(round(value * 10**scale), 10**scale)
            if p is not None and abs(value * 10**scale) >= 10**p:
                return Fraction(0)
            return value
        case FloatSort():
            return rng.choice((-1.5, 0.0, 0.5, 1.0, 2.25))
        case StringSort(length=n):
            text = rng.choice(STRINGS)
            return text if n is None else text[:n]
        case DateSort():
            return date(2024, 1, 31) + timedelta(days=rng.randint(-40, 40))
        case TimeSort():
            return time(rng.randint(0, 23), rng.choice((0, 30)))
        case TimestampSort():
            return datetime(2024, 3, 10, 1, 30) + timedelta(hours=rng.randint(-30, 30))
        case TimestampTZSort():
            local = datetime(2024, 3, 10, 6, 30) + timedelta(hours=rng.randint(-30, 30))
            return local.replace(tzinfo=UTC)
    raise TypeError(sort)


def _seeded_interpretation(seed: int):
    """A deterministic random interpretation: each point gets a random value of the
    function's sort, or NULL. It also interprets the partial operations where they
    fail (design/uexpr.md §5.4)."""

    def interpret(func: UninterpretedFunc, args: tuple[Value, ...]) -> Value:
        rng = random.Random(repr((seed, func.name, func.options, args)))
        if rng.random() < 0.2:
            return None
        return _random_value(func.sort, rng)

    return interpret


def seeded_params(seed: int) -> Params:
    rng = random.Random(seed)

    def tiebreak(row: Row) -> tuple[str, str]:
        text = repr(row)
        return hashlib.sha256(f"{seed}:{text}".encode()).hexdigest(), text

    now = datetime(2024, 3, 10, 7, 0, tzinfo=UTC) + timedelta(
        hours=rng.randint(-24, 24)
    )
    return Params(tiebreak, now, rng.choice(ZONES), _seeded_interpretation(seed))


def random_database(schema: Schema, seed: int, size: int = 3) -> Database:
    """A database with up to `size` rows per table that satisfies every constraint:
    NOT NULL, keys, foreign keys (MATCH SIMPLE) and CHECK constraints."""
    rng = random.Random(seed)
    params = seeded_params(seed)
    constraints = Constraints({t.name: {} for t in schema.tables}, schema, params)
    db = constraints.database
    for table in _in_reference_order(schema):
        for _ in range(size * 3):
            rows = db[table.name]
            if len(rows) >= size:
                break
            row = _random_row(table, schema, db, rows, rng)
            if row is None or (row in rows and keyed(table, row)):
                continue
            if not constraints.fits(table, row):
                continue
            n = rows.get(row, 0) + (1 if table.keys else rng.choice((1, 1, 2)))
            constraints.add(table, row, n)
    return db


def observed(term: Term, schema: Schema, seed: int, size: int = 3) -> object:
    """What the closed `term` observes on the database of `seed` with up to `size`
    rows per table (design/uexpr.md §6): a query's bag as a `Counter`, an ordered
    query's list of rows, and the value of a scalar or U term."""
    db, params = random_database(schema, seed, size), seeded_params(seed)
    if not isinstance(term.sort, FnSort):
        return evaluate_value(term, db, params)
    result = evaluate(term, db, params)
    return Counter(result) if isinstance(result, dict) else result


def _in_reference_order(schema: Schema) -> list[Table]:
    """Referenced tables before the tables referencing them; cycles in any order."""
    done: list[Table] = []
    pending = list(schema.tables)
    while pending:
        ready = [
            t
            for t in pending
            if all(
                fk.table == t.name or schema.table(fk.table) in done
                for fk in t.foreign_keys
            )
        ]
        if not ready:
            ready = [pending[0]]
        for table in ready:
            pending.remove(table)
            done.append(table)
    return done


def _random_row(
    table: Table, schema: Schema, db: Database, rows: dict[Row, int], rng: random.Random
) -> Row | None:
    """A random row whose foreign keys reference existing rows, or are NULL."""
    values: list[Value] = []
    for column in table.columns:
        if column.nullable and rng.random() < 0.25:
            values.append(None)
        else:
            values.append(_random_value(column.sort, rng))
    for fk in table.foreign_keys:
        positions = [table.index(name) for name in fk.columns]
        if all(values[i] is None for i in positions):
            continue
        target = rows if fk.table == table.name else db.get(fk.table, {})
        if not target:  # nothing to reference yet: NULL, if allowed
            if any(not table.columns[i].nullable for i in positions):
                return None
            for i in positions:
                values[i] = None
            continue
        referenced = rng.choice(list(target))
        target_table = schema.table(fk.table)
        for i, name in zip(positions, fk.references):
            values[i] = referenced[target_table.index(name)]
    return tuple(values)
