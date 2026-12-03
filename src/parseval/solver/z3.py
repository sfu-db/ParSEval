"""`z3`: the adapter of Z3 to `Solver` (design/generate.md §2), and the only module that
imports it."""

from __future__ import annotations

import ctypes
from collections.abc import Callable, Sequence
from fractions import Fraction

import z3

from parseval.solver.interface import (
    Check,
    Core,
    Invalid,
    Kind,
    Literal,
    Undecided,
    Valid,
)


class Z3Adapter:
    """`Solver` over Z3's terms (design/generate.md §2), in a context of its own, so what
    it answers depends on what it was asked alone, not on what another adapter asked
    before (design/generate.md §7.4). Each question goes to a solver of its own, holding
    its hypotheses and its goal's negation, so a check costs what its question
    holds. Z3 terms are hash-consed, so a check is cached by the terms it asks about.
    A connective over a constant is folded where it is built; the adapter makes its
    two constants once and knows them by identity (design/generate.md §7.4)."""

    def __init__(self) -> None:
        self._context = z3.Context()
        self._sorts = {
            Kind.BOOL: z3.BoolSort(self._context),
            Kind.INT: z3.IntSort(self._context),
            Kind.REAL: z3.RealSort(self._context),
            Kind.STRING: z3.StringSort(self._context),
        }
        self._true = z3.BoolVal(True, self._context)
        self._false = z3.BoolVal(False, self._context)
        self._functions: dict[str, z3.FuncDeclRef] = {}
        # Keyed by the ids of the terms asked about, kept alive with the answer.
        self._checks: dict[tuple[frozenset[int], int], tuple[z3.BoolRef, Check]] = {}

    def variable(self, name: str, kind: Kind) -> z3.ExprRef:
        return z3.Const(name, self._sorts[kind])

    def literal(self, value: Literal, kind: Kind) -> z3.ExprRef:
        c = self._context
        match kind:
            case Kind.BOOL:
                return self._true if value else self._false
            case Kind.INT:
                return z3.IntVal(value, c)
            case Kind.REAL:
                assert isinstance(value, Fraction | int)
                return z3.RealVal(Fraction(value), c)
            case Kind.STRING:
                assert isinstance(value, str)
                return _string(value, c)

    def apply(
        self,
        name: str,
        params: Sequence[Kind],
        result: Kind,
        args: Sequence[z3.ExprRef],
    ) -> z3.ExprRef:
        function = self._functions.get(name)
        if function is None:
            sorts = [self._sorts[kind] for kind in (*params, result)]
            function = self._functions[name] = z3.Function(name, *sorts)
        return function(*args)

    def and_(self, args: Sequence[z3.ExprRef]) -> z3.ExprRef:
        if any(a is self._false for a in args):
            return self._false
        return self._joined(z3.And, [a for a in args if a is not self._true], True)

    def or_(self, args: Sequence[z3.ExprRef]) -> z3.ExprRef:
        if any(a is self._true for a in args):
            return self._true
        return self._joined(z3.Or, [a for a in args if a is not self._false], False)

    def _joined(
        self, connective: Callable[..., z3.ExprRef], args: list[z3.ExprRef], unit: bool
    ) -> z3.ExprRef:
        """`args` under `connective`, whose unit is `unit`: the unit when there are
        none, the one itself when there is one."""
        if not args:
            return self._true if unit else self._false
        return args[0] if len(args) == 1 else connective(*args)

    def not_(self, arg: z3.ExprRef) -> z3.ExprRef:
        if arg is self._true:
            return self._false
        if arg is self._false:
            return self._true
        return z3.Not(arg)

    def ite(self, cond: z3.ExprRef, then: z3.ExprRef, other: z3.ExprRef) -> z3.ExprRef:
        if cond is self._true:
            return then
        if cond is self._false:
            return other
        return z3.If(cond, then, other)

    def eq(self, left: z3.ExprRef, right: z3.ExprRef) -> z3.ExprRef:
        return left == right

    def lt(self, left: z3.ExprRef, right: z3.ExprRef) -> z3.ExprRef:
        return left < right

    def le(self, left: z3.ExprRef, right: z3.ExprRef) -> z3.ExprRef:
        return left <= right

    def add(self, left: z3.ExprRef, right: z3.ExprRef) -> z3.ExprRef:
        return left + right

    def sub(self, left: z3.ExprRef, right: z3.ExprRef) -> z3.ExprRef:
        return left - right

    def mul(self, left: z3.ExprRef, right: z3.ExprRef) -> z3.ExprRef:
        return left * right

    def neg(self, arg: z3.ExprRef) -> z3.ExprRef:
        return -arg

    def div(self, left: z3.ExprRef, right: z3.ExprRef) -> z3.ExprRef:
        return left / right

    def to_real(self, arg: z3.ExprRef) -> z3.ExprRef:
        return z3.ToReal(arg)

    def to_int(self, arg: z3.ExprRef) -> z3.ExprRef:
        assert isinstance(arg, z3.ArithRef)
        return z3.ToInt(arg)

    def concat(self, args: Sequence[z3.ExprRef]) -> z3.ExprRef:
        return z3.Concat(*args) if len(args) > 1 else args[0]

    def from_int(self, arg: z3.ExprRef) -> z3.ExprRef:
        return z3.IntToStr(arg)

    def index_of(self, arg: z3.ExprRef, part: z3.ExprRef) -> z3.ExprRef:
        return z3.IndexOf(arg, part, z3.IntVal(0, self._context))

    def length(self, arg: z3.ExprRef) -> z3.ExprRef:
        assert isinstance(arg, z3.SeqRef)
        return z3.Length(arg)

    def like(self, arg: z3.ExprRef, pattern: str, fold: bool) -> z3.ExprRef:
        assert isinstance(arg, z3.SeqRef)
        ctx = self._context
        any_char = z3.AllChar(z3.ReSort(self._sorts[Kind.STRING]))
        parts: list[z3.ReRef] = []
        for c in pattern:
            if c == "%":
                parts.append(z3.Star(any_char))
            elif c == "_":
                parts.append(any_char)
            elif fold and c.isascii() and c.isalpha():
                parts.append(
                    z3.Union(
                        z3.Re(_string(c.lower(), ctx)), z3.Re(_string(c.upper(), ctx))
                    )
                )
            else:
                parts.append(z3.Re(_string(c, ctx)))
        regex = (
            z3.Re("", ctx)
            if not parts
            else parts[0]
            if len(parts) == 1
            else z3.Concat(*parts)
        )
        return z3.InRe(arg, regex)

    def readable(self, arg: z3.ExprRef) -> z3.ExprRef:
        ctx = self._context
        return z3.InRe(arg, z3.Plus(z3.Range(_string(" ", ctx), _string("~", ctx))))

    def starts(self, arg: z3.ExprRef, prefix: str) -> z3.ExprRef:
        return z3.PrefixOf(_string(prefix, self._context), arg)

    def code(self, arg: z3.ExprRef, index: int) -> z3.ExprRef:
        return z3.StrToCode(z3.SubString(arg, index, 1))

    def substring(
        self, arg: z3.ExprRef, offset: z3.ExprRef, length: z3.ExprRef
    ) -> z3.ExprRef:
        assert isinstance(arg, z3.SeqRef)
        return z3.SubString(arg, offset, length)

    def check(self, hypotheses: Sequence[z3.ExprRef], goal: z3.ExprRef) -> Check:
        question = z3.And(*hypotheses, z3.Not(goal))
        key = (frozenset(h.get_id() for h in hypotheses), goal.get_id())
        known = self._checks.get(key)
        if known is not None:
            return known[1]
        match self._solver(question).check():
            case z3.unsat:
                answer: Check = Valid()
            case z3.sat:
                answer = Invalid()
            case z3.unknown:
                answer = Undecided()
            case other:
                raise ValueError(f"not an answer of Z3: {other}")
        self._checks[key] = (question, answer)
        return answer

    def model(
        self,
        hypotheses: Sequence[z3.ExprRef],
        goal: z3.ExprRef,
        prefer: Sequence[z3.ExprRef] = (),
        assumed: Sequence[z3.ExprRef] = (),
    ) -> dict[str, Literal] | Valid | Core | Undecided:
        """A model, the preferences and the assumptions tracked by literals of their
        own, the first preference the most kept: while they are unsatisfiable, the
        last preference of an unsatisfiable core is given up, one at a time
        (design/generate.md §7.4); a `Core` of the assumptions when a core holds them
        and no preference; `Valid` when it holds neither. The first core that holds a
        preference has the assumptions checked alone, once: blocked by themselves,
        their core is the answer and no preference is given up for nothing."""
        solver = self._solver(z3.And(*hypotheses, z3.Not(goal)))
        tracked = {
            z3.Bool(f"prefer!{i}", self._context): p for i, p in enumerate(prefer)
        }
        held = {
            z3.Bool(f"assumed!{i}", self._context): a for i, a in enumerate(assumed)
        }
        for literal, condition in (*tracked.items(), *held.items()):
            solver.add(z3.Implies(literal, condition))
        kept = list(tracked)
        assumptions = list(held)
        alone = not assumptions
        while True:
            match solver.check(*kept, *assumptions):
                case z3.sat:
                    found = _model(solver.model())
                    return {
                        k: v
                        for k, v in found.items()
                        if not k.startswith(("prefer!", "assumed!"))
                    }
                case z3.unsat:
                    core = {c.get_id() for c in solver.unsat_core()}
                    given_up = [k for k in kept if k.get_id() in core]
                    if given_up and not alone:
                        alone = True
                        if solver.check(*assumptions) == z3.unsat:
                            core = {c.get_id() for c in solver.unsat_core()}
                            given_up = []
                    if not given_up:
                        named = tuple(
                            i for i, a in enumerate(assumptions) if a.get_id() in core
                        )
                        return Core(named) if named else Valid()
                    # By identity: `==` on Z3 terms builds an equality and asks Z3
                    # whether it is true.
                    last = given_up[-1].get_id()
                    kept = [k for k in kept if k.get_id() != last]
                case _:
                    return Undecided()

    def _solver(self, question: z3.BoolRef) -> z3.Solver:
        """A solver of its own for `question`."""
        solver = z3.Solver(ctx=self._context)
        solver.add(question)
        return solver


