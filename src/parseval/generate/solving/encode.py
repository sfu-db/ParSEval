"""`encode`: `generate`'s encoding of requirements (design/generate.md §7.5): the shared
encoding, and the operators the proving policy leaves unknown whose meaning SMT states, each
as `eval.py` computes it: `Format` as the text of its zero-padded fields, that text
read as a number (`NumericPrefix`) by its fields, `ReadMoment`
of a text as the moment whose text it is, casts of numbers and moments to text and
between numbers, SQLite's `substr` at any constant
start, `Float` arithmetic over the reals, and a dialect's built-in by its `encode`
(design/dialects.md §3.2). `states` lists them, and the concolic run
concretizes any operator it does not list, so no function the solver may choose
reaches it; a failing operator is its sort's default. Each variable is held within
its sort's domain, which `decoded` reads back (§7.4)."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from typing import Generic

from parseval.ir import terms
from parseval.ir.eval import operation
from parseval.ir.sorts import (
    TIMESTAMP,
    BoolSort,
    DateSort,
    DecimalSort,
    FloatSort,
    IntSort,
    ScalarSort,
    Sort,
    StringSort,
    TimeSort,
    TimestampSort,
    TimestampTZSort,
)
from parseval.ir.specs import Schema
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LTE3,
    NEQ3,
    Arithmetic,
    Case,
    Cast,
    Const,
    Format,
    Lam,
    Neg,
    NumericPrefix,
    ReadMoment,
    Substr,
    Term,
    TryCast,
    UninterpretedFunc,
)
from parseval.ir.terms.base import per_term
from parseval.ir.terms.scalar import ConstValue
from parseval.ir.terms.strings import (
    FIELDS,
    Like,
    directives,
)
from parseval.ir.values import default, fitted, literal, read
from parseval.solver.encode import (
    DAY,
    EPOCH,
    MICROSECOND,
    ORDERS,
    Encoder,
    Pair,
    kind,
    stated,
    unify,
    variables,
)
from parseval.solver.interface import Kind, Literal, Solver, T

# SQLite's spaces (`sqlite3Isspace`), skipped before a numeral.
_SPACES = frozenset(" \t\n\v\f\r")
# A double's spacing near `x` is at most `|x|·2⁻⁵²` (binary64, normal numbers).
_SPACING = Fraction(1, 2**52)


def states(term: Term, schema: Schema) -> bool:
    """Whether `generate`'s encoding states the operator at the root of the scalar
    `term`, read over databases of `schema`: the shared encoding's, and those below
    (design/generate.md §7.5)."""
    if stated(term):
        return True
    match term:
        case Format() | ReadMoment():
            return True
        case NumericPrefix(arg=arg, sort=sort):
            return _written(arg) and (isinstance(sort, IntSort) or not _exponent(arg))
        case Like(pattern=Const(value=str())):
            return True
        case Cast(arg=arg, sort=sort) | TryCast(arg=arg, sort=sort):
            return _cast_stated(arg.sort, sort)
        case Substr(start=Const(value=int()), length=None | Const(value=int())):
            return True
        case Neg() | Arithmetic():
            return isinstance(term.sort, FloatSort)
        case UninterpretedFunc(name=name):
            builtin = schema.builtin(name)
            return builtin is not None and builtin.encode is not None
    return False


def _written(term: Term) -> bool:
    """Whether the text `term` is written by fields or is constant, so the encoding
    reads it by its characters (`_characters`): `Format(d, f)`, a date or a moment
    cast to text, a string constant."""
    match term:
        case Format() | Const(value=str()):
            return True
        case (
            Cast(arg=x, sort=StringSort(length=None))
            | TryCast(arg=x, sort=StringSort(length=None))
        ):
            return isinstance(x.sort, DateSort | TimestampSort)
    return False


def _exponent(term: Term) -> bool:
    """Whether the written text `term` may hold a float's exponent, an `e` after its
    digits: a format or a constant with an `e` in it."""
    match term:
        case Format(format=text) | Const(value=str(text)):
            return "e" in text.lower()
    return False


def _cast_stated(source: Sort, target: Sort) -> bool:
    """Whether a cast from `source` to `target` is stated: to text from an integer, a
    date or a timestamp; to an integer from a decimal or a float; to a decimal or a
    float from a number. Only the cast to a bounded decimal fails, where the value
    rounded to its scale has more digits than its precision."""
    match target:
        case StringSort():
            return isinstance(source, IntSort | DateSort | TimestampSort)
        case IntSort():
            return isinstance(source, DecimalSort | FloatSort)
        case DecimalSort() | FloatSort():
            return isinstance(source, IntSort | DecimalSort | FloatSort)
    return False


class GeneratingEncoder(Encoder[T]):
    """The encoding `generate` solves with (design/generate.md §7.5), over databases of
    `schema`, with the cells `concrete` never NULL (§7.2)."""

    def __init__(
        self, solver: Solver[T], concrete: frozenset[Term], schema: Schema
    ) -> None:
        super().__init__(solver)
        self.concrete = concrete
        self.schema = schema
        # The domain of each variable, by the cell or the `ReadMoment` it stands for.
        self._domains: dict[Term, list[T]] = {}
        self._moments: dict[Term, T] = {}
        self._failing: dict[Term, T] = {}

    def variable(self, cell: Term, sort: ScalarSort) -> Pair[T]:
        """The variable, its value held within the domain of `sort` (§7.4); a
        concrete cell is its value, its NULL part FALSE (§7.2, §7.5)."""
        found = super().variable(cell, sort)
        self._domains.setdefault(cell, _domain(self.solver, found.value, sort))
        if cell in self.concrete:
            return Pair(self.solver.literal(False, Kind.BOOL), found.value, found.kind)
        return found

    def defined(self, requirements: Sequence[Term]) -> list[T]:
        """That no partial operation the encoded `requirements` reach fails: of each,
        that its failure under the `CASE` arms that reach it is false. `generate`
        refuses a database on which the query fails (§1), so the solver is offered
        none (§7.5)."""
        s = self.solver
        found: list[T] = []
        seen: set[tuple[Term, tuple[tuple[Term, bool], ...]]] = set()

        def walk(term: Term, guards: tuple[tuple[Term, bool], ...]) -> None:
            if (term, guards) in seen:
                return
            seen.add((term, guards))
            failing = self._failing.get(term)
            if failing is not None:
                reached = [self._arm(cond, taken) for cond, taken in guards]
                found.append(s.not_(s.and_([*reached, failing])))
            match term:
                case Case(branches=branches, default=default):
                    passed: tuple[tuple[Term, bool], ...] = ()
                    for cond, value in branches:
                        walk(cond, guards + passed)
                        walk(value, guards + passed + ((cond, True),))
                        passed += ((cond, False),)
                    walk(default, guards + passed)
                    return
                case Lam():
                    return
            for child in term.children:
                walk(child, guards)

        for r in requirements:
            walk(r, ())
        return found

    def _arm(self, cond: Term, taken: bool) -> T:
        """That `CASE` takes the arm of `cond`, or passes it."""
        chosen = self.true(self.scalar(cond))
        return chosen if taken else self.solver.not_(chosen)

    def domains(self, terms: Sequence[Term]) -> list[T]:
        """That every variable the encoded `terms` read holds a value of its sort,
        one that `decoded` reads back: a string no longer than its length, a decimal
        within its precision, a float within the doubles, a moment within the
        calendar; none of a variable only an earlier question read (§7.4)."""
        keys = dict.fromkeys(k for t in terms for k in (*variables(t), *_moments(t)))
        return [d for k in keys for d in self._domains.get(k, ())]

    def undefined(self, term: Term, args: Sequence[T], k: Kind, failing: T) -> T:
        """The default of `term`'s sort, as `generate`'s evaluation parameters give a
        failing operator, the condition under which it fails kept for `defined`
        (§7.3, §7.5)."""
        self._failing[term] = failing
        sort = term.sort
        assert isinstance(sort, ScalarSort)
        return self.scalar(literal(default(sort), sort)).value

    def other(self, term: Term) -> Pair[T]:
        match term:
            case Like(arg=arg, pattern=Const(value=str(pattern)), fold=fold):
                written = None if isinstance(arg, Const) else self._characters(arg)
                if written is not None:
                    null, layouts = written
                    s = self.solver
                    found = [
                        s.and_([c, self._like(x, pattern, fold)]) for c, x in layouts
                    ]
                    return Pair(null, s.or_(found), Kind.BOOL)
                p = self.scalar(arg)
                return Pair(p.null, self.solver.like(p.value, pattern, fold), Kind.BOOL)
            case Format(arg=arg, format=text):
                p = self.scalar(arg)
                return Pair(p.null, self._text(p.value, arg.sort, text), Kind.STRING)
            case ReadMoment(arg=arg):
                return self._read_moment(term, self.scalar(arg))
            case NumericPrefix(arg=arg, sort=sort) if states(term, self.schema):
                written = self._characters(arg)
                assert written is not None
                null, layouts = written
                integer = isinstance(sort, IntSort)
                numerals = [(c, self._numeral(cs, integer)) for c, cs in layouts]
                number = numerals[-1][1]
                for holds, numeral in reversed(numerals[:-1]):
                    number = self.solver.ite(holds, numeral, number)
                return Pair(null, number, Kind.INT if integer else Kind.REAL)
            case Cast(arg=arg, sort=sort) | TryCast(arg=arg, sort=sort) if _cast_stated(
                arg.sort, sort
            ):
                return self._cast(term, self.scalar(arg), arg.sort, sort)
            case Substr(arg=arg, start=Const(value=int(start)), length=None):
                return self._substr(self.scalar(arg), start, None)
            case Substr(
                arg=arg, start=Const(value=int(start)), length=Const(value=int(n))
            ):
                return self._substr(self.scalar(arg), start, n)
            case Neg(arg=arg) if isinstance(term.sort, FloatSort):
                p = self.scalar(arg)
                return Pair(p.null, self.solver.neg(p.value), p.kind)
            case Arithmetic(left=left, right=right) if isinstance(term.sort, FloatSort):
                return self.arithmetic(term, left, right)
            case UninterpretedFunc(name=name, args=args, sort=sort):
                builtin = self.schema.builtin(name)
                if builtin is not None and builtin.encode is not None:
                    return self._builtin(builtin.encode, args, sort)
        raise TypeError(f"generate's encoding does not state {term}; concretize it")

    def _builtin(
        self, encode: Callable[..., T], args: Sequence[Term], sort: Sort
    ) -> Pair[T]:
        """A strict built-in: NULL when an argument is, else its `encode` of the
        arguments' values (design/dialects.md §3.2)."""
        pairs = [self.scalar(arg) for arg in args]
        null = self.solver.or_([p.null for p in pairs])
        value = encode(self.solver, *(p.value for p in pairs))
        return Pair(null, value, kind(sort))

    # ---- text written by fields -------------------------------------------------------

    def same(self, left: Term, right: Term) -> T:
        """`≡`: texts written by fields by their characters (`_characters`); an
        integer's text against a constant or another's by the values (`_uncast`); else
        the shared encoding's (design/generate.md §7.5)."""
        s = self.solver
        written = self._written_pair(left, right)
        if written is not None:
            (a_null, a), (b_null, b) = written
            equal = self._written_order(EQ3, a, b)
            both = s.and_([s.not_(a_null), s.not_(b_null), equal])
            return s.or_([s.and_([a_null, b_null]), both])
        found = _uncast(left, right)
        if found is None:
            return super().same(left, right)
        a_value, b_value = found
        if b_value is None:
            return s.literal(False, Kind.BOOL)
        return super().same(a_value, b_value)

    def _written_pair(
        self, left: Term, right: Term
    ) -> tuple[_Written[T], _Written[T]] | None:
        """Both sides as texts written by fields, when one is such a text and the
        other one too or a constant; None otherwise."""
        if isinstance(left, Const) and isinstance(right, Const):
            return None
        a = self._characters(left)
        b = None if a is None else self._characters(right)
        if a is None or b is None:
            return None
        return a, b

    def _characters(self, term: Term) -> _Written[T] | None:
        """The text `term` writes, by its characters: a constant; `Format(d, f)`; a
        date cast to text, `%Y-%m-%d`; a timestamp cast to text, `%Y-%m-%d
        %H:%M:%S` with `.` and six digits after it when its microseconds are not
        zero, a layout for each (design/generate.md §7.5). None for any other term."""
        s = self.solver
        true = s.literal(True, Kind.BOOL)
        match term:
            case Const(value=str(c)):
                return s.literal(False, Kind.BOOL), [(true, list(c))]
            case Format(arg=arg, format=text):
                p = self.scalar(arg)
                return p.null, [(true, self._written_by(p.value, arg.sort, text))]
            case (
                Cast(arg=x, sort=StringSort(length=None))
                | TryCast(arg=x, sort=StringSort(length=None))
            ):
                match x.sort:
                    case DateSort():
                        p = self.scalar(x)
                        return p.null, [(true, self._written_by(p.value, x.sort, _DAY))]
                    case TimestampSort():
                        p = self.scalar(x)
                        whole = self._written_by(p.value, x.sort, _MOMENT)
                        (micros,) = self.fields(p.value, x.sort, ["f"])
                        zero = s.eq(micros, s.literal(0, Kind.INT))
                        fraction = [".", *_digits(_Field(micros, 6))]
                        return p.null, [(zero, whole), (s.not_(zero), whole + fraction)]
        return None

    def _written_by(self, x: T, sort: Sort, text: str) -> list[_Char[T]]:
        """The characters the date or moment `x` writes by the format `text`: its
        literal characters, and each field's digits, zero-padded to its width."""
        found = iter(self.fields(x, sort, directives(text)))
        chars: list[_Char[T]] = []
        for piece in re.split(r"(%.)", text):
            if piece == "%%":
                chars.append("%")
            elif len(piece) == 2 and piece[0] == "%":
                chars.extend(_digits(_Field(next(found), FIELDS[piece[1]])))
            else:
                chars.extend(piece)
        return chars

    def _written_order(
        self, op: type[Term], a: list[_Layout[T]], b: list[_Layout[T]]
    ) -> T:
        """The comparison `op` of two written texts by their layouts, NULL aside: of
        the layouts that hold, their characters in order."""
        s = self.solver
        return s.or_(
            [
                s.and_([when_a, when_b, self._characters_ordered(op, x, y)])
                for when_a, x in a
                for when_b, y in b
            ]
        )

    def _characters_ordered(
        self, op: type[Term], a: list[_Char[T]], b: list[_Char[T]]
    ) -> T:
        """The comparison `op` of two character sequences, as strings compare: by
        the first character where they differ, else the shorter first."""
        s = self.solver
        units = self._units(a, b)
        equal = [self._equal(x, y) for x, y in units]

        def first(smaller: int, larger: int, shorter: bool) -> T:
            found = [
                s.and_([*equal[:k], self._less(unit[smaller], unit[larger])])
                for k, unit in enumerate(units)
            ]
            if shorter:
                found.append(s.and_(equal))
            return s.or_(found)

        same = s.and_(equal) if len(a) == len(b) else s.literal(False, Kind.BOOL)
        match op:
            case terms.EQ3:
                return same
            case terms.NEQ3:
                return s.not_(same)
            case terms.LT3:
                return first(0, 1, len(a) < len(b))
            case terms.LTE3:
                return s.or_([first(0, 1, len(a) < len(b)), same])
            case terms.GT3:
                return first(1, 0, len(b) < len(a))
            case terms.GTE3:
                return s.or_([first(1, 0, len(b) < len(a)), same])
        raise TypeError(f"not a comparison: {op.__name__}")

    def _units(
        self, a: list[_Char[T]], b: list[_Char[T]]
    ) -> list[tuple[int | T, int | T]]:
        """The aligned positions of `a` and `b`, over the shorter, as numbers that
        order as the texts do: a field against a field of its width or as many
        digits of a constant, as the numbers; any other position, as character
        codes."""
        n = min(len(a), len(b))
        units: list[tuple[int | T, int | T]] = []
        k = 0
        while k < n:
            aligned = _aligned(a, b, k, n)
            if aligned is None:
                units.append((self._code(a[k]), self._code(b[k])))
                k += 1
            else:
                x, y, width = aligned
                units.append((x, y))
                k += width
        return units

    def _numeral(self, chars: list[_Char[T]], integer: bool) -> T:
        """The number the longest numeral prefix of the characters `chars` spells, as
        `numeric_prefix`: past the leading spaces, a sign, then the digits up to the
        first other character, each whole field its value times a power of ten, and
        for a float the digits after a `.`; `0` where no digit is (design/generate.md
        §7.5)."""
        s = self.solver
        k = 0
        while k < len(chars) and chars[k] in _SPACES:
            k += 1
        negative = k < len(chars) and chars[k] == "-"
        if k < len(chars) and chars[k] in ("+", "-"):
            k += 1
        whole, k, count = self._digit_run(chars, k)
        value = whole if integer else s.to_real(whole)
        if not integer and k < len(chars) and chars[k] == ".":
            fraction, _, places = self._digit_run(chars, k + 1)
            if places:
                scale = s.literal(Fraction(1, 10**places), Kind.REAL)
                value = s.add(value, s.mul(scale, s.to_real(fraction)))
            count += places
        zero = s.literal(
            0 if integer else Fraction(0), Kind.INT if integer else Kind.REAL
        )
        if not count:
            return zero
        return s.sub(zero, value) if negative else value

    def _digit_run(self, chars: list[_Char[T]], k: int) -> tuple[T, int, int]:
        """The number the digits of `chars` from `k` spell, up to the first other
        character, a whole field by its value; the position past them and their
        number."""
        s = self.solver
        value = s.literal(0, Kind.INT)
        start = k
        while k < len(chars):
            c = chars[k]
            field = _field_at(chars, k)
            if field is not None:
                part, width = field.value, field.width
            elif isinstance(c, str) and c.isdigit() and c.isascii():
                part, width = s.literal(int(c), Kind.INT), 1
            elif not isinstance(c, str):
                part, width = self._digit(c), 1
            else:
                break
            value = s.add(s.mul(s.literal(10**width, Kind.INT), value), part)
            k += width
        return value, k, k - start

    def _code(self, c: _Char[T]) -> int | T:
        """The code of the character `c`: a literal's, or `0`'s plus its digit."""
        if isinstance(c, str):
            return ord(c)
        return self.solver.add(self.solver.literal(ord("0"), Kind.INT), self._digit(c))

    def _digit(self, c: tuple[_Field[T], int]) -> T:
        """The digit of a field at a place, counted from the right from `0`."""
        s = self.solver
        field, place = c

        def below(p: int) -> T:
            return s.div(field.value, s.literal(10**p, Kind.INT))

        return s.sub(below(place), s.mul(s.literal(10, Kind.INT), below(place + 1)))

    def _equal(self, x: int | T, y: int | T) -> T:
        if isinstance(x, int) and isinstance(y, int):
            return self.solver.literal(x == y, Kind.BOOL)
        return self.solver.eq(self._number(x), self._number(y))

    def _less(self, x: int | T, y: int | T) -> T:
        if isinstance(x, int) and isinstance(y, int):
            return self.solver.literal(x < y, Kind.BOOL)
        return self.solver.lt(self._number(x), self._number(y))

    def _number(self, x: int | T) -> T:
        return self.solver.literal(x, Kind.INT) if isinstance(x, int) else x

    def _like(self, chars: list[_Char[T]], pattern: str, fold: bool) -> T:
        """Whether the characters `chars` match the `LIKE` `pattern`, as
        `strings.like`: `%` any run of them, `_` one, any other character itself,
        with `fold` an ASCII letter either case."""
        s = self.solver
        found: dict[tuple[int, int], T] = {}

        def matches(i: int, j: int) -> T:
            key = (i, j)
            if key not in found:
                if i == len(pattern):
                    result = s.literal(j == len(chars), Kind.BOOL)
                elif pattern[i] == "%":
                    rest = range(j, len(chars) + 1)
                    result = s.or_([matches(i + 1, k) for k in rest])
                elif j == len(chars):
                    result = s.literal(False, Kind.BOOL)
                elif pattern[i] == "_":
                    result = matches(i + 1, j + 1)
                else:
                    here = self._is_char(chars[j], pattern[i], fold)
                    result = s.and_([here, matches(i + 1, j + 1)])
                found[key] = result
            return found[key]

        return matches(0, 0)

    def _is_char(self, c: _Char[T], wanted: str, fold: bool) -> T:
        """Whether the character `c` is `wanted`, with `fold` an ASCII letter either
        case."""
        s = self.solver
        if isinstance(c, str):
            alike = c == wanted or (
                fold
                and c.isascii()
                and wanted.isascii()
                and c.lower() == wanted.lower()
            )
            return s.literal(alike, Kind.BOOL)
        if wanted not in _DIGITS:
            return s.literal(False, Kind.BOOL)
        return s.eq(self._digit(c), s.literal(int(wanted), Kind.INT))

    def fields(self, x: T, sort: Sort, wanted: Sequence[str]) -> list[T]:
        """The fields `wanted` of the date or moment `x`, a day ordinal or
        microseconds from the epoch: the civil date by Hinnant's civil-from-days,
        whose divisions are by constants, the time from the seconds of the day. The
        directives of `FIELDS`, and `f` for the microseconds of the second."""
        s = self.solver

        def k(n: int) -> T:
            return s.literal(n, Kind.INT)

        def div(a: T, n: int) -> T:
            return s.div(a, k(n))

        def times(n: int, a: T) -> T:
            return s.mul(k(n), a)

        match sort:
            case DateSort():
                ordinal, micros = x, k(0)
            case TimestampSort() | TimestampTZSort():
                day = div(x, DAY)
                ordinal = s.add(day, k(_EPOCH_ORDINAL))
                micros = s.sub(x, times(DAY, day))
            case _:
                raise TypeError(f"not a date or a moment: {sort!r}")
        seconds = div(micros, 1_000_000)
        z = s.add(ordinal, k(305))
        era = div(z, 146097)
        doe = s.sub(z, times(146097, era))
        yoe = div(
            s.sub(s.add(s.sub(doe, div(doe, 1460)), div(doe, 36524)), div(doe, 146096)),
            365,
        )
        doy = s.sub(doe, s.sub(s.add(times(365, yoe), div(yoe, 4)), div(yoe, 100)))
        mp = div(s.add(times(5, doy), k(2)), 153)
        day_of_month = s.add(s.sub(doy, div(s.add(times(153, mp), k(2)), 5)), k(1))
        month = s.ite(s.lt(mp, k(10)), s.add(mp, k(3)), s.sub(mp, k(9)))
        year = s.add(s.add(yoe, times(400, era)), s.ite(s.le(month, k(2)), k(1), k(0)))
        before = s.sub(year, k(1))
        january = s.add(
            s.add(
                s.sub(s.add(times(365, before), div(before, 4)), div(before, 100)),
                div(before, 400),
            ),
            k(1),
        )
        fields = {
            "Y": year,
            "m": month,
            "d": day_of_month,
            "j": s.add(s.sub(ordinal, january), k(1)),
            "H": div(seconds, 3600),
            "M": div(s.sub(seconds, times(3600, div(seconds, 3600))), 60),
            "S": s.sub(seconds, times(60, div(seconds, 60))),
            "f": s.sub(micros, times(1_000_000, seconds)),
        }
        return [fields[d] for d in wanted]

    # ---- floats -----------------------------------------------------------------------

    def compare(self, term: Term, left: Term, right: Term) -> Pair[T]:
        """Texts written by fields by their characters (`_characters`); `=` and
        `<>` between an integer's text and a constant or another's by the values
        (`_uncast`); an order on a float with the double's spacing (`_float_order`);
        else the shared encoding's."""
        op = type(term)
        written = self._written_pair(left, right)
        if written is not None:
            (a_null, a), (b_null, b) = written
            s = self.solver
            null = s.or_([a_null, b_null])
            return Pair(null, self._written_order(op, a, b), Kind.BOOL)
        found = _uncast(left, right) if op in (EQ3, NEQ3) else None
        if found is not None:
            return self._uncast_equal(op, *found)
        floats = isinstance(left.sort, FloatSort) or isinstance(right.sort, FloatSort)
        if floats and op in ORDERS:
            return self._float_order(op, left, right)
        return super().compare(term, left, right)

    def _uncast_equal(self, op: type[Term], x: Term, y: Term | None) -> Pair[T]:
        """`=` (`<>` for `NEQ3`) between the values `x` and `y` of `_uncast`; never
        equal when `y` is None."""
        if y is None:
            s = self.solver
            return Pair(
                self.scalar(x).null, s.literal(op is NEQ3, Kind.BOOL), Kind.BOOL
            )
        return super().compare(op(x, y), x, y)

    def _float_order(self, op: type[Term], left: Term, right: Term) -> Pair[T]:
        """The order `op` with a gap the double's spacing at the operands: `a < b` is
        `a + (|a| + |b|)·2⁻⁵² < b`, so that the doubles read back keep the order
        (design/generate.md §7.5)."""
        s = self.solver
        a, b = self.scalar(left), self.scalar(right)
        x, y = unify(s, a, b)
        if op in (GT3, GTE3):
            x, y = y, x
        gap = s.mul(s.add(self._abs(x), self._abs(y)), s.literal(_SPACING, Kind.REAL))
        value = s.lt(s.add(x, gap), y)
        if op in (LTE3, GTE3):
            value = s.or_([value, s.eq(x, y)])
        return Pair(s.or_([a.null, b.null]), value, Kind.BOOL)

    def _abs(self, x: T) -> T:
        s = self.solver
        return s.ite(s.lt(x, s.literal(Fraction(0), Kind.REAL)), s.neg(x), x)

    # ---- text -------------------------------------------------------------------------

    def _text(self, x: T, sort: Sort, text: str) -> T:
        """The date or moment `x` written by the format `text`, as `formatted`: each
        field zero-padded to its width."""
        s = self.solver
        found = iter(self.fields(x, sort, directives(text)))
        parts = []
        for piece in re.split(r"(%.)", text):
            if piece == "%%":
                parts.append(s.literal("%", Kind.STRING))
            elif len(piece) == 2 and piece[0] == "%":
                parts.append(self._padded(next(found), FIELDS[piece[1]]))
            elif piece:
                parts.append(s.literal(piece, Kind.STRING))
        return s.concat(parts) if parts else s.literal("", Kind.STRING)

    def _padded(self, n: T, width: int) -> T:
        """The digits of `n`, at least `0`, with zeros before them up to `width`."""
        s = self.solver
        digits = s.from_int(n)
        found = digits
        for places in range(width - 1, 0, -1):
            below = s.lt(n, s.literal(10**places, Kind.INT))
            zeros = s.literal("0" * (width - places), Kind.STRING)
            found = s.ite(below, s.concat([zeros, digits]), found)
        return found

    def _cast(self, term: Term, p: Pair[T], source: Sort, target: Sort) -> Pair[T]:
        """A cast `_cast_stated` admits, as `eval.py`'s `_cast`: to a bounded decimal,
        the value rounded half away from zero to its scale, and where that has as
        many digits as its precision, a failed `CAST`'s default or a failed
        `TRY_CAST`'s NULL."""
        s = self.solver
        x = p.value
        match target:
            case StringSort(length=n):
                written = self._written(x, source)
                if n is not None:
                    written = s.substring(
                        written, s.literal(0, Kind.INT), s.literal(n, Kind.INT)
                    )
                return Pair(p.null, written, Kind.STRING)
            case IntSort():
                return Pair(p.null, self._half_away(x), Kind.INT)
        real = s.to_real(x) if p.kind is Kind.INT else x
        match target:
            case DecimalSort(precision=int(precision), scale=int(scale)):
                unit = s.literal(Fraction(10**scale), Kind.REAL)
                whole = self._half_away(s.mul(real, unit))
                limit = s.literal(10**precision, Kind.INT)
                fits = s.and_([s.lt(whole, limit), s.lt(s.neg(limit), whole)])
                value = s.div(s.to_real(whole), unit)
                if isinstance(term, TryCast):
                    return Pair(s.or_([p.null, s.not_(fits)]), value, Kind.REAL)
                failing = s.and_([s.not_(p.null), s.not_(fits)])
                failed = self.undefined(term, [x], Kind.REAL, failing)
                return Pair(p.null, s.ite(fits, value, failed), Kind.REAL)
        return Pair(p.null, real, Kind.REAL)

    def _written(self, x: T, sort: Sort) -> T:
        """The canonical text of `x` of `sort`, as `eval.py`'s `_text`."""
        s = self.solver
        match sort:
            case IntSort():
                minus = s.concat([s.literal("-", Kind.STRING), s.from_int(s.neg(x))])
                return s.ite(s.lt(x, s.literal(0, Kind.INT)), minus, s.from_int(x))
            case DateSort():
                return self._text(x, sort, "%Y-%m-%d")
            case TimestampSort():
                return self._moment_text(x, sort)
        raise TypeError(f"no canonical text stated for {sort!r}")

    def _read_moment(self, term: Term, p: Pair[T]) -> Pair[T]:
        """`ReadMoment` of a text: the moment `m`, a variable within the calendar,
        whose text the argument is, `'YYYY-MM-DD HH:MM:SS[.ffffff]'`, or at midnight
        `'YYYY-MM-DD'` too; NULL for any other text. SQLite reads other texts as
        moments too, so the encoding is not exact (§7.5)."""
        s = self.solver
        m = self._moments.get(term)
        if m is None:
            m = self._moments[term] = s.variable(
                f"moment{len(self._moments)}", Kind.INT
            )
            self._domains[term] = _domain(s, m, TIMESTAMP)
        day = s.literal(DAY, Kind.INT)
        midnight = s.eq(s.sub(m, s.mul(day, s.div(m, day))), s.literal(0, Kind.INT))
        written = s.or_(
            [
                s.eq(p.value, self._moment_text(m, TIMESTAMP)),
                s.and_([midnight, s.eq(p.value, self._text(m, TIMESTAMP, _DAY))]),
            ]
        )
        return Pair(s.or_([p.null, s.not_(written)]), m, Kind.INT)

    def _moment_text(self, x: T, sort: Sort) -> T:
        """A timestamp's ISO text with a space, its microseconds only when not zero,
        as `datetime.isoformat(sep=" ")`."""
        s = self.solver
        whole = self._text(x, sort, "%Y-%m-%d %H:%M:%S")
        (micros,) = self.fields(x, sort, ["f"])
        fraction = s.concat([s.literal(".", Kind.STRING), self._padded(micros, 6)])
        zero = s.eq(micros, s.literal(0, Kind.INT))
        return s.ite(zero, whole, s.concat([whole, fraction]))

    def _half_away(self, x: T) -> T:
        """The integer nearest the real `x`, a half away from zero."""
        s = self.solver
        half = s.literal(Fraction(1, 2), Kind.REAL)
        zero = s.literal(Fraction(0), Kind.REAL)
        return s.ite(
            s.le(zero, x),
            s.to_int(s.add(x, half)),
            s.neg(s.to_int(s.add(s.neg(x), half))),
        )

    # ---- substr -----------------------------------------------------------------------

    def _substr(self, p: Pair[T], start: int, length: int | None) -> Pair[T]:
        """SQLite's `substr` at the constant `start`, of the constant `length` or the
        rest, step by step as `strings.substr` with the length of `p` unknown."""
        s = self.solver

        def k(n: int) -> T:
            return s.literal(n, Kind.INT)

        def at_least_zero(a: T) -> T:
            return s.ite(s.lt(a, k(0)), k(0), a)

        size = s.length(p.value)
        count = s.add(size, k(abs(start) + 1)) if length is None else k(abs(length))
        if start < 0:
            first = s.add(k(start), size)
            negative = s.lt(first, k(0))
            count = s.ite(negative, at_least_zero(s.add(count, first)), count)
            first = s.ite(negative, k(0), first)
        elif start > 0:
            first = k(start - 1)
        else:
            first = k(0)
            count = s.ite(s.lt(k(0), count), s.sub(count, k(1)), count)
        if length is not None and length < 0:
            first = s.sub(first, count)
            negative = s.lt(first, k(0))
            count = s.ite(negative, s.add(count, first), count)
            first = s.ite(negative, k(0), first)
        rest = at_least_zero(s.sub(size, first))
        count = s.ite(s.lt(count, rest), count, rest)
        return Pair(p.null, s.substring(p.value, first, count), Kind.STRING)


