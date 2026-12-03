"""The strategy `spnf` (design/normalize.md §3): a deterministic traversal that
applies the rules until none applies. A `Rewriter` keeps every subterm's normal
form across the terms it normalizes."""

from __future__ import annotations

from parseval.ir.facts import Facts
from parseval.ir.terms import Term
from parseval.normalize.rule import AnyRule
from parseval.normalize.rules import SPNF


def spnf(term: Term, facts: Facts) -> Term:
    """The sum-product normal form (design/normalize.md §3.3): the rules applied
    bottom-up until none applies."""
    return Rewriter(facts).run(term)


class Rewriter:
    """The normalization of terms by the rules of `SPNF`, each distinct subterm once,
    however many terms contain it (design/normalize.md §3)."""

    def __init__(self, facts: Facts) -> None:
        self.facts = facts
        self.by_class: dict[type[Term], list[AnyRule]] = {}
        # The normal form of each distinct subterm. Every step is context-free, so
        # it holds for every copy of a shared subterm, and a normal form is its own
        # (design/normalize.md §3).
        self.done: dict[Term, Term] = {}

    def run(self, term: Term) -> Term:
        """`term`'s normal form: its children's, then the rewrites at its root."""
        known = self.done.get(term)
        if known is not None:
            return known
        current = term
        while True:
            current = self._children(current)
            rewritten = self._at_root(current)
            if rewritten is None:
                break
            current = rewritten
        self.done[term] = current
        self.done[current] = current
        return current

    def _children(self, term: Term) -> Term:
        """`term` with each child in normal form, rebuilt once: a child's position
        does not depend on the others."""
        return term.rebuild([self.run(child) for child in term.children])

    def _at_root(self, term: Term) -> Term | None:
        """The first result of the first rule that has one."""
        for rule in self._rules_for(type(term)):
            after = next(rule.apply(term, self.facts), None)
            if after is None:
                continue
            assert after is not term, f"{rule.name} does not progress"
            return after
        return None

    def _rules_for(self, cls: type[Term]) -> list[AnyRule]:
        """The rules that can apply to a term of class `cls`, in order."""
        found = self.by_class.get(cls)
        if found is None:
            found = [
                r for r in SPNF if (heads := r.heads) is None or issubclass(cls, heads)
            ]
            self.by_class[cls] = found
        return found
