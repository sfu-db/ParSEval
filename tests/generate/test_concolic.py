"""The concolic domain against the concrete one (design/generate.md §4.1, §6.5, §11): on
fixed rows and random values for every input of a target's input rows, the context's
term and each atom evaluate to their values; where the context is positive, the
evaluator finds the target's context positive on the database those values make; and
an operator `generate`'s encoding does not state is concretized, its inputs
pinned."""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Iterator

import pytest
from rst import FACTS, SCHEMA, R, S, query
from seeded import random_database, seeded_params

from parseval.generate.decisions.context import Target, read_context
from parseval.generate.decisions.outcomes import Kind, Outcome
from parseval.generate.decisions.walk import Decisions
from parseval.generate.instance.instance import Instance, extended
from parseval.generate.propose.concolic import Concolic
from parseval.generate.propose.rows import core_inputs
from parseval.generate.propose.symbols import (
    Count,
    Symbol,
    at_least,
    conjunction,
    current,
    is_null,
    plus,
    positive,
    times,
)
from parseval.generate.solving.encode import states
from parseval.generate.solving.rows import OpenRows
from parseval.generate.solving.solution import Current
from parseval.ir.eval import Database, Evaluator, Params, Value, evaluate_value
from parseval.ir.sorts import INT, ScalarSort
from parseval.ir.terms import (
    EQ3,
    GTE3,
    LT3,
    Add,
    And3,
    At,
    Attr,
    BVar,
    Case,
    Const,
    Indicator,
    Lam,
    Mul,
    Nat,
    NullSafeEQ,
    Rel,
    Sigma,
    Squash,
    Sum,
    Term,
    UMonus,
    UMul,
    UninterpretedFunc,
    UNot,
)
from parseval.normalize.strategy import spnf
from parseval.solver import Z3Adapter
from parseval.solver.encode import variables

PARAMS = seeded_params(0)
VALUES: dict[str, tuple[Value, ...]] = {
    "Int": (0, 1, 2),
    "String": ("a", "b"),
    "Bool": (True, False),
}

QUERIES = [
    "SELECT a FROM r WHERE b > 1",
    "SELECT c FROM r WHERE b = 1 OR c = 2",
    "SELECT a FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    "SELECT a FROM r WHERE b IN (SELECT b FROM s WHERE s.c > 0)",
    "SELECT a FROM r WHERE (SELECT COUNT(*) FROM s WHERE s.b = r.b) > 1",
    "SELECT a, (SELECT SUM(c) FROM s WHERE s.b = r.b) FROM r",
    "SELECT a, (SELECT MIN(c) FROM s WHERE s.b = r.b) FROM r",
    "SELECT a, (SELECT MAX(c) FROM s WHERE s.b = r.b) FROM r",
    "SELECT a, (SELECT c FROM s WHERE s.b = r.b) FROM r",
    "SELECT b, COUNT(*) FROM s GROUP BY b HAVING COUNT(*) > 1",
    "SELECT DISTINCT b FROM s",
    "SELECT a FROM r EXCEPT ALL SELECT b FROM s",
    "SELECT COUNT(DISTINCT c) FROM s",
    "SELECT b, SUM(DISTINCT c) FROM s GROUP BY b",
    "SELECT r.a FROM r JOIN s ON r.b = s.b",
    "SELECT b FROM s ORDER BY b LIMIT 1",
    # A variable bound only by a bag under a LIMIT, and only by a sum of Σs whose
    # summands define it: the padded side of an outer join.
    "SELECT COUNT(t.b) FROM (SELECT b FROM s ORDER BY c LIMIT 2) t",
    "SELECT COUNT(*) FROM r LEFT JOIN s ON r.b = s.b WHERE s.c = 1",
]


def _recording(failing: list[str]) -> Params:
    """`PARAMS`, recording each failing operation the evaluator reads."""

    def functions(f: UninterpretedFunc, args: tuple[Value, ...]) -> Value:
        if f.name.startswith("undefined:"):
            failing.append(f.name)
        return PARAMS.functions(f, args)

    return Params(PARAMS.tiebreak, PARAMS.now, PARAMS.zone, functions)


