"""Unicode printer for IR terms (design/uexpr.md §3), in the notation of design/uexpr.md
§4: on one line (`show`), or wrapped to a width (`pretty`)."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from parseval.ir.sorts import (
    BoolSort,
    DateSort,
    DecimalSort,
    FloatSort,
    IntSort,
    StringSort,
    TimeSort,
    TimestampSort,
    TimestampTZSort,
)
from parseval.ir.structure import shared_bags
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    LTE3,
    NEQ3,
    Add,
    Aggregate,
    And3,
    App,
    Asc,
    At,
    Attr,
    Avg,
    BVar,
    Case,
    Cast,
    Const,
    Count,
    DateAdd,
    DateDiff,
    DateTrunc,
    Desc,
    Div,
    Exists,
    Extract,
    Format,
    FVar,
    Indicator,
    IsNull,
    Lam,
    Like,
    Limit,
    Max,
    Min,
    Mod,
    Mul,
    Nat,
    Neg,
    Not3,
    Now,
    Null,
    NullSafeEQ,
    NumericPrefix,
    Or3,
    OrderBy,
    ReadMoment,
    Rel,
    Round,
    Scalar,
    Sigma,
    SortKey,
    Squash,
    Sub,
    Substr,
    Sum,
    Term,
    TieBreak,
    Trunc,
    TryCast,
    Tuple,
    UAdd,
    UMin,
    UMonus,
    UMul,
    UninterpretedFunc,
    UNot,
)
from parseval.ir.values import written

# Precedence levels, loosest first. A child printed below its required level is
# parenthesized.
_BINDER, _OR, _AND, _NOT, _CMP, _ADD, _MUL, _NEG, _ATOM = range(9)

_BINARY: dict[type[Term], tuple[str, int]] = {
    Add: ("+", _ADD),
    Sub: ("-", _ADD),
    UMonus: ("∸", _ADD),
    Mul: ("*", _MUL),
    Div: ("/", _MUL),
    Mod: ("%", _MUL),
    EQ3: ("=", _CMP),
    NEQ3: ("<>", _CMP),
    LT3: ("<", _CMP),
    LTE3: ("<=", _CMP),
    GT3: (">", _CMP),
    GTE3: (">=", _CMP),
    NullSafeEQ: ("≡", _CMP),
    TieBreak: ("≺τ", _CMP),
}
_NARY: dict[type[Term], tuple[str, int]] = {
    And3: ("AND", _AND),
    Or3: ("OR", _OR),
    UAdd: ("+", _ADD),
    UMul: ("·", _MUL),
}
_AGGREGATES: dict[type[Aggregate], str] = {
    Count: "COUNT",
    Sum: "SUM",
    Avg: "AVG",
    Min: "MIN",
    Max: "MAX",
}
_DIRECTIONS: dict[type[SortKey], str] = {Asc: "ASC", Desc: "DESC"}
_CASTS: dict[type[Term], str] = {Cast: "CAST", TryCast: "TRY_CAST"}


def show(term: Term) -> str:
    """Render `term` in the notation of design/uexpr.md, on one line."""
    return _render(_Printer({}).show(term, 0)[0], None)


def pretty(term: Term, width: int = 88) -> str:
    """Render `term` like `show`, breaking what does not fit in `width` columns over
    indented lines. A closed bag the term refers to from two or more places, such as
    a SELECT's FROM/WHERE stage, is printed once, as a definition `B1 = …` before the
    term, and by its name elsewhere; each definition numbers its own variables from
    `x0`."""
    shared = shared_bags(term)
    names = {node: f"B{i}" for i, node in enumerate(shared, 1)}
    parts = []
    for node in shared:
        name = names[node]
        doc = _Printer({k: v for k, v in names.items() if v != name}).show(node, 0)[0]
        parts.append(_render((f"{name} = ", _Nest(2, doc)), width))
    parts.append(_render(_Printer(names).show(term, 0)[0], width))
    return "\n\n".join(parts)


# ---- documents ----------------------------------------------------------------------
# `_Printer.show` builds a document (Wadler's pretty printer): text, line breaks that are a
# space or nothing when their group fits on one line, indentation, and groups.


@dataclass(frozen=True, slots=True)
class _Line:
    """A line break, or `flat` when its group fits on the line."""

    flat: str = " "


@dataclass(frozen=True, slots=True)
class _Nest:
    """`doc`, with its line breaks indented by `indent` more columns."""

    indent: int
    doc: _Doc


@dataclass(frozen=True, slots=True)
class _Group:
    """`doc`, on one line when it fits, else with all its own line breaks."""

    doc: _Doc


_Doc = str | _Line | _Nest | _Group | tuple["_Doc", ...]


def _width(doc: _Doc, limit: float) -> float:
    """The width of `doc` on one line, or more than `limit` once it is exceeded."""
    total = 0.0
    stack = [doc]
    while stack and total <= limit:
        item = stack.pop()
        if isinstance(item, str):
            total += len(item)
        elif isinstance(item, _Line):
            total += len(item.flat)
        elif isinstance(item, (_Nest, _Group)):
            stack.append(item.doc)
        else:
            stack.extend(reversed(item))
    return total


def _render(doc: _Doc, width: int | None) -> str:
    limit = float("inf") if width is None else width
    out: list[str] = []
    column = 0
    stack: list[tuple[int, bool, _Doc]] = [(0, width is None, doc)]
    while stack:
        indent, flat, item = stack.pop()
        if isinstance(item, str):
            out.append(item)
            column += len(item)
        elif isinstance(item, _Line):
            if flat:
                out.append(item.flat)
                column += len(item.flat)
            else:
                out.append("\n" + " " * indent)
                column = indent
        elif isinstance(item, _Nest):
            stack.append((indent + item.indent, flat, item.doc))
        elif isinstance(item, _Group):
            fits = flat or _width(item.doc, limit - column) <= limit - column
            stack.append((indent, fits, item.doc))
        else:
            stack.extend((indent, flat, part) for part in reversed(item))
    return "".join(out)


def _call(name: str, args: list[_Doc], separator: str = ",") -> _Doc:
    """`name(a, b)`; when it does not fit, the arguments fill the lines, each one
    starting a new indented line only if it does not fit on the current one."""
    parts: list[_Doc] = []
    for i, arg in enumerate(args):
        parts.append((separator, _Group((_Line(), arg))) if i else arg)
    return (name, "(", _Nest(2, tuple(parts)), ")")


def _bracket(open_: str, doc: _Doc, close: str) -> _Doc:
    """`doc` between brackets, which hug it when it breaks."""
    return (open_, _Nest(len(open_), doc), close)


# ---- terms ----------------------------------------------------------------------------


@dataclass(frozen=True)
class _Printer:
    """Prints terms as documents; a term in `names` (by identity) prints as its
    name."""

    names: dict[Term, str]

    def at(self, term: Term, depth: int, level: int) -> _Doc:
        """`term` printed at a position requiring at least `level`."""
        doc, own = self.show(term, depth)
        return doc if own >= level else _bracket("(", doc, ")")

    def args(self, depth: int, *terms: Term) -> list[_Doc]:
        return [self.show(term, depth)[0] for term in terms]

    def show(self, term: Term, depth: int) -> tuple[_Doc, int]:
        """`term` and its precedence level; `depth` counts the enclosing `Lam`s."""
        name = self.names.get(term)
        if name is not None:
            return name, _ATOM
        kind = type(term)
        if kind in _BINARY:
            symbol, level = _BINARY[kind]
            left, right = term.children
            # Comparisons don't associate; arithmetic associates to the left.
            left_level = level + 1 if level == _CMP else level
            right_doc = self.at(right, depth, level + 1)
            return (self.at(left, depth, left_level), f" {symbol} ", right_doc), level
        if kind in _NARY:
            symbol, level = _NARY[kind]
            parts: list[_Doc] = []
            for i, arg in enumerate(term.children):
                if i:
                    parts.extend((_Line(), symbol, " "))
                parts.append(self.at(arg, depth, level + 1))
            return _Group(tuple(parts)), level
        match term:
            case Aggregate(bag=bag):
                return _call(_AGGREGATES[type(term)], self.args(depth, bag)), _ATOM
            case BVar(index=index):
                level = depth - 1 - index
                return (f"x{level}" if level >= 0 else f"${-1 - level}"), _ATOM
            case FVar(name=name):
                return name, _ATOM
            case Lam() | Sigma(bag=Lam()):
                return self.binder(term, depth), _BINDER
            case Sigma(bag=bag):
                return _call("Σ", self.args(depth, bag)), _ATOM
            case App(fn=fn, arg=arg):
                return (
                    self.at(fn, depth, _ATOM),
                    _call("", self.args(depth, arg)),
                ), _ATOM
            case Const():
                return _literal(term), _ATOM
            case Null():
                return "NULL", _ATOM
            case Tuple(items=items):
                return _call("", self.args(depth, *items)), _ATOM
            case Attr(row=row, index=index):
                return (self.at(row, depth, _ATOM), f".{index}"), _ATOM
            case UninterpretedFunc(name=name, args=args, options=options):
                settings = ", ".join(f"{key}={value}" for key, value in options)
                label = f"{name}[{settings}]" if options else name
                return _call(label, self.args(depth, *args)), _ATOM
            case Case(branches=branches, default=default):
                whens: list[_Doc] = []
                for cond, value in branches:
                    when = (
                        "WHEN ",
                        self.show(cond, depth)[0],
                        " THEN ",
                        self.show(value, depth)[0],
                    )
                    whens.extend((_Line(), _Group(when)))
                rest = (_Line(), "ELSE ", self.show(default, depth)[0])
                return _Group(
                    ("CASE", _Nest(2, (*whens, *rest)), _Line(), "END")
                ), _ATOM
            case Scalar(bag=bag):
                return _call("SCALAR", self.args(depth, bag)), _ATOM
            case At(map=found, key=key):
                label = f"AT[{len(found.entries)} entries, default {found.default!r}]"
                return _call(label, self.args(depth, key)), _ATOM
            case Cast(arg=arg, sort=sort) | TryCast(arg=arg, sort=sort):
                return _call(
                    _CASTS[type(term)], [(self.show(arg, depth)[0], f" AS {sort!r}")]
                ), _ATOM
            case Neg(arg=arg):
                return ("-", self.at(arg, depth, _NEG)), _NEG
            case Round(arg=arg, digits=digits):
                return _call("ROUND", self.args(depth, arg, digits)), _ATOM
            case Trunc(arg=arg, digits=digits):
                return _call("TRUNC", self.args(depth, arg, digits)), _ATOM
            case Not3(arg=arg):
                return ("NOT ", self.at(arg, depth, _NOT)), _NOT
            case IsNull(arg=arg):
                return (self.at(arg, depth, _CMP + 1), " IS NULL"), _CMP
            case Exists(bag=bag):
                return _call("EXISTS", self.args(depth, bag)), _ATOM
            case Nat(value=value):
                return str(value), _ATOM
            case Squash(arg=arg):
                return _bracket("‖", self.show(arg, depth)[0], "‖"), _ATOM
            case UNot(arg=arg):
                return _call("not", self.args(depth, arg)), _ATOM
            case UMin(left=left, right=right):
                return _call("min", self.args(depth, left, right)), _ATOM
            case Indicator(cond=cond):
                return _bracket("[", self.show(cond, depth)[0], "]"), _ATOM
            case Rel(table=table, arg=arg):
                return _call(".".join(table), self.args(depth, arg)), _ATOM
            case SortKey(key=key, nulls_first=nulls_first):
                nulls = "FIRST" if nulls_first else "LAST"
                return (
                    self.at(key, depth, _ATOM),
                    f" {_DIRECTIONS[type(term)]} NULLS {nulls}",
                ), _ATOM
            case OrderBy(bag=bag, keys=keys, visible=visible):
                parts = [
                    self.show(bag, depth)[0],
                    _join(self.args(depth, *keys)),
                    f"visible {visible}",
                ]
                return _call("ORDER BY", parts, ";"), _ATOM
            case Limit(bag=bag, count=count, offset=offset):
                return _call("LIMIT", self.args(depth, bag, count, offset)), _ATOM
            case DateAdd(arg=arg, amount=amount, unit=unit):
                return _call(
                    "DATEADD", [*self.args(depth, arg, amount), unit.name]
                ), _ATOM
            case DateDiff(left=left, right=right, unit=unit):
                return _call(
                    "DATEDIFF", [*self.args(depth, left, right), unit.name]
                ), _ATOM
            case DateTrunc(arg=arg, unit=unit):
                return _call("DATE_TRUNC", [unit.name, *self.args(depth, arg)]), _ATOM
            case Like(arg=arg, pattern=pattern, fold=fold):
                keyword = " ILIKE " if fold else " LIKE "
                return (
                    self.at(arg, depth, _CMP + 1),
                    keyword,
                    self.at(pattern, depth, _CMP + 1),
                ), _CMP
            case Substr(arg=arg, start=start, length=length):
                operands = (arg, start) if length is None else (arg, start, length)
                return _call("SUBSTR", self.args(depth, *operands)), _ATOM
            case Format(arg=arg, format=text):
                return _call("FORMAT", [repr(text), *self.args(depth, arg)]), _ATOM
            case NumericPrefix(arg=arg, sort=sort):
                return _call(
                    "NUMERIC_PREFIX", [(self.show(arg, depth)[0], f" AS {sort!r}")]
                ), _ATOM
            case ReadMoment(arg=arg):
                return _call("READ_MOMENT", self.args(depth, arg)), _ATOM
            case Extract(arg=arg, part=part):
                return _call(
                    "EXTRACT", [(f"{part.name} FROM ", self.show(arg, depth)[0])]
                ), _ATOM
            case Now():
                return "NOW()", _ATOM
        raise TypeError(f"show: no notation for {kind.__name__}")

    def binder(self, term: Term, depth: int) -> _Doc:
        """`λx0. Σx1. body`: the heads of directly nested binders on one line, then the
        body, on an indented line when it does not fit."""
        heads: list[str] = []
        while True:
            match term:
                case Lam(body=body):
                    heads.append(f"λx{depth}.")
                case Sigma(bag=Lam(body=body)):
                    heads.append(f"Σx{depth}.")
                case _:
                    break
            term, depth = body, depth + 1
        return _Group((" ".join(heads), _Nest(2, (_Line(), self.show(term, depth)[0]))))


def _join(docs: list[_Doc]) -> _Doc:
    """`a, b`, breaking after the commas."""
    parts: list[_Doc] = []
    for i, doc in enumerate(docs):
        if i:
            parts.extend((",", _Line()))
        parts.append(doc)
    return _Group(tuple(parts))


def _literal(const: Const) -> str:
    value, sort = const.value, const.sort
    match sort:
        case BoolSort():
            return "TRUE" if value else "FALSE"
        case DecimalSort():
            assert isinstance(value, Fraction)
            digits = written(value)
            return (
                f"{value.numerator}/{value.denominator}" if digits is None else digits
            )
        case DateSort():
            return f"DATE '{written(value)}'"
        case TimeSort():
            return f"TIME '{written(value)}'"
        case TimestampSort() | TimestampTZSort():
            return f"{repr(sort).upper()} '{written(value)}'"
        case StringSort():
            assert isinstance(value, str)
            escaped = value.replace("'", "''")
            return f"'{escaped}'"
        case IntSort() | FloatSort():
            return repr(value)
    raise TypeError(f"not a literal sort: {sort!r}")
