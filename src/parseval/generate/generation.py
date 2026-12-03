"""`generation`: one query's suite, a database at a time (design/generate.md §2, §5):
the decisions of its SPNF and the empty database, then each target in order, its
feasibility decided by the cardinality abstraction before its first proposal (§6.6),
proposed on the current database by one procedure (§6), and kept when one run shows
it covered and the suite losing nothing (§5.2); a new database only for the targets
that wait. The generation is taken a step at a time, its searches in turn (§5.4): each
step gives the database a kept proposal made, or None."""

from __future__ import annotations

from collections.abc import Generator, Iterator
from dataclasses import dataclass

from parseval.generate.coverage import Coverage, covered, statuses
from parseval.generate.decisions.context import Path, Target, joined, witness
from parseval.generate.decisions.outcomes import Branch, Status
from parseval.generate.decisions.walk import Decisions, prioritized
from parseval.generate.feasibility import Feasibility
from parseval.generate.instance.instance import Instance
from parseval.generate.parameters import GIVEN, Given, Point, parameters
from parseval.generate.propose.concolic import Answers, concolic_search
from parseval.generate.propose.rows import core_rows
from parseval.ir.eval import FAILING, Database, Env, evaluate, evaluate_value
from parseval.ir.facts import Facts
from parseval.ir.specs import Schema
from parseval.ir.terms import Term
from parseval.normalize.strategy import spnf
from parseval.solver import Solvers


@dataclass(frozen=True, slots=True)
class Suite:
    """The empty database and the databases kept proposals built, what became of each
    branch (§3.8), and the decisions those branches are of (§2)."""

    databases: tuple[Database, ...]
    coverage: Coverage
    decisions: Decisions


class _NotKept:
    """A proposal whose rows were made and not kept (§5.2): its target waits."""


_NOT_KEPT = _NotKept()

# What a proposal not kept answers: a search's status, or rows not kept.
_Refused = Status | _NotKept

# A step of a generation (§5.4): the database a kept proposal made, or None.
Step = Database | None


def generation(
    q: Term, schema: Schema, solvers: Solvers, given: Given = GIVEN
) -> Generation:
    """The generation of `q`'s suite: an iterator of its steps, each the database a
    kept proposal made or None, evaluated under what the caller `given` (§1, §2,
    §5.4)."""
    return Generation(q, schema, solvers, given)


def generate(q: Term, schema: Schema, solvers: Solvers, given: Given = GIVEN) -> Suite:
    """`q`'s suite: its generation to its end (§2)."""
    found = generation(q, schema, solvers, given)
    for _ in found:
        pass
    return found.suite()


@dataclass(frozen=True, slots=True)
class _Search:
    """A target's concolic search, live on the current database (§5.4): its branch,
    whether the database had no rows when it began, and its steps, which return why
    no rows were kept, or None."""

    branch: Branch
    opens: bool
    steps: Generator[Step, None, _Refused | None]


@dataclass
class _Current:
    """A database of the suite: its rows, and what one run on it covers."""

    instance: Instance
    coverage: frozenset[Branch]

    def empty(self) -> bool:
        return not any(self.instance.database.values())