def _value(sort: ScalarSort, rng: random.Random) -> Value:
    if rng.random() < 0.2:
        return None
    return rng.choice(VALUES[repr(sort).split("(")[0]])


def _assign(problem: OpenRows, condition: Term, rng: random.Random) -> None:
    """Random values for every input of the input rows; a varying class holds its
    value, no input (design/generate.md §6.5). A group's copies agree in what the
    query reads, so the domain's one tuple of multiplicity `m` is the `m` rows `made`
    writes, where one table atom reads them (§6.5); a table two atoms read gets
    presences alone."""
    for index, table in problem.rows.items():
        x = BVar(index, table.row_sort)
        held = problem.varying.get(index, {})
        for j, column in enumerate(table.columns):
            if j not in held:
                problem.current[Attr(x, j)] = _value(column.sort, rng)
    shared = Counter(atom.table for atom in _atoms(condition))
    for index, table in problem.rows.items():
        most = problem.most[index] if shared[table.name] == 1 else 1
        problem.current[problem.multiplicity(index)] = rng.randint(0, most)


def _atoms(term: Term) -> Iterator[Rel]:
    if isinstance(term, Rel):
        yield term
    for child in term.children:
        yield from _atoms(child)


def _made(problem: OpenRows, fixed: Database) -> tuple[Database, tuple[Value, ...]]:
    """The database the inputs make, and the environment that reads each input:
    `BVar(i)` the row of input row `i`, `BVar(p)` a multiplicity."""
    database = extended(fixed, problem.made())
    env: list[Value] = [None] * problem.next
    for index, table in problem.rows.items():
        x = BVar(index, table.row_sort)
        env[index] = tuple(
            problem.current[Attr(x, j)] for j in range(len(table.columns))
        )
    for index, p in problem.multiplicities.items():
        env[p] = problem.current[problem.multiplicity(index)]
    return database, tuple(reversed(env))


def _inputs(target: Target, instance: Instance) -> OpenRows:
    return core_inputs(target, instance, PARAMS, Z3Adapter)


def _targets(sql: str) -> list[Target]:
    """Each branch of `sql` with its context."""
    decisions = Decisions(spnf(query(sql), FACTS), FACTS)
    return [decisions.target(b) for b in decisions.branches]


@pytest.mark.parametrize("sql", QUERIES)
@pytest.mark.parametrize("seed", range(6))
def test_the_run_agrees_with_the_reference(sql: str, seed: int) -> None:
    rng = random.Random(seed)
    instance = Instance(SCHEMA)
    instance.commit(random_database(SCHEMA, seed, 2))
    for branch in _targets(sql):
        problem = _inputs(branch, instance)
        condition = read_context(branch.condition)
        _assign(problem, condition, rng)
        domain = Concolic(problem, PARAMS, problem.instance.database)
        asked = domain.asked(condition)
        database, env = _made(problem, instance.database)
        failing: list[str] = []
        holds = evaluate_value(branch.condition, database, _recording(failing)) == 1
        if failing:
            continue  # a database on which the query fails (design/generate.md §1)
        now = Current(PARAMS, env)
        for c in [*asked, *domain.atoms.values()]:
            if isinstance(c, Symbol):
                assert now.value(c.term, env) == c.value, branch
        # Every atom of the path holds at the inputs: it records a decision taken
        # at their values.
        assert all(a.value is True for a in domain.atoms.values()), branch
        if all(current(c) is True for c in asked):
            assert holds, branch