_EPOCH_ORDINAL = EPOCH.toordinal()
_DAY = "%Y-%m-%d"
_MOMENT = "%Y-%m-%d %H:%M:%S"
_DIGITS = "0123456789"


@dataclass(frozen=True, slots=True, eq=False)
class _Field(Generic[T]):
    """A field of a written text, zero-padded to `width` digits."""

    value: T
    width: int


# A character of a text written by fields: a literal one, or the digit of a field at
# a place, counted from the right from `0` (design/generate.md §7.5).
_Char = str | tuple[_Field[T], int]
# A written text: its NULL part, and its layouts, each a condition and its
# characters; exactly one layout holds.
_Layout = tuple[T, list[_Char[T]]]
_Written = tuple[T, list[_Layout[T]]]


def _digits(field: _Field[T]) -> list[_Char[T]]:
    """The characters of `field`: its digits, the most significant first."""
    return [(field, place) for place in range(field.width - 1, -1, -1)]


def _field_at(chars: list[_Char[T]], k: int) -> _Field[T] | None:
    """The field whose digits all lie at `k` onwards in `chars`, in order; None when
    none begins at `k`."""
    c = chars[k]
    if isinstance(c, str):
        return None
    field, place = c
    if place != field.width - 1 or k + field.width > len(chars):
        return None
    if any(chars[k + i] != d for i, d in enumerate(_digits(field))):
        return None
    return field


