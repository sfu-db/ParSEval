"""Rules (design/normalize.md §2). With `pattern.py` and `rules/`, the trusted part
of the package: each rule is checked against the reference evaluator (§9)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property

from parseval.ir.facts import Condition, Facts, map_condition
from parseval.ir.terms import FVar, Term
from parseval.normalize.pattern import Match, build, match, under_binders


def holds(conditions: Iterable[Condition], facts: Facts) -> bool:
    """Whether `facts` establish every one of `conditions`."""
    return all(facts.establish(condition) for condition in conditions)


@dataclass(frozen=True)
class Rule:
    """An equation as data: an instance of `lhs` rewrites to the same instance of
    `rhs` where the instantiated `conditions` hold. `params` are its pattern
    variables; a `rest` parameter takes the arguments of a product, sum or
    connective that no other argument matched."""

    name: str
    params: tuple[FVar, ...]
    lhs: Term
    rhs: Term
    conditions: tuple[Condition, ...] = ()
    rest: tuple[FVar, ...] = ()

    def __post_init__(self) -> None:
        names = {p.name for p in (*self.params, *self.rest)}
        if any(v.name in names for v in under_binders(self.lhs)):
            raise ValueError(
                f"{self.name}: a parameter under a binder of lhs (design/normalize.md "
                "§2.1)"
            )

    @cached_property
    def _names(self) -> tuple[frozenset[str], frozenset[str]]:
        return frozenset(p.name for p in self.params), frozenset(
            p.name for p in self.rest
        )

    @property
    def heads(self) -> tuple[type[Term], ...]:
        """The classes of the terms the rule can match."""
        return (type(self.lhs),)

    def apply(self, term: Term, facts: Facts) -> Iterator[Term]:
        """The instances of `rhs` for the instances of `lhs` that `term` is, where
        the conditions hold."""
        names, rest = self._names
        seen: set[Term] = set()
        for found in match(self.lhs, term, names, rest):
            after = build(self.rhs, found)
            conditions = [_instance(c, found) for c in self.conditions]
            if after not in seen and holds(conditions, facts):
                seen.add(after)
                yield after


def _instance(condition: Condition, found: Match) -> Condition:
    return map_condition(condition, lambda t: build(t, found))


@dataclass(frozen=True)
class Procedure:
    """A rule computed by code, for what no pattern states (substitution, constant
    folding, the canonical order). It yields a result only where its conditions
    hold, as a `Rule` does."""

    name: str
    function: Callable[[Term, Facts], Iterator[Term]]
    # The classes of the terms it can apply to, so that the rewriter tries it on no
    # other; None for any.
    heads: tuple[type[Term], ...] | None

    def apply(self, term: Term, facts: Facts) -> Iterator[Term]:
        return self.function(term, facts)


AnyRule = Rule | Procedure