def test_a_varying_class_reaches_no_requirement() -> None:
    """`t.r_a = r.a` joins a group's rows through a varying class (design/generate.md
    §6.5): its cells hold one value, so its equality holds inside the group, fails
    across groups, and no requirement reads a cell of it."""
    sql = "SELECT t.v, COUNT(*) FROM t JOIN r ON t.r_a = r.a GROUP BY t.v"
    instance = Instance(SCHEMA)
    instance.commit(random_database(SCHEMA, 0, 2))
    grouped = 0
    for branch in _targets(sql):
        problem = _inputs(branch, instance)
        held = {
            Attr(BVar(i, problem.rows[i].row_sort), j)
            for i, columns in problem.varying.items()
            for j in columns
        }
        grouped += len(problem.members) > 1 and bool(held)
        domain = Concolic(problem, PARAMS, problem.instance.database)
        for c in domain.asked(read_context(branch.condition)):
            if isinstance(c, Symbol):
                assert not variables(c.term) & held, (branch.branch.outcome, c.term)
    assert grouped


def _with_s(rows: dict[tuple[int, int], int]) -> Instance:
    """An instance whose `s` holds `rows`, every other table empty."""
    database: Database = {table.name: {} for table in SCHEMA.tables}
    database[S] = rows
    instance = Instance(SCHEMA)
    instance.commit(database)
    return instance


def _asked_of_s(cond: Term) -> tuple[Value, Concolic]:
    """What `‖Σ_z s(z)·[cond]‖` asks at an input row `y` of `r`, the term's one free
    variable, over `s`'s rows `(1, 0)`, `(1, 5)` and `(2, 0)`, and the run."""
    instance = _with_s({(1, 0): 1, (1, 5): 1, (2, 0): 1})
    problem = OpenRows(instance, 0)
    (y,) = problem.group([SCHEMA.table(R)], 1, [{}])
    row = tuple(Symbol(Attr(y, j), problem.current[Attr(y, j)]) for j in range(3))
    z = BVar(0, SCHEMA.table(S).row_sort)
    bag = Lam(z.sort, UMul((Rel(S, z), Indicator(cond))))
    domain = Concolic(problem, PARAMS, instance.database)
    asked = positive(domain.u(Squash(Sigma(bag)), (row,)))
    return asked, domain


Z = BVar(0, SCHEMA.table(S).row_sort)
Y = BVar(1, SCHEMA.table(R).row_sort)


def test_a_product_read_through_an_equality_is_a_map_of_its_keys() -> None:
    """`‖Σ_z s(z)·[z.b ≡ y.b]‖` at an open row `y` of `r` reads the input `y.b` only
    through the equality: the product's rows are read once and counted at each key,
    so the three rows of `s`, holding two keys, ask conditions on one map, their
    counts, read at `y.b`, and no case is recorded (design/generate.md §6.5)."""
    asked, domain = _asked_of_s(NullSafeEQ(Attr(Z, 0), Attr(Y, 1)))
    assert isinstance(asked, Symbol)
    (held,) = set(_maps(asked.term))
    assert held.map.entries == {1: 2, 2: 1}
    assert held.key is Attr(BVar(0, SCHEMA.table(R).row_sort), 1)
    assert not domain.atoms


def _maps(term: Term) -> Iterator[At]:
    """The maps `term` reads."""
    if isinstance(term, At):
        yield term
    for child in term.children:
        yield from _maps(child)


def test_a_probe_at_an_input_takes_the_case_its_value_selects() -> None:
    """`‖Σ_z s(z)·[z.b = y.b]·[z.c < y.c]‖` reads the input `y.c` through `<`, so the
    product is joined at the current values: `s`, which has no key, probed at `y.b`,
    a fresh value, finds no row, and the run records that `s` holds no row at `y.b`,
    one atom over the map of its rows' keys, never a condition for each of its rows
    (design/generate.md §6.5)."""
    cond = And3((EQ3(Attr(Z, 0), Attr(Y, 1)), LT3(Attr(Z, 1), Attr(Y, 2))))
    asked, domain = _asked_of_s(cond)
    assert asked is False
    (fresh,) = domain.atoms.values()
    assert fresh.value is True
    assert variables(fresh.term) == {Attr(BVar(0, SCHEMA.table(R).row_sort), 1)}
    (held,) = set(_maps(fresh.term))
    assert held.map.entries == {1: 2, 2: 1}