def _model(model: z3.ModelRef) -> dict[str, Literal]:
    """The values of the model's variables, as Python values; a variable whose value
    no literal states exactly, an irrational number, is left out."""
    values: dict[str, Literal] = {}
    for decl in model.decls():
        if decl.arity() == 0:
            value = _value(model[decl])
            if value is not None:
                values[decl.name()] = value
    return values


def _value(value: z3.ExprRef) -> Literal | None:
    if z3.is_true(value) or z3.is_false(value):
        return z3.is_true(value)
    if z3.is_int_value(value):
        return value.as_long()
    if z3.is_rational_value(value):
        return value.as_fraction()
    if z3.is_string_value(value):
        return _text(value)
    if z3.is_algebraic_value(value):
        return None  # an irrational number: no literal is exactly it
    raise TypeError(f"unexpected model value {value}")


# ---- strings -------------------------------------------------------------------------
# Z3's `StringVal` reads `\u{…}` in its argument as an escape, and `as_string` writes
# every character outside printable ASCII as one, so neither round-trips a string; its
# code-point interface does.


def _string(text: str, context: z3.Context) -> z3.SeqRef:
    """The Z3 string literal whose characters are exactly those of `text`."""
    points = (ctypes.c_uint * len(text))(*map(ord, text))
    return z3.SeqRef(z3.Z3_mk_u32string(context.ref(), len(text), points), context)


def _text(value: z3.SeqRef) -> str:
    """The characters of the Z3 string literal `value`, exactly."""
    context, ast = value.ctx_ref(), value.as_ast()
    length = z3.Z3_get_string_length(context, ast)
    points = (ctypes.c_uint * length)()
    z3.Z3_get_string_contents(context, ast, length, points)
    return "".join(map(chr, points))
