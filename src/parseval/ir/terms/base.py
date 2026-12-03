"""The `Term` base class and shared sort-checking helpers (design/uexpr.md §1)."""

from __future__ import annotations

import functools
import weakref
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any, Generic, Self, TypeVar, cast, overload

from parseval.ir.sorts import FnSort, Sort, TupleSort, U, is_value_sort


class SortError(TypeError):
    """A term was built from children of the wrong sort."""


# The live terms, by class and field values (design/normalize.md §5).
_INTERNED: weakref.WeakValueDictionary[tuple[object, ...], Term] = (
    weakref.WeakValueDictionary()
)


class _Interned(type):
    """Building a term equal to a live one returns that one. A constructor stores its
    arguments as they are, so a term given every field by position is looked up
    before it is built: a live one is returned unbuilt and unchecked again."""

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        if not kwargs and len(args) == len(cls.__match_args__):  # type: ignore[attr-defined]
            key = (cls, *(_value_key(value) for value in args))
            found = _INTERNED.get(key)
            if found is not None:
                return found
        term = super().__call__(*args, **kwargs)
        key = (cls, *(_value_key(value) for value in _field_values(term)))
        return _INTERNED.setdefault(key, term)


def _value_key(value: object) -> object:
    """A field value as a key: a term is interned, so it is its own key; any other
    value is keyed with its type, so `1` and `True` differ."""
    if isinstance(value, Term):
        return value
    if isinstance(value, tuple):
        return tuple(_value_key(item) for item in value)
    return type(value), value


class Term(metaclass=_Interned):
    """Base class of every IR node; never instantiated itself.

    Subclasses are frozen, slotted dataclasses declared with `eq=False`. Terms are
    interned: equal terms are one object, so `==` is identity (design/normalize.md
    §5). The hash, the children and a computed sort (`computed_sort`) are computed
    once and kept in slots, so looking a term up, walking it or checking the sorts
    of a parent does not recompute them; so are the values `per_term` and `memo`
    keep, which go with their term. Constructors check sorts and never simplify.
    """

    __slots__ = ("__weakref__", "_children", "_hash", "_memo", "_sort")
    _children: tuple[Term, ...] | None
    _hash: int | None
    _memo: dict[object, object] | None
    _sort: Sort | None

    def __new__(cls, *args: Any, **kwargs: Any) -> Self:
        term = super().__new__(cls)
        for slot in Term.__slots__[1:]:
            object.__setattr__(term, slot, None)
        return term

    def __hash__(self) -> int:
        if self._hash is None:
            object.__setattr__(self, "_hash", hash((type(self), *_field_values(self))))
        return self._hash  # type: ignore[return-value]

    if TYPE_CHECKING:
        # Declared for type checkers only: a runtime property here would become the
        # default value of subclass dataclass fields named `sort`.
        @property
        def sort(self) -> Sort: ...

    def __str__(self) -> str:
        from parseval.ir.printer import show

        return show(self)

    @property
    def children(self) -> tuple[Term, ...]:
        """Direct subterms, in field order (tuples of terms are flattened)."""
        if self._children is None:
            children = tuple(
                term
                for name in _field_names(self)
                for term in _terms_in(getattr(self, name))
            )
            object.__setattr__(self, "_children", children)
        return self._children  # type: ignore[return-value]

    def rebuild(self, children: Sequence[Term]) -> Self:
        """The same node with its children replaced, in `children` order."""
        old = self.children
        if len(children) != len(old):
            raise ValueError(
                f"{type(self).__name__}.rebuild: expected {len(old)} children, got {len(children)}"
            )
        if all(new is before for new, before in zip(children, old)):
            return self
        it = iter(children)
        return type(self)(
            **{
                name: _replace_terms(getattr(self, name), it)
                for name in _field_names(self)
            }
        )


def shape(term: Term) -> tuple[object, ...]:
    """`term`'s class and field values, each subterm replaced by `None`: equal for two
    terms that differ only in their children (design/uexpr.md §1)."""
    return (type(term), *(_value_key(_without_terms(v)) for v in _field_values(term)))


def _without_terms(value: object) -> object:
    if isinstance(value, Term):
        return None
    if isinstance(value, tuple):
        return tuple(_without_terms(item) for item in value)
    return value


_S = TypeVar("_S", bound=Sort)
_V = TypeVar("_V")
_MISSING: Any = object()