def _aligned(
    a: list[_Char[T]], b: list[_Char[T]], k: int, n: int
) -> tuple[int | T, int | T, int] | None:
    """The numbers `a` and `b` hold at `k`, and their width, when one holds a whole
    field there and the other a field of its width or as many digits of a constant,
    within the first `n` characters: padded to one width, they order as their texts
    do. None otherwise."""
    for side, other, flipped in ((a, b, False), (b, a, True)):
        field = _field_at(side, k)
        if field is None or k + field.width > n:
            continue
        width = field.width
        facing = _field_at(other, k)
        if facing is not None and facing.width == width:
            value: int | T = facing.value
        else:
            run = other[k : k + width]
            if not all(isinstance(c, str) and c in _DIGITS for c in run):
                continue
            value = int("".join(c for c in run if isinstance(c, str)))
        return (value, field.value, width) if flipped else (field.value, value, width)
    return None


def _uncast(left: Term, right: Term) -> tuple[Term, Term | None] | None:
    """The values whose equality is that of the texts `left` and `right`: a cast of an
    integer to unbounded text against a constant, the integer the constant spells,
    or against a cast of an integer, its argument. The canonical text is injective,
    so this is exact and needs no string theory. None when neither applies;
    `(x, None)` when the constant is the text of no integer (design/generate.md §7.5)."""
    for side, other in ((left, right), (right, left)):
        match side:
            case (
                Cast(arg=x, sort=StringSort(length=None))
                | TryCast(arg=x, sort=StringSort(length=None))
            ) if isinstance(x.sort, IntSort):
                match other:
                    case Const(value=str(c)):
                        value = read(c, x.sort)
                        if value is None or operation(side, (value,), None) != c:
                            return x, None
                        return x, Const(value, x.sort)
                    case (
                        Cast(arg=y, sort=StringSort(length=None))
                        | TryCast(arg=y, sort=StringSort(length=None))
                    ) if y.sort == x.sort:
                        return x, y
    return None


