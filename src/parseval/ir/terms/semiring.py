"""U-semiring terms, sort `U` (design/uexpr.md §4.4)."""

from __future__ import annotations

from dataclasses import dataclass

from parseval.ir.sorts import BOOL, TupleSort, U, USort
from parseval.ir.terms.base import (
    Term,
    computed_sort,
    expect_bag,
    expect_nary,
    expect_nonempty,
    expect_sort,
)


@dataclass(frozen=True, slots=True, eq=False)
class Nat(Term):
    """Constant multiplicity n ∈ ℕ."""

    value: int

    def __post_init__(self) -> None:
        if self.value < 0:
            raise ValueError(f"Nat: value must be non-negative, got {self.value}")

    @computed_sort
    def sort(self) -> USort:
        return U


@dataclass(frozen=True, slots=True, eq=False)
class UAdd(Term):
    """n-ary `+`."""

    args: tuple[Term, ...]

    def __post_init__(self) -> None:
        expect_nary(self, self.args, U)

    @computed_sort
    def sort(self) -> USort:
        return U


@dataclass(frozen=True, slots=True, eq=False)
class UMul(Term):
    """n-ary `×`."""

    args: tuple[Term, ...]

    def __post_init__(self) -> None:
        expect_nary(self, self.args, U)

    @computed_sort
    def sort(self) -> USort:
        return U


@dataclass(frozen=True, slots=True, eq=False)
class Sigma(Term):
    """`Σ_t bag(t)`: the total multiplicity of a bag."""

    bag: Term

    def __post_init__(self) -> None:
        expect_bag(self, "bag", self.bag)

    @computed_sort
    def sort(self) -> USort:
        return U


@dataclass(frozen=True, slots=True, eq=False)
class Squash(Term):
    """`‖e‖ = min(e, 1)`."""

    arg: Term

    def __post_init__(self) -> None:
        expect_sort(self, "arg", self.arg, U)

    @computed_sort
    def sort(self) -> USort:
        return U


@dataclass(frozen=True, slots=True, eq=False)
class UNot(Term):
    """`not(e)`: 1 if `e = 0`, else 0."""

    arg: Term

    def __post_init__(self) -> None:
        expect_sort(self, "arg", self.arg, U)

    @computed_sort
    def sort(self) -> USort:
        return U


@dataclass(frozen=True, slots=True, eq=False)
class UMin(Term):
    """`min(left, right)`."""

    left: Term
    right: Term

    def __post_init__(self) -> None:
        expect_sort(self, "left", self.left, U)
        expect_sort(self, "right", self.right, U)

    @computed_sort
    def sort(self) -> USort:
        return U


@dataclass(frozen=True, slots=True, eq=False)
class UMonus(Term):
    """`max(0, left − right)`."""

    left: Term
    right: Term

    def __post_init__(self) -> None:
        expect_sort(self, "left", self.left, U)
        expect_sort(self, "right", self.right, U)

    @computed_sort
    def sort(self) -> USort:
        return U


@dataclass(frozen=True, slots=True, eq=False)
class Indicator(Term):
    """`[cond]`: 1 iff `cond` is TRUE; FALSE and UNKNOWN give 0."""

    cond: Term

    def __post_init__(self) -> None:
        expect_sort(self, "cond", self.cond, BOOL)

    @computed_sort
    def sort(self) -> USort:
        return U


@dataclass(frozen=True, slots=True, eq=False)
class Rel(Term):
    """`R(t)`: the multiplicity of tuple `arg` in the base table at path `table`."""

    table: tuple[str, ...]
    arg: Term

    def __post_init__(self) -> None:
        expect_nonempty(self, "table", self.table)
        expect_sort(self, "arg", self.arg, TupleSort)

    @computed_sort
    def sort(self) -> USort:
        return U