def test_a_lookup_on_other_columns_takes_the_class_at_its_value() -> None:
    """The same lookup at a `y.b` that `s` holds takes the class of rows there, atom
    `y.b = 1` (design/generate.md §6.5)."""
    instance = _with_s({(1, 0): 1, (1, 5): 1, (2, 0): 1})
    problem = OpenRows(instance, 0)
    (y,) = problem.group([SCHEMA.table(R)], 1, [{}])
    problem.current[Attr(y, 1)] = 1
    problem.current[Attr(y, 2)] = 3
    row = tuple(Symbol(Attr(y, j), problem.current[Attr(y, j)]) for j in range(3))
    cond = And3((EQ3(Attr(Z, 0), Attr(Y, 1)), LT3(Attr(Z, 1), Attr(Y, 2))))
    bag = Lam(Z.sort, UMul((Rel(S, Z), Indicator(cond))))
    domain = Concolic(problem, PARAMS, instance.database)
    asked = positive(domain.u(Squash(Sigma(bag)), (row,)))
    assert current(asked) is True
    (fixed,) = domain.atoms.values()
    assert fixed.term is EQ3(Attr(y, 1), Const(1, INT))


def _instance(tables: dict[tuple[str, ...], dict[tuple[Value, ...], int]]) -> Instance:
    """An instance whose tables hold `tables`, every other table empty."""
    database: Database = {table.name: {} for table in SCHEMA.tables}
    database.update(tables)
    instance = Instance(SCHEMA)
    instance.commit(database)
    return instance


def test_a_lookup_on_a_key_is_one_binding_the_solver_moves_to_any_row() -> None:
    """`‖Σ_x r(x)·[x.a = y.b]·[x.c < y.c]‖` at an input row `y` of `s` looks `r` up
    on its key `a`: one binding, present where `r` holds a row at `y.b`, its cells
    the maps' there, with no decision; at each key `r` holds, and at one it does not,
    its condition is the evaluator's on the database the inputs make
    (design/generate.md §6.5)."""
    instance = _instance({R: {(1, 10, 100): 1, (2, 20, 200): 1}})
    problem = OpenRows(instance, 0)
    (y,) = problem.group([SCHEMA.table(S)], 1, [{}])
    x = BVar(0, SCHEMA.table(R).row_sort)
    outer = BVar(1, SCHEMA.table(S).row_sort)
    cond = And3((EQ3(Attr(x, 0), Attr(outer, 0)), LT3(Attr(x, 2), Attr(outer, 1))))
    term = Squash(Sigma(Lam(x.sort, UMul((Rel(R, x), Indicator(cond))))))
    row = tuple(Symbol(Attr(y, j), problem.current[Attr(y, j)]) for j in range(2))
    domain = Concolic(problem, PARAMS, instance.database)
    asked = positive(domain.u(term, (row,)))
    assert isinstance(asked, Symbol) and not domain.atoms
    for b, c in [(1, 150), (2, 150), (2, 250), (3, 150)]:
        problem.current[Attr(y, 0)], problem.current[Attr(y, 1)] = b, c
        database, env = _made(problem, instance.database)
        expected = Evaluator(database, PARAMS).u(term, ((b, c),)) > 0
        assert Current(PARAMS, env).value(asked.term, env) is expected, (b, c)


