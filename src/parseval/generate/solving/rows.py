"""`rows`: a target's input rows on a database (design/generate.md §6.5, §8.2, §7.1):
groups of rows, each with one multiplicity, an input, the classes a group's copies
vary in, the atoms each row was made for, the inputs' current values, the conditions
the schema puts on the cells the run reads against the fixed rows and between input
rows, the values a cell takes first, and the rows they make, a group as its
copies."""

from __future__ import annotations

from collections.abc import Container, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from parseval.generate.instance.fresh import FreshValues
from parseval.generate.instance.instance import Instance, Rows, made_rows
from parseval.ir.binding import instantiate
from parseval.ir.eval import Value
from parseval.ir.sorts import INT, ScalarSort
from parseval.ir.specs import Table
from parseval.ir.structure import (
    nary,
)
from parseval.ir.terms import (
    EQ3,
    GTE3,
    LTE3,
    And3,
    At,
    Attr,
    BVar,
    Const,
    FiniteMap,
    Indicator,
    IsNull,
    Not3,
    Or3,
    Rel,
    Term,
    Tuple,
)
from parseval.ir.values import literal

# A table atom of a context, named alike by the core and the run: the summand it is
# a factor of, as the context holds it, and the atom there (§6.5).
Atom = tuple[Term, Rel]