def memo(term: Term, key: object, compute: Callable[[], _V]) -> _V:
    """The value `compute` gives for `term` and `key`, computed once per live term:
    terms are interned, and the value is kept on its term and goes with it. `key`
    names the computation and the arguments besides `term` it depends on."""
    found = term._memo
    if found is None:
        found = {}
        object.__setattr__(term, "_memo", found)
    value = found.get(key, _MISSING)
    if value is _MISSING:
        value = found[key] = compute()
    return cast(_V, value)


def per_term(compute: Callable[[Term], _V]) -> Callable[[Term], _V]:
    """`compute`, computed once per live term (`memo`)."""

    @functools.wraps(compute)
    def cached(term: Term) -> _V:
        # The hit, the common case, without building a closure.
        found = term._memo
        if found is not None:
            value = found.get(compute, _MISSING)
            if value is not _MISSING:
                return cast(_V, value)
        return memo(term, compute, lambda: compute(term))

    return cached


class computed_sort(Generic[_S]):
    """The sort of a term class that computes it from its fields: computed once per
    term, which is interned, and kept in a slot."""

    def __init__(self, compute: Callable[[Any], _S]) -> None:
        self.compute = compute

    @overload
    def __get__(self, term: None, owner: type) -> Self: ...
    @overload
    def __get__(self, term: Term, owner: type) -> _S: ...
    def __get__(self, term: Term | None, owner: type) -> _S | Self:
        if term is None:
            return self
        if term._sort is None:
            object.__setattr__(term, "_sort", self.compute(term))
        return term._sort  # type: ignore[return-value]


def _field_names(term: Term) -> tuple[str, ...]:
    # The dataclass decorator stores the field names of each class here.
    return type(term).__match_args__  # type: ignore[attr-defined, no-any-return]


def _field_values(term: Term) -> tuple[object, ...]:
    return tuple(getattr(term, name) for name in _field_names(term))


def _terms_in(value: object) -> Iterator[Term]:
    if isinstance(value, Term):
        yield value
    elif isinstance(value, tuple):
        for item in value:
            yield from _terms_in(item)


def _replace_terms(value: object, it: Iterator[Term]) -> object:
    if isinstance(value, Term):
        return next(it)
    if isinstance(value, tuple):
        return tuple(_replace_terms(item, it) for item in value)
    return value


def expect_sort(
    owner: Term, role: str, term: Term, expected: Sort | type[Sort]
) -> Sort:
    """Check that `term`'s sort equals (or is an instance of) `expected`."""
    sort = term.sort
    ok = isinstance(sort, expected) if isinstance(expected, type) else sort == expected
    if not ok:
        name = expected.__name__ if isinstance(expected, type) else repr(expected)
        raise SortError(
            f"{type(owner).__name__}: {role} must have sort {name}, got {sort!r}"
        )
    return sort


def expect_value_sort(owner: Term, role: str, sort: Sort) -> None:
    if not is_value_sort(sort):
        raise SortError(
            f"{type(owner).__name__}: {role} must be a scalar or tuple sort, got {sort!r}"
        )


def expect_bag(owner: Term, role: str, term: Term) -> Sort:
    """Check that `term` is a bag `FnSort(T, U)`; return its element sort `T`."""
    sort = term.sort
    if not isinstance(sort, FnSort) or sort.result != U:
        raise SortError(
            f"{type(owner).__name__}: {role} must be a bag (T -> U), got {sort!r}"
        )
    return sort.param


def expect_tuple_bag(owner: Term, role: str, term: Term) -> TupleSort:
    element = expect_bag(owner, role, term)
    if not isinstance(element, TupleSort):
        raise SortError(
            f"{type(owner).__name__}: {role} must be a bag of tuples, got element sort {element!r}"
        )
    return element


def expect_nary(owner: Term, args: tuple[Term, ...], expected: Sort) -> None:
    if len(args) < 2:
        raise ValueError(
            f"{type(owner).__name__}: needs at least 2 args, got {len(args)}"
        )
    for i, arg in enumerate(args):
        expect_sort(owner, f"args[{i}]", arg, expected)


def expect_nonempty(owner: Term, role: str, items: tuple[object, ...]) -> None:
    if not items:
        raise ValueError(f"{type(owner).__name__}: {role} must be non-empty")


def expect_index(owner: Term, role: str, value: int, lower: int, upper: int) -> None:
    """Check `lower <= value <= upper`."""
    if not lower <= value <= upper:
        raise ValueError(
            f"{type(owner).__name__}: {role} must be in [{lower}, {upper}], got {value}"
        )