def test_a_join_no_probe_looks_up_decides_its_input_rows_as_a_probe_does() -> None:
    """`‖Σ_x Σ_w r(x)·s(w)·[w.b·2 = x.a·2]‖` joins on computed values, which no probe
    looks up: its equality is still the lookup. Over the input row `y` of `r` at
    `a = 1`, the input row `z` of `s` at `b = 5` and the fixed row `(7, 70)` of `s`,
    nothing meets now: each row is left out with an atom, never kept as a candidate
    the requirement reads (design/generate.md §6.5)."""
    instance = _instance({S: {(7, 70): 1}})
    problem = OpenRows(instance, 0)
    (y,) = problem.group([SCHEMA.table(R)], 1, [{}])
    (z,) = problem.group([SCHEMA.table(S)], 1, [{}])
    problem.current[Attr(y, 0)] = 1
    problem.current[Attr(z, 0)] = 5
    x = BVar(1, SCHEMA.table(R).row_sort)
    w = BVar(0, SCHEMA.table(S).row_sort)
    two = Const(2, INT)
    cond = EQ3(Mul(Attr(w, 0), two), Mul(Attr(x, 0), two))
    body = UMul((Rel(R, x), Rel(S, w), Indicator(cond)))
    term = Squash(Sigma(Lam(x.sort, Sigma(Lam(w.sort, body)))))
    domain = Concolic(problem, PARAMS, instance.database)
    assert positive(domain.u(term, ())) is False
    read = {c for a in domain.atoms for c in variables(a)}
    assert {Attr(y, 0), Attr(z, 0)} <= read


def test_an_element_that_reads_an_input_groups_with_the_plain_element_it_equals() -> (
    None
):
    """`Σ_t ‖(Σ_z s(z)·[t ≡ z.b]) ∸ 1‖`, `DISTINCT b`'s duplicate, over the fixed row
    `(-1, 5)` and an input row whose `b` is `-1` now: the input's element joins the
    plain group of `-1`, atom `x.b ≡ -1`, and the two rows are one group of two, as
    the concrete domain counts them (design/generate.md §6.5)."""
    count, domain, problem, instance = _duplicate(-1)
    (x,) = problem.rows
    assert current(count) == 1
    database, _ = _made(problem, instance.database)
    assert evaluate_value(DUPLICATE, database, PARAMS) == 1
    (joined,) = domain.atoms.values()
    assert joined.term is NullSafeEQ(
        Attr(BVar(x, SCHEMA.table(S).row_sort), 0), Const(-1, INT)
    )


def test_an_element_no_plain_group_holds_is_new_by_one_atom() -> None:
    """At `b = 3`, which no fixed row holds, the input's element is new: atom `G(x.b)
    = 0` over the map of the plain groups, and its group counts it alone
    (design/generate.md §6.5)."""
    count, domain, _, _ = _duplicate(3)
    assert current(count) == 0
    (new,) = domain.atoms.values()
    (held,) = set(_maps(new.term))
    assert held.map.entries == {-1: 1, 4: 1}


S_ROW = SCHEMA.table(S).row_sort
DUPLICATE = Sigma(
    Lam(
        INT,
        Squash(
            UMonus(
                Sigma(
                    Lam(
                        S_ROW,
                        UMul(
                            (
                                Rel(S, BVar(0, S_ROW)),
                                Indicator(
                                    NullSafeEQ(BVar(1, INT), Attr(BVar(0, S_ROW), 0))
                                ),
                            )
                        ),
                    )
                ),
                Nat(1),
            )
        ),
    )
)


def _duplicate(b: int) -> tuple[Count | int, Concolic, OpenRows, Instance]:
    """`DUPLICATE` over the fixed rows `(-1, 5)` and `(4, 0)` and an input row of `s`
    whose `b` is `b` now."""
    instance = _with_s({(-1, 5): 1, (4, 0): 1})
    problem = OpenRows(instance, 0)
    (x,) = problem.group([SCHEMA.table(S)], 1, [{}])
    problem.current[Attr(x, 0)] = b
    domain = Concolic(problem, PARAMS, instance.database)
    return domain.u(DUPLICATE, ()), domain, problem, instance


def _nodes(value: Value) -> int:
    """The number of distinct terms a symbol or a count holds."""
    found: set[Term] = set()
    stack: list[Term] = []
    match value:
        case Symbol(term=term):
            stack.append(term)
        case Count(parts=parts, terms=terms):
            stack.extend(c.term for _, c in parts)
            for _, t, g in terms:
                stack.append(t.term)
                if isinstance(g, Symbol):
                    stack.append(g.term)
    while stack:
        t = stack.pop()
        if t not in found:
            found.add(t)
            stack.extend(t.children)
    return len(found)