@dataclass
class OpenRows:
    """The input rows of one target on `instance`, each a variable `BVar(index)`, in
    groups: `multiplicities` gives each row the index of its group's multiplicity, an
    input, which names the group, `most` the multiplicity it may reach, `members` the
    rows of each group, and `varying` the columns of each row its copies differ in,
    each with the class whose copies share one value, a value the group holds, no
    input (§6.5). A row alone in a group of `most` one has a presence. `atoms` gives
    the rows made for each table atom of the context, which the run binds there
    where the context asks that a binding of the atom's summand exist, one of
    `asking` (§6.5). `current` holds the value of every input, a cell `x.j` or a
    multiplicity, and of every held cell; `hints`, for each foreign-key cell, the
    keys of the fixed rows it may reference. One target's mutable state."""

    instance: Instance
    next: int
    rows: dict[int, Table] = field(default_factory=dict)
    multiplicities: dict[int, int] = field(default_factory=dict)
    most: dict[int, int] = field(default_factory=dict)
    members: dict[int, tuple[int, ...]] = field(default_factory=dict)
    varying: dict[int, dict[int, Hashable]] = field(default_factory=dict)
    copy_values: dict[tuple[Hashable, int], Value] = field(default_factory=dict)
    atoms: dict[Atom, list[int]] = field(default_factory=dict)
    asking: frozenset[Term] = frozenset()
    current: dict[Term, Value] = field(default_factory=dict)
    hints: dict[Term, tuple[Value, ...]] = field(default_factory=dict)
    # The `COUNT`s the context compares only with integer constants (§6.2, §7.5).
    sized: frozenset[Term] = frozenset()
    fresh_values: FreshValues = field(init=False)
    # The fixed rows' keys of each table, by the key's columns (`_keys`).
    _fixed_keys: dict[tuple[tuple[str, ...], tuple[int, ...]], FiniteMap] = field(
        default_factory=dict
    )

    def __post_init__(self) -> None:
        self.fresh_values = FreshValues(self._held)

    def _open(self, table: Table) -> BVar:
        """A row of `table`, a new variable; its cells take their first values
        (§8.1): a fixed parent's key for a foreign-key cell with one, else a fresh
        value."""
        index, self.next = self.next, self.next + 1
        self.rows[index] = table
        x = BVar(index, table.row_sort)
        self.hints.update(self._parents(table, x))
        for j in range(len(table.columns)):
            cell = Attr(x, j)
            parents = self.hints.get(cell)
            value = parents[0] if parents else self.fresh(table.columns[j].sort)
            self.assign({cell: value})
        return x

    def group(
        self,
        tables: Sequence[Table],
        most: int,
        varying: Sequence[Mapping[int, Hashable]],
    ) -> list[BVar]:
        """A group: a row of each of `tables`, and one multiplicity, an input of its
        own, at most `most`, at first `most`. Row `k`'s copies differ in the columns of `varying[k]`, each with its class: the
        columns of one class hold one fresh value in the group and take another in
        each further copy; they are no inputs (§6.5)."""
        rows = [self._open(table) for table in tables]
        multiplicity, self.next = self.next, self.next + 1
        self.members[multiplicity] = tuple(x.index for x in rows)
        held: dict[Hashable, Value] = {}
        for x, table, columns in zip(rows, tables, varying):
            self.multiplicities[x.index] = multiplicity
            self.most[x.index] = most
            self.varying[x.index] = {
                j: (multiplicity, c) if c is not None else (multiplicity, x.index, j)
                for j, c in columns.items()
            }
            for j, c in self.varying[x.index].items():
                if c not in held:
                    held[c] = self.fresh(table.columns[j].sort)
                self.assign({Attr(x, j): held[c]})
        self.assign({BVar(multiplicity, INT): most})
        return rows

    def made_for(self, index: int, atoms: Iterable[Atom]) -> None:
        """Make the row `index` one of the rows made for each of `atoms` (§6.5)."""
        for atom in atoms:
            self.atoms.setdefault(atom, []).append(index)

    def multiplicity(self, index: int) -> BVar:
        """The multiplicity input of the row `index`, its group's."""
        return BVar(self.multiplicities[index], INT)

    def group_of(self, index: int) -> tuple[int, ...]:
        """The rows of the group of the row `index`."""
        return self.members[self.multiplicities[index]]

    def made(self) -> Rows:
        """The rows the inputs give at their current values: a group of
        multiplicity `m` as `m` copies of each of its rows, each but the first with
        its own fresh value in each class its copies differ in (§6.5, §8.1)."""
        entries: list[tuple[Table, tuple[Value, ...]]] = []
        for index, table in sorted(self.rows.items()):
            x = BVar(index, table.row_sort)
            row = tuple(self.current[Attr(x, j)] for j in range(len(table.columns)))
            copies = self.current[self.multiplicity(index)]
            assert isinstance(copies, int)
            varying = self.varying.get(index, {})
            for k in range(copies):
                copy = list(row)
                for j, c in varying.items() if k else ():
                    copy[j] = self._copied(c, k, table.columns[j].sort)
                entries.append((table, tuple(copy)))
        return made_rows(entries)

    def _copied(self, c: Hashable, k: int, sort: ScalarSort) -> Value:
        """The value of the class `c` in copy `k`: a fresh value, drawn the first
        time and held, so a copy stays the row it was and every column of the class
        holds it (§6.5, §8.1)."""
        key = (c, k)
        found = self.copy_values.get(key)
        if found is None:
            found = self.copy_values[key] = self.fresh(sort)
            self.fresh_values.hold(found, sort)
        return found

    def assign(self, values: Mapping[Term, Value]) -> None:
        """The inputs given these current values, which fresh values avoid from now
        on (§8.1). A family's generator is made at its first input's value, so what
        it holds follows the values assigned alone, not when a fresh value of the
        family is first asked."""
        for c, value in values.items():
            self.current[c] = value
            if isinstance(c.sort, ScalarSort) and not self._counts(c):
                self.fresh_values.hold(value, c.sort)

    def _counts(self, c: Term) -> bool:
        """Whether the input `c` is a multiplicity, no value of a column, which fresh
        values need not avoid."""
        return isinstance(c, BVar) and c.index in self.multiplicities.values()

    def fresh(self, sort: ScalarSort, taken: Container[Value] = ()) -> Value:
        """A fresh value of `sort`: held by no fixed cell, no input of its family and
        not in `taken` (§8.1)."""
        return self.fresh_values.first(sort, taken)

    def _held(self, sort: ScalarSort) -> set[Value]:
        """The values `sort`'s family holds when its fresh values are first asked:
        the fixed cells' and the inputs' (§8.1)."""
        family = type(sort)
        found = set(self.instance.held(sort))
        found.update(
            v
            for c, v in self.current.items()
            if type(c.sort) is family and not self._counts(c)
        )
        return found

    @property
    def never_null(self) -> frozenset[Term]:
        """The inputs that are never NULL: the cells of NOT NULL columns and the
        multiplicities (§8.2, §7.2)."""
        found: set[Term] = {BVar(p, INT) for p in self.multiplicities.values()}
        for index, table in self.rows.items():
            x = BVar(index, table.row_sort)
            found.update(
                Attr(x, j) for j, c in enumerate(table.columns) if not c.nullable
            )
        return frozenset(found)

    def schema_requirements(self, read: frozenset[Term]) -> list[Term]:
        """The schema's conditions on the input rows, over the cells in `read`, every
        other cell a constant at its current value: CHECK, each key none of the
        fixed rows' keys, one condition over their map (§6.5), and apart from every
        other input row's, and each multiplicity read within its bounds. A key whose cells are all unread and whose values
        meet another row's key is read. NOT NULL is `never_null`; foreign keys are the
        chase's, after solving (§8.2, §7.1)."""
        read = read | self._colliding(read)
        found: list[Term] = []
        for index, table in self.rows.items():
            found.extend(self._own(table, BVar(index, table.row_sort), read))
        found.extend(self._distinct(read))
        for multiplicity, rows in self.members.items():
            m = BVar(multiplicity, INT)
            if m in read:
                most = Const(self.most[rows[0]], INT)
                low, high = GTE3(m, Const(0, INT)), LTE3(m, most)
                found.append(Indicator(And3((low, high))))
        return found

    def _own(self, table: Table, x: BVar, read: frozenset[Term]) -> list[Term]:
        found: list[Term] = []
        for check in table.checks:
            c = instantiate(check, x)
            found.append(Indicator(Or3((c, IsNull(c)))))
        for key in table.key_columns:
            held = self._keys(table, key)
            if not held.entries or not any(Attr(x, i) in read for i in key):
                continue
            cells = tuple(self._cell(x, i, read) for i in key)
            at = cells[0] if len(cells) == 1 else Tuple(cells)
            met = At(held, at, (True,) * len(key), INT)
            found.append(Indicator(EQ3(met, Const(0, INT))))
        return found

    def _keys(self, table: Table, key: tuple[int, ...]) -> FiniteMap:
        """The map of the keys `key` of the fixed rows of `table` that hold no NULL
        there, each to `1`: a new row's key is none of them, one condition over the
        map, never one per fixed row (§6.5, §8.2)."""
        found = self._fixed_keys.get((table.name, key))
        if found is None:
            held = {
                values[0] if len(values) == 1 else values: 1
                for row in self.instance.database[table.name]
                if None not in (values := tuple(row[i] for i in key))
            }
            found = self._fixed_keys[table.name, key] = FiniteMap(held, 0)
        return found

    def _parents(self, table: Table, x: BVar) -> Mapping[Term, tuple[Value, ...]]:
        """For each column of a foreign key of `x`, the values the fixed rows of the
        referenced table hold in the column it references."""
        found: dict[Term, tuple[Value, ...]] = {}
        for fk in table.foreign_keys:
            parent = self.instance.schema.table(fk.table)
            rows = self.instance.database[parent.name]
            for column, referenced in zip(fk.columns, fk.references):
                at = parent.index(referenced)
                values = tuple(dict.fromkeys(r[at] for r in rows if r[at] is not None))
                if values:
                    found[Attr(x, table.index(column))] = values
        return found

    def _distinct(self, read: frozenset[Term]) -> list[Term]:
        """For two input rows of one table, and each key: their keys apart (§6.5,
        §8.2); the core makes rows a key equates one row (§6.3)."""
        found: list[Term] = []
        indices = sorted(self.rows)
        for k, a in enumerate(indices):
            for b in indices[k + 1 :]:
                table = self.rows[a]
                if self.rows[b].name != table.name:
                    continue
                x, y = BVar(a, table.row_sort), BVar(b, table.row_sort)
                for key in table.key_columns:
                    if any(
                        Attr(x, i) not in read
                        and Attr(y, i) not in read
                        and self.current[Attr(x, i)] != self.current[Attr(y, i)]
                        for i in key
                    ):
                        continue
                    same = nary(
                        And3,
                        [
                            EQ3(self._cell(x, i, read), self._cell(y, i, read))
                            for i in key
                        ],
                    )
                    found.append(Indicator(Or3((Not3(same), IsNull(same)))))
        return found

    def _colliding(self, read: frozenset[Term]) -> frozenset[Term]:
        """The cells of each key of an input row that are all unread, hold no NULL,
        and meet the key of a fixed row or of another input row whose key is unread
        too: a foreign key at a parent's key (§8.2, §7.3)."""
        found: set[Term] = set()
        keys: dict[tuple[tuple[str, ...], tuple[int, ...], tuple[Value, ...]], int] = {}
        for index, table in sorted(self.rows.items()):
            x = BVar(index, table.row_sort)
            for key in table.key_columns:
                cells = [Attr(x, i) for i in key]
                values = tuple(self.current[c] for c in cells)
                if any(c in read for c in cells) or None in values:
                    continue
                fixed = any(
                    tuple(row[i] for i in key) == values
                    for row in self.instance.database[table.name]
                )
                at = (table.name, key, values)
                if fixed or at in keys:
                    found.update(cells)
                    other = BVar(keys.get(at, index), table.row_sort)
                    found.update(Attr(other, i) for i in key)
                keys.setdefault(at, index)
        return frozenset(found)

    def _cell(self, x: BVar, j: int, read: frozenset[Term]) -> Term:
        """The cell `x.j` when read, else the literal of its current value."""
        cell = Attr(x, j)
        if cell in read:
            return cell
        value, sort = self.current[cell], cell.sort
        assert isinstance(sort, ScalarSort)
        return literal(value, sort)