class Generation:
    """One query's generation (§5): its decisions, the empty database's coverage,
    the databases so far, the last the current one, the status of each target
    settled, and what the abstraction refuted. An iterator of its steps (§5.4). One
    generation's state."""

    def __init__(self, q: Term, schema: Schema, solvers: Solvers, given: Given) -> None:
        self.facts = Facts(schema)
        self.decisions = Decisions(spnf(q, self.facts), self.facts)
        self.schema = schema
        self.given = given
        self.params = parameters(schema, given=given)
        self.solvers = solvers
        self._feasibility = Feasibility(self.facts, solvers)
        self.empty: Database = {t.name: {} for t in schema.tables}
        self._on_empty = covered(self.decisions, self.empty, self.params)
        self._databases: list[_Current] = []
        self._failed: dict[Branch, Status] = {}
        # The status of the targets on a path no proposal realized (§5.3).
        self._unreached: dict[Path, Status] = {}
        # Whether the abstraction refutes a branch's context, decided once (§6.6).
        self._refuted: dict[Branch, bool] = {}
        self._witnessed: tuple[Database, dict[Path, Env | None]] = (self.empty, {})
        self._answers = Answers()
        self._steps = self._run()

    def __iter__(self) -> Iterator[Step]:
        return self

    def __next__(self) -> Step:
        return next(self._steps)

    def suite(self) -> Suite:
        """The suite so far: the empty database and the databases that hold rows, and
        the status of every branch settled (§3.8)."""
        first = self.decisions.productive
        every = [*([first] if first is not None else []), *self.decisions.branches]
        coverages = (self._on_empty, *(d.coverage for d in self._databases))
        databases = tuple(d.instance.database for d in self._databases if not d.empty())
        return Suite(
            (self.empty, *databases),
            statuses(every, coverages, self._failed),
            self.decisions,
        )

    # ---- databases ----

    def _run(self) -> Iterator[Step]:
        """The databases (§5.1): the first opened for the productive branch alone,
        every target proposed on it in order; then, while targets wait, a new one
        opened for the first waiting, the others proposed on it."""
        productive = self.decisions.productive
        start = productive if productive not in self._on_empty else None
        waiting = [b for b in prioritized(self.decisions) if b not in self._on_empty]
        self._open()
        if start is not None and (yield from self._infeasible(start)):
            # Never productive: every database is opened for one target alone.
            start = None
        if start is not None:
            refused = yield from self._propose(self.decisions.target(start), (start,))
            if refused is not None:
                self._failed[start] = self._settled(refused)
                start = None
        waiting = yield from self._round(waiting)
        while waiting:
            head, rest = waiting[0], waiting[1:]
            self._open()
            yield from self._opened_for(head, start)
            waiting = yield from self._round(rest)

    def _opened_for(
        self, head: Branch, start: Branch | None
    ) -> Generator[Step, None, None]:
        """Start the current database from the productive branch joined with `head`,
        which settles `head`: covered; where the abstraction refutes the joined
        context, `head` proposed alone, covered or else unproductive; else missed,
        and the productive rows proposed alone (§5.1). It runs to its end before
        any other target is proposed on the database (§5.4)."""
        target = self.decisions.target(head)
        if start is None:
            refused = yield from self._propose(target, (head,))
            if refused is not None:
                self._failed[head] = self._settled(refused)
            return
        both = joined(self.decisions.target(start), target)
        if (yield from self._refutes(both.condition)):
            # No productive database covers `head`: a database of its own.
            alone = yield from self._propose(target, (head,))
            if alone is not None:
                self._failed[head] = Status.UNPRODUCTIVE
            return
        refused = yield from self._propose(both, (start, head))
        if refused is None:
            return
        self._failed[head] = self._settled(refused)
        yield from self._propose(self.decisions.target(start), (start,))

    def _round(self, targets: list[Branch]) -> Generator[Step, None, list[Branch]]:
        """Propose each of `targets` the suite does not cover yet on the current
        database, in order, cheapest first: each by its rows, then the searches of
        those whose rows were not kept, in turn; a commit sends the others back to
        their rows on the new database (§5.1, §5.4, §6). The targets that wait."""
        waiting: list[Branch] = []
        pending = targets
        while pending:
            searching = yield from self._by_their_rows(pending, waiting)
            pending = yield from self._in_turn(searching, waiting)
        return waiting

    def _by_their_rows(
        self, targets: list[Branch], waiting: list[Branch]
    ) -> Generator[Step, None, list[tuple[Branch, Target]]]:
        """Each of `targets` not covered and not refuted proposed by its rows, one
        step each: a target on a path bound at its witness on the current database,
        the path's reach proposed first where the database does not reach it, once a
        database (§5.3). Those whose rows were not kept, with the target their search
        starts from; a target whose path the database does not reach waits."""
        tried: set[Path] = set()
        refused: list[tuple[Branch, Target]] = []
        for branch in targets:
            if self._covers(branch) or (yield from self._infeasible(branch)):
                continue
            path = self.decisions.path(branch)
            target = self.decisions.target(branch)
            if path is not None:
                if path in self._unreached:
                    self._failed[branch] = self._unreached[path]
                    continue
                at = self._witness(path)
                if at is None and path not in tried:
                    tried.add(path)
                    yield from self._reach(path)
                    at = self._witness(path)
                if at is None:
                    if path in self._unreached:
                        self._failed[branch] = self._unreached[path]
                    else:
                        waiting.append(branch)
                    continue
                found = self.decisions.bound(branch, at)
                if found is not None:
                    target = found
            kept = yield from self._by_rows(target, (branch,))
            if not kept:
                refused.append((branch, target))
        return refused

    def _in_turn(
        self, searching: list[tuple[Branch, Target]], waiting: list[Branch]
    ) -> Generator[Step, None, list[Branch]]:
        """The concolic searches of `searching`, one step each in turn, in order,
        until each ends: its status settled, or its target waiting (§5.4). A search
        whose step keeps rows commits them, and every other live search, read on the
        database before, is dropped: the targets returned start again from their rows
        on the new database. None returned when every search has ended."""
        live = [
            _Search(branch, self._current.empty(), self._by_concolic(target, (branch,)))
            for branch, target in searching
            if not self._covers(branch)
        ]
        while live:
            for search in list(live):
                try:
                    step = next(search.steps)
                except StopIteration as ended:
                    live.remove(search)
                    if ended.value is not None:
                        final = self._final(ended.value, search.opens)
                        if final is None:
                            waiting.append(search.branch)
                        else:
                            self._failed[search.branch] = final
                    continue
                yield step
                if step is not None:
                    live.remove(search)
                    for _ in search.steps:
                        pass
                    return [s.branch for s in live if not self._covers(s.branch)]
        return []

    def _reach(self, path: Path) -> Generator[Step, None, None]:
        """Propose `path`'s reach (§5.3): one the abstraction refutes makes every
        target on the path infeasible, none proposed; on a database with no rows, a
        reach not kept makes them unreached."""
        reach = self.decisions.reach(path)
        if (yield from self._refutes(reach.condition)):
            self._unreached[path] = Status.INFEASIBLE
            return
        opens = self._current.empty()
        refused = yield from self._propose(reach, ())
        if refused is not None and opens:
            self._unreached[path] = Status.UNREACHED

    # ---- a proposal ----

    def _propose(
        self, target: Target, wanted: tuple[Branch, ...]
    ) -> Generator[Step, None, _Refused | None]:
        """Propose `target` on the current database by one procedure (§6): the core of
        its context's rows, else the concolic run of its context over the database's
        rows and its own; None when one is kept, and the database given, else why
        not."""
        kept = yield from self._by_rows(target, wanted)
        if kept:
            return None
        return (yield from self._by_concolic(target, wanted))

    def _by_rows(
        self, target: Target, wanted: tuple[Branch, ...]
    ) -> Generator[Step, None, bool]:
        """Whether the core of `target`'s context's rows is kept on the current
        database, one step: the database given if so, else None (§5.4, §6.3)."""
        current = self._current
        rows = core_rows(
            target, current.instance.database, self.schema, self.params, self.solvers
        )
        kept = self._kept(rows, target, wanted)
        yield rows if kept else None
        return kept

    def _by_concolic(
        self, target: Target, wanted: tuple[Branch, ...]
    ) -> Generator[Step, None, _Refused | None]:
        """The rows the concolic search of `target`'s context over the current database
        asks for (§6.5), a step each round (§5.4): None when they are kept, and the
        database given, else why not."""
        current = self._current
        found = yield from concolic_search(
            target, current.instance, self.params, self.solvers, self._answers
        )
        if isinstance(found, Status):
            return found
        if not self._kept(found, target, wanted):
            return _NOT_KEPT
        yield found
        return None

    def _kept(
        self, database: Database, target: Target, wanted: tuple[Branch, ...]
    ) -> bool:
        """Whether `database`, the current one with a proposal's rows, is kept, and if
        so made the current one (§5.2): it adds rows, the query does not fail on it,
        the rows meet the target's context, and one run covers every branch of
        `wanted` and loses nothing the suite's other databases do not hold."""
        current = self._current
        if database == current.instance.database or self._fails(database):
            return False
        if evaluate_value(target.condition, database, self.params) != 1:
            return False
        found = covered(self.decisions, database, self.params)
        if not set(wanted) <= found:
            return False
        others = frozenset(self._on_empty).union(
            *(d.coverage for d in self._databases if d is not current)
        )
        if not current.coverage <= others | found:
            return False
        current.instance.commit(database)
        current.coverage = found
        return True

    def _fails(self, database: Database) -> bool:
        """Whether the query reads a failing partial operation on `database` (§1)."""
        points: list[Point] = []
        found = parameters(self.schema, points, self.given)
        evaluate(self.decisions.query, database, found)
        return any(name.startswith(FAILING) for name, _ in points)

    # ---- statuses ----

    def _final(self, refused: _Refused, opens: bool) -> Status | None:
        """What a proposal not kept settles: on the database's first proposal, its
        status (`_settled`); later, undecided alone, any other target waiting for a
        database of its own (None): missed or not kept beside rows, it may be kept
        beside none (§5.1)."""
        if opens:
            return self._settled(refused)
        return refused if refused is Status.UNDECIDED else None

    def _settled(self, refused: _Refused) -> Status:
        """The status a proposal not kept settles: a search's own, missed or
        undecided, which proves nothing; rows not kept, missed (§3.8)."""
        match refused:
            case Status() as status:
                return status
            case _NotKept():
                return Status.MISSED
        raise TypeError(f"not a refusal: {refused}")

    def _infeasible(self, branch: Branch) -> Generator[Step, None, bool]:
        """Whether the abstraction refutes `branch`'s context, decided once, before
        its first proposal, a step; refuted, the branch is infeasible and never
        proposed (§5.1, §5.4, §6.6)."""
        found = self._refuted.get(branch)
        if found is None:
            target = self.decisions.target(branch)
            found = yield from self._refutes(target.condition)
            self._refuted[branch] = found
            if found:
                self._failed[branch] = Status.INFEASIBLE
        return found

    def _refutes(self, condition: Term) -> Generator[Step, None, bool]:
        """Whether the abstraction refutes the context `condition`, one step (§5.4,
        §6.6)."""
        found = self._feasibility.infeasible(condition)
        yield None
        return found

    # ---- the current database ----

    @property
    def _current(self) -> _Current:
        return self._databases[-1]

    def _open(self) -> None:
        """Open a database with no rows: the current one."""
        instance = Instance(self.schema)
        self._databases.append(_Current(instance, frozenset()))

    def _covers(self, branch: Branch) -> bool:
        """Whether the empty database or a database of the suite covers `branch`."""
        return branch in self._on_empty or any(
            branch in d.coverage for d in self._databases
        )

    def _witness(self, path: Path) -> Env | None:
        """The witness of `path` on the current database, found once for each state of
        it (§5.3)."""
        database = self._current.instance.database
        if self._witnessed[0] is not database:
            self._witnessed = (database, {})
        found = self._witnessed[1]
        if path not in found:
            found[path] = witness(path, database, self.params)
        return found[path]
