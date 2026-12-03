"""`interface`: the interface an SMT solver's adapter implements (design/generate.md §2): it
builds the solver's terms and checks whether hypotheses entail a goal. The encoding of
conditions is written against it, so each solver is one adapter."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from fractions import Fraction
from typing import Any, Protocol, TypeVar

T = TypeVar("T")


class Kind(Enum):
    """The sorts of the theories the encoding uses."""

    BOOL = "Bool"
    INT = "Int"
    REAL = "Real"
    STRING = "String"


Literal = bool | int | Fraction | str


@dataclass(frozen=True, slots=True)
class Valid:
    """The hypotheses entail the goal."""


@dataclass(frozen=True, slots=True)
class Invalid:
    """Some valuation satisfies the hypotheses and not the goal; `Solver.model` gives
    one."""


@dataclass(frozen=True, slots=True)
class Undecided:
    """The solver could not tell."""


@dataclass(frozen=True, slots=True)
class Core:
    """The hypotheses hold with no valuation beside the assumptions at `indices`,
    positions in the assumptions asked: an unsatisfiable core over them."""

    indices: tuple[int, ...]


Check = Valid | Invalid | Undecided


class Solver(Protocol[T]):
    """Terms of type `T` over the theories of Booleans, integers, reals, strings and
    uninterpreted functions, and the check of an entailment."""

    def variable(self, name: str, kind: Kind) -> T:
        """The variable `name`; one name has one kind."""
        ...

    def literal(self, value: Literal, kind: Kind) -> T: ...

    def apply(
        self, name: str, params: Sequence[Kind], result: Kind, args: Sequence[T]
    ) -> T:
        """The uninterpreted function `name : params → result` at `args`."""
        ...

    def and_(self, args: Sequence[T]) -> T: ...
    def or_(self, args: Sequence[T]) -> T: ...
    def not_(self, arg: T) -> T: ...
    def ite(self, cond: T, then: T, other: T) -> T: ...
    def eq(self, left: T, right: T) -> T: ...

    def lt(self, left: T, right: T) -> T:
        """`<` on two numbers of one kind, or on two strings (lexicographic)."""
        ...

    def le(self, left: T, right: T) -> T: ...
    def add(self, left: T, right: T) -> T: ...
    def sub(self, left: T, right: T) -> T: ...
    def mul(self, left: T, right: T) -> T: ...
    def neg(self, arg: T) -> T: ...

    def div(self, left: T, right: T) -> T:
        """Division: of reals, exact; of integers, Euclidean (SMT-LIB's `div`)."""
        ...

    def to_real(self, arg: T) -> T: ...

    def to_int(self, arg: T) -> T:
        """The greatest integer not above the real `arg`."""
        ...

    def concat(self, args: Sequence[T]) -> T:
        """The strings `args` one after another."""
        ...

    def from_int(self, arg: T) -> T:
        """The decimal digits of the integer `arg`, at least `0`, with no leading
        zero."""
        ...

    def length(self, arg: T) -> T:
        """The number of characters of the string `arg`, an integer."""
        ...

    def index_of(self, arg: T, part: T) -> T:
        """The position of the first `part` in the string `arg`, counted from `0`; `0`
        for an empty `part`, `-1` where there is none."""
        ...

    def like(self, arg: T, pattern: str, fold: bool) -> T:
        """Whether the string `arg` matches the constant LIKE `pattern`: `%` any run,
        `_` one character; with `fold`, an ASCII letter either case."""
        ...

    def readable(self, arg: T) -> T:
        """Whether the string `arg` is readable: not empty, and every character
        printable ASCII, from ` ` to `~`."""
        ...

    def starts(self, arg: T, prefix: str) -> T:
        """Whether the string `arg` begins with the constant `prefix`."""
        ...

    def code(self, arg: T, index: int) -> T:
        """The code of the character of the string `arg` at `index`, counted from
        `0`, an integer; meaningless past its end."""
        ...

    def substring(self, arg: T, offset: T, length: T) -> T:
        """The `length` characters of `arg` from `offset`, counted from `0`, fewer at
        its end."""
        ...

    def check(self, hypotheses: Sequence[T], goal: T) -> Check:
        """Whether `hypotheses` entail `goal`."""
        ...

    def model(
        self,
        hypotheses: Sequence[T],
        goal: T,
        prefer: Sequence[T] = (),
        assumed: Sequence[T] = (),
    ) -> Mapping[str, Literal] | Valid | Core | Undecided:
        """Values of the variables where `hypotheses` and `assumed` hold and `goal`
        does not; `Valid` when there are none, as `check` would answer; a `Core` of
        `assumed` when there are none beside them; `Undecided` when the solver cannot
        tell. As many of `prefer` hold as can with the others, the first the most
        kept; while they conflict, the last of a conflict is given up; `assumed` is
        never given up."""
        ...


# A fresh solver for each question, so none holds another's assertions.
Solvers = Callable[[], Solver[Any]]