T = BVar(1, INT)
OUTER = BVar(2, SCHEMA.table(R).row_sort)
READS = {
    "correlated": Squash(
        Sigma(
            Lam(S_ROW, UMul((Rel(S, Z), Indicator(NullSafeEQ(Attr(Z, 0), Attr(Y, 1))))))
        )
    ),
    "lookup": Squash(
        Sigma(
            Lam(
                S_ROW,
                UMul(
                    (
                        Rel(S, Z),
                        Indicator(EQ3(Attr(Z, 0), Attr(Y, 1))),
                        Indicator(LT3(Attr(Z, 1), Attr(Y, 2))),
                    )
                ),
            )
        )
    ),
    "aggregate": Sum(
        Lam(
            INT,
            Sigma(
                Lam(
                    S_ROW,
                    UMul(
                        (
                            Rel(S, Z),
                            Indicator(NullSafeEQ(Attr(Z, 0), Attr(OUTER, 1))),
                            Indicator(NullSafeEQ(T, Attr(Z, 1))),
                        )
                    ),
                )
            ),
        )
    ),
}


def _read(name: str, rows: int) -> Value:
    """`READS[name]` at an input row of `r` whose `b` is `1`, over `rows` fixed rows of
    `s`, `(i, i)`: one at each key."""
    instance = _with_s({(i, i): 1 for i in range(rows)})
    problem = OpenRows(instance, 0)
    (y,) = problem.group([SCHEMA.table(R)], 1, [{}])
    problem.current[Attr(y, 1)] = 1
    row = tuple(Symbol(Attr(y, j), problem.current[Attr(y, j)]) for j in range(3))
    domain = Concolic(problem, PARAMS, instance.database)
    term = READS[name]
    if isinstance(term, Sum):
        return domain.value(term, (row,))
    return positive(domain.u(term, (row,)))


@pytest.mark.parametrize("name", READS)
def test_a_requirement_grows_with_the_inputs_not_the_rows(name: str) -> None:
    """A lookup, a correlated read and an aggregate ask a term as large over a
    thousand fixed rows as over ten: the rows are read as maps, never one condition
    for each; a lookup's class, the rows at one key, is read row by row
    (design/generate.md §6.5, §11)."""
    assert _nodes(_read(name, 10)) == _nodes(_read(name, 1000))


def test_a_grouping_grows_with_the_inputs_not_the_rows() -> None:
    """An input's element grouped among ten plain groups or a thousand asks one atom
    of one size (design/generate.md §6.5, §11)."""
    sizes = []
    for rows in (10, 1000):
        instance = _with_s({(i, 0): 1 for i in range(rows)})
        problem = OpenRows(instance, 0)
        (x,) = problem.group([SCHEMA.table(S)], 1, [{}])
        problem.current[Attr(x, 0)] = -1
        domain = Concolic(problem, PARAMS, instance.database)
        count = domain.u(DUPLICATE, ())
        (atom,) = domain.atoms.values()
        sizes.append((_nodes(count), _nodes(atom)))
    assert sizes[0] == sizes[1]


LOGICAL = [
    "SELECT a FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    "SELECT a FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.b = r.b)",
    "SELECT a FROM r WHERE b IN (SELECT b FROM s WHERE s.c > 0)",
    "SELECT DISTINCT b FROM s",
    "SELECT r.a FROM r JOIN s ON r.b = s.b",
]


LOGIC = {Kind.SUMMAND, Kind.CONDITION, Kind.JOIN, Kind.NEGATION}


def _arithmetic(term: Term) -> bool:
    if isinstance(term, Add | Mul | Case):
        return True
    return any(_arithmetic(c) for c in term.children)


