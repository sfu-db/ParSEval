"""`refutation`: what `refute` answers (design/refute.md §2): a counterexample,
confirmed when it reads no uninterpreted function, with a system's judgment of it
where a system is given, or the coverage of the suites on which the queries do not
differ; and the system a caller gives."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from parseval.generate.coverage import Coverage
from parseval.ir.eval import Database
from parseval.refute.outcomes import Outcomes

Rows = Sequence[tuple[object, ...]]  # the rows a query gives in a system


@dataclass(frozen=True, slots=True)
class Separates:
    """The system gives the queries different rows on the database: the rows."""

    rows: tuple[Rows, Rows]


@dataclass(frozen=True, slots=True)
class Agrees:
    """The system gives the queries the same rows on the database: the rows."""

    rows: tuple[Rows, Rows]


@dataclass(frozen=True, slots=True)
class Fails:
    """The system rejects a query on the database, with its error."""

    error: str


Judgment = Separates | Agrees | Fails

# Both queries' rows on a database in a system, or `Fails` where it rejects one (§2).
System = Callable[[Database], tuple[Rows, Rows] | Fails]


@dataclass(frozen=True, slots=True)
class Counterexample:
    """A database meeting the schema on which the queries differ (§1). Where they
    read uninterpreted functions, under their defaults, at the points the outcomes
    record: a difference only if the real functions give those values. Where a
    system is given, its `judgment` of the database (§3)."""

    database: Database
    outcomes: Outcomes
    judgment: Judgment | None = None

    @property
    def confirmed(self) -> bool:
        """Whether the difference reads no uninterpreted function, so holds as is."""
        return not self.outcomes.points


@dataclass(frozen=True, slots=True)
class Unrefuted:
    """No database of the suite makes the queries differ; what became of each branch
    (`generate.md` §3.8). Not a claim of equivalence."""

    coverage: Coverage


Refutation = Counterexample | Unrefuted
