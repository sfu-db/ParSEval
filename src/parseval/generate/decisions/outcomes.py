"""`outcomes`: decisions, their outcomes, a branch as one outcome of one decision
term, and what became of it (design/generate.md §3.1, §3.2, §3.8)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from parseval.ir.terms import Term


class Kind(Enum):
    """The kinds of decisions (§3.1)."""

    SUMMAND = "summand"
    CONDITION = "condition"
    JOIN = "join"
    SQUASH = "squash"  # `‖B‖`: the size of a group
    GROUPS = "groups"  # a bag `λt. ‖B(t)‖`: how many groups
    NEGATION = "negation"  # `UNot(B)`
    DIFFERENCE = "difference"  # `∸`, `min`
    AGGREGATE = "aggregate"
    SCALAR = "scalar subquery"
    CASE = "case"
    ORDER = "order"
    LIMIT = "limit"
    QUERY = "query"  # the query as a whole: whether a database is productive


class Outcome(Enum):
    """The outcomes of the decisions (§3.2)."""

    POSITIVE = "positive"  # a summand contributes
    TRUE = "true"  # an atom of a condition is TRUE where it decides it
    FALSE = "false"  # ... is FALSE
    UNKNOWN = "unknown"  # ... is UNKNOWN; or a join atom on a pair
    UNMATCHED = "unmatched"  # a row of a join no row of the other side joins
    NULL = "null"  # an aggregate reads a NULL value
    DUPLICATE = "duplicate"  # a bag holds a row, or an aggregated value, twice
    NONEMPTY = "nonempty"  # the bag under `UNot` has a row
    GREATER = "greater"  # `B₁(t) > B₂(t)` under `∸` or `min`
    EQUAL = "equal"  # `B₁(t) = B₂(t) > 0`
    LESS = "less"  # `B₁(t) < B₂(t)`
    EMPTY = "empty"  # an aggregate's or a scalar subquery's bag has no row
    ONE = "one"  # ... exactly one row; a group of one row; one group
    TWO = "two"  # an aggregate's bag has two rows or more; two groups or more
    THRESHOLD = "threshold"  # a value equals a constant it is compared with, or a
    # neighbour of it
    ARM = "arm"  # a `CASE` takes one arm, or its default
    TIE = "tie"  # two rows of an ordered bag tie on every key
    BEYOND = "beyond"  # an ordered bag has more rows than its `LIMIT` shows
    PRODUCTIVE = "productive"  # the query returns a row and its uncorrelated
    # aggregates read rows


@dataclass(frozen=True, slots=True)
class Decision:
    """A term at which evaluation can go more than one way, and its kind (§3.1)."""

    kind: Kind
    site: Term


Part = tuple[Term | int, ...]  # which outcome of a decision, where it has several


@dataclass(frozen=True, slots=True)
class Branch:
    """One outcome of one decision term, wherever the query reads it (§3.2): `part`
    names the atom of a condition, a threshold's equality, an arm's position, a join
    atom and the side of the row it leaves unmatched, or a bag argument of an
    uninterpreted aggregate."""

    decision: Decision
    outcome: Outcome
    part: Part = ()


class Status(Enum):
    """What became of a branch, read from the final suite (§3.8)."""

    COVERED = "covered"  # a database of the suite covers it
    INFEASIBLE = "infeasible"  # no database covers it: the abstraction refutes it
    UNPRODUCTIVE = "unproductive"  # no productive database covers it
    UNDECIDED = "undecided"  # the solver could not tell
    MISSED = "missed"  # proposed, and no proposal covered it
    UNREACHED = "unreached"  # its path was never realized, so never proposed