@pytest.mark.parametrize("sql", LOGICAL)
def test_a_multiplicity_that_encodes_logic_asks_a_formula(sql: str) -> None:
    """EXISTS, NOT EXISTS, IN, DISTINCT and joins ask conditions over atoms, with no
    sums or `CASE`, wherever the outcome is logic too: a summand, a condition, a
    join, a negation; counting outcomes (group sizes, group counts) count
    (design/generate.md §6.5)."""
    instance = Instance(SCHEMA)
    instance.commit(random_database(SCHEMA, 0, 2))
    for branch in _targets(sql):
        if branch.branch.decision.kind not in LOGIC:
            continue
        problem = _inputs(branch, instance)
        domain = Concolic(problem, PARAMS, problem.instance.database)
        for c in domain.asked(read_context(branch.condition)):
            if isinstance(c, Symbol):
                assert not _arithmetic(c.term), (branch.branch.outcome, c.term)


@pytest.mark.parametrize(
    ("sql", "kept"),
    [
        ("SELECT a FROM r WHERE SIGN(b + c) = 1", False),
        ("SELECT a FROM r WHERE SIGN(b) = 1", True),
    ],
)
def test_an_operator_the_encoding_does_not_state_is_concretized_and_pinned(
    sql: str, kept: bool
) -> None:
    """`SIGN` is uninterpreted. On two cells its value is the evaluator's at the
    current inputs, a constant, and the cells it reads are pinned; on one cell it
    stays a term, a test of the CSP (design/generate.md §6.5, §7.3, §7.5)."""
    instance = Instance(SCHEMA)
    (branch,) = [t for t in _targets(sql) if t.branch.outcome is Outcome.POSITIVE]
    problem = _inputs(branch, instance)
    domain = Concolic(problem, PARAMS, problem.instance.database)
    asked = domain.asked(read_context(branch.condition))
    if kept:
        assert not domain.pins
        return
    assert domain.pins
    assert all(
        states(t, SCHEMA)
        for a in asked
        if isinstance(a, Symbol)
        for t in _subterms(a.term)
        if _scalar_op(t)
    )


def _subterms(term: Term) -> Iterator[Term]:
    yield term
    for child in term.children:
        yield from _subterms(child)


def _scalar_op(term: Term) -> bool:
    return isinstance(term.sort, ScalarSort) and bool(term.children)


# ---- input rows bound to their atoms ----------------------------------------------


def _self_join(k: int) -> tuple[Term, UMul]:
    """`Σ_x₁ … Σ_xₖ s(x₁)·…·s(xₖ)`, and its product."""
    product = UMul(tuple(Rel(S, BVar(i, S_ROW)) for i in range(k)))
    term: Term = product
    for _ in range(k):
        term = Sigma(Lam(S_ROW, term))
    return term, product


@pytest.mark.parametrize("k", [2, 3, 4])
def test_a_self_join_over_rows_made_for_its_atoms_forms_one_binding(k: int) -> None:
    """`Σ_x₁ … Σ_xₖ s(x₁)·…·s(xₖ)` over `k` input rows of `s`, each made for one
    atom: where the context asks that a binding exist, each atom binds the row made
    for it, so the join forms one binding, linear in the atoms; where it does not,
    every atom binds every row, a binding for each choice of a row for each atom
    (design/generate.md §6.5)."""
    term, product = _self_join(k)
    instance = _with_s({})
    problem = OpenRows(instance, 0)
    for atom in product.args:
        assert isinstance(atom, Rel)
        (x,) = problem.group([SCHEMA.table(S)], 1, [{}])
        problem.made_for(x.index, [(product, atom)])
    aliased = Concolic(problem, PARAMS, instance.database).u(term, ())
    problem.asking = frozenset({product})
    bound = Concolic(problem, PARAMS, instance.database).u(term, ())
    assert isinstance(bound, Count) and len(bound.parts) == 1
    assert isinstance(aliased, Count) and len(aliased.parts) > k


W = BVar(0, S_ROW)