# ---- domains -----------------------------------------------------------------------


def decoded(literal: Literal, sort: ScalarSort) -> ConstValue | None:
    """The value of `sort` that the solver's `literal` stands for, the inverse of the
    shared encoding of values: days as a date, microseconds as a time or a
    timestamp. None when no value of `sort` is that literal: a string longer than the sort allows, a number
    beyond a decimal's precision or the doubles, a moment outside the calendar."""
    match sort, literal:
        case BoolSort(), bool():
            return literal
        case IntSort(), int():
            return literal
        case DecimalSort(), int() | Fraction():
            return fitted(Fraction(literal), sort)
        case FloatSort(), int() | Fraction():
            return fitted(float(literal), sort)
        case StringSort(length=n), str():
            return literal if n is None or len(literal) <= n else None
        case DateSort(), int():
            return date.fromordinal(literal) if 1 <= literal <= _LAST_DAY else None
        case TimeSort(), int():
            return (
                (datetime.min + timedelta(microseconds=literal)).time()
                if 0 <= literal < DAY
                else None
            )
        case TimestampSort(), int():
            return (
                EPOCH + timedelta(microseconds=literal)
                if _FIRST <= literal <= _LAST
                else None
            )
        case TimestampTZSort(), int():
            moment = EPOCH.replace(tzinfo=UTC)
            return (
                moment + timedelta(microseconds=literal)
                if _FIRST <= literal <= _LAST
                else None
            )
    raise TypeError(f"not a literal of {sort!r}: {literal!r}")