def test_under_a_negation_an_atom_meets_every_input_row_of_its_table() -> None:
    """`‖Σ_z s(z)·[z.b ≡ 1]·UNot(Σ_w s(w)·[w.c ≡ 2])‖` over one input row of `s` made
    for `s(z)`: the negation asks that no row of `s` meet it, so `s(w)` binds every
    input row of `s`, the one made for `s(z)` too, and the context is positive
    exactly where it is on the database the row makes (design/generate.md §6.5)."""
    inner = UMul((Rel(S, W), Indicator(NullSafeEQ(Attr(W, 1), Const(2, INT)))))
    outer = UMul(
        (
            Rel(S, W),
            Indicator(NullSafeEQ(Attr(W, 0), Const(1, INT))),
            UNot(Sigma(Lam(S_ROW, inner))),
        )
    )
    term = Squash(Sigma(Lam(S_ROW, outer)))
    instance = _with_s({})
    problem = OpenRows(instance, 0)
    (x,) = problem.group([SCHEMA.table(S)], 1, [{}])
    problem.made_for(x.index, [(outer, Rel(S, W))])
    problem.asking = frozenset({outer})
    for c, expected in [(2, False), (3, True)]:
        problem.current[Attr(x, 0)], problem.current[Attr(x, 1)] = 1, c
        domain = Concolic(problem, PARAMS, instance.database)
        asked = positive(domain.u(term, ()))
        database, _ = _made(problem, instance.database)
        assert (Evaluator(database, PARAMS).u(term, ()) > 0) is expected
        assert current(asked) is expected


SELF_JOINS = [
    "SELECT s1.b FROM s s1 JOIN s s2 ON s1.c = s2.b JOIN s s3 ON s2.c = s3.b",
    (
        "SELECT a FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.b = r.b)"
        " AND EXISTS (SELECT 1 FROM s WHERE s.c = r.c)"
    ),
    "SELECT a FROM r WHERE b IN (SELECT s1.b FROM s s1 JOIN s s2 ON s1.c = s2.b)",
]


@pytest.mark.parametrize("sql", SELF_JOINS)
def test_the_run_finds_the_cores_binding_of_each_atom(sql: str) -> None:
    """The core makes each input row for one atom of the context, named by its
    summand as the context holds it, flattened squashes too, and the run names it
    alike: each target's context is positive at the core's values, its atoms bound
    to the rows made for them (design/generate.md §6.3, §6.5)."""
    for branch in _targets(sql):
        problem = _inputs(branch, Instance(SCHEMA))
        assert problem.asking
        assert all(
            sum(i in rows for rows in problem.atoms.values()) == 1 for i in problem.rows
        )
        domain = Concolic(problem, PARAMS, problem.instance.database)
        asked = domain.asked(read_context(branch.condition))
        assert all(current(c) is True for c in asked), branch.branch


# ---- symbols ----------------------------------------------------------------------


def _input(value: Value) -> Symbol:
    return Symbol(Attr(BVar(0, SCHEMA.table(("public", "s")).row_sort), 0), value)


def test_an_operation_on_an_input_keeps_its_term_and_computes_its_value() -> None:
    found = at_least(plus(_input(3), 2), 5)
    assert isinstance(found, Symbol) and found.value is True
    row = (3, None)
    assert evaluate_value(found.term, {}, PARAMS, (row,)) is True


def test_an_operation_on_plain_values_is_a_plain_value() -> None:
    assert plus(3, 2) == 5


def test_false_decides_an_and_whatever_the_input() -> None:
    assert conjunction((False, at_least(_input(1), 1))) is False


def test_zero_does_not_decide_a_product() -> None:
    """`x * 0` is NULL where `x` is, so `[x * 0 IS NULL]` stays a term over `x`."""
    found = is_null(times(_input(3), 0), INT)
    assert isinstance(found, Symbol) and found.value is False


def test_an_unknown_comparison_reads_the_evaluator() -> None:
    found = at_least(_input(None), 1)
    assert isinstance(found, Symbol) and found.value is None
    assert isinstance(found.term, GTE3)


def test_a_symbol_has_no_python_truth() -> None:
    with pytest.raises(TypeError):
        bool(at_least(_input(1), 1))