_LAST_DAY = date.max.toordinal()


def _domain(s: Solver[T], value: T, sort: ScalarSort) -> list[T]:
    """The limits `decoded` puts on a literal of `sort`, on `value`."""

    def within(low: Literal, high: Literal, k: Kind) -> list[T]:
        return [s.le(s.literal(low, k), value), s.le(value, s.literal(high, k))]

    match sort:
        case StringSort(length=int(n)):
            return [s.le(s.length(value), s.literal(n, Kind.INT))]
        case FloatSort():
            return within(-_FLOAT_MAX, _FLOAT_MAX, Kind.REAL)
        case DecimalSort(precision=int(p), scale=int(scale)):
            bound = Fraction(10**p, 10**scale)
            return [
                s.lt(s.literal(-bound, Kind.REAL), value),
                s.lt(value, s.literal(bound, Kind.REAL)),
            ]
        case DateSort():
            return within(1, _LAST_DAY, Kind.INT)
        case TimeSort():
            return within(0, DAY - 1, Kind.INT)
        case TimestampSort() | TimestampTZSort():
            return within(_FIRST, _LAST, Kind.INT)
    return []


# The largest finite double: a float beyond it reads back as no value.
_FLOAT_MAX = Fraction(sys.float_info.max)

# The first and last microseconds of the calendar, from the epoch.
_FIRST = (datetime.min - EPOCH) // MICROSECOND
_LAST = (datetime.max - EPOCH) // MICROSECOND


@per_term
def _moments(term: Term) -> frozenset[Term]:
    """The `ReadMoment`s inside `term`, each a variable of the encoding (§7.5)."""
    found = frozenset().union(*map(_moments, term.children))
    return found | {term} if isinstance(term, ReadMoment) else found
