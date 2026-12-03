"""Tables and schemas (design/uexpr.md §5.8): columns, keys, foreign keys and
checks, what makes them invalid, and `check_tables` on the terms that read them."""

from fractions import Fraction

import pytest
from examples import EXAMPLES, R, S
from rst import EXAMPLE_SCHEMA

from parseval.ir.sorts import DECIMAL, INT, STRING, DecimalSort, TupleSort
from parseval.ir.specs import (
    Column,
    ForeignKey,
    Schema,
    SchemaError,
    Table,
    check_tables,
)
from parseval.ir.terms import (
    GT3,
    Attr,
    BVar,
    Const,
    Exists,
    Indicator,
    Lam,
    Rel,
    Sigma,
    SortError,
    UMul,
)

MONEY = DecimalSort(10, 2)
ACCOUNT = TupleSort((INT, STRING, MONEY))


def positive_balance() -> Lam:
    return Lam(ACCOUNT, GT3(Attr(BVar(0, ACCOUNT), 2), Const(Fraction(0), MONEY)))


def accounts(**changes: object) -> Table:
    fields: dict[str, object] = {
        "name": ("account",),
        "columns": (
            Column("id", INT),
            Column("owner", STRING),
            Column("balance", MONEY),
        ),
        "primary_key": ("id",),
        "unique": (("owner",),),
        "checks": (positive_balance(),),
    }
    fields.update(changes)
    return Table(**fields)  # type: ignore[arg-type]


def transfers() -> Table:
    return Table(
        ("transfer",),
        (Column("id", INT), Column("source", INT), Column("amount", MONEY)),
        primary_key=("id",),
        foreign_keys=(ForeignKey(("source",), ("account",), ("id",)),),
    )


def test_a_table_knows_its_columns_and_keys_and_a_primary_key_is_not_null() -> None:
    table = accounts()
    assert table.row_sort == ACCOUNT
    assert table.index("balance") == 2
    assert table.column("owner") == Column("owner", STRING)
    assert table.keys == (("id",), ("owner",))
    # Primary key columns are NOT NULL.
    assert table.column("id").nullable is False
    assert table.column("owner").nullable is True
    with pytest.raises(KeyError):
        table.index("missing")
    assert Table(("log",), (Column("line", STRING),)).keys == ()


@pytest.mark.parametrize(
    "changes",
    [
        {"columns": ()},
        {"columns": (Column("id", INT), Column("id", STRING))},
        {"primary_key": ("missing",)},
        {"primary_key": ("id", "id")},
        {"unique": ((),)},
        {"foreign_keys": (ForeignKey(("missing",), ("other",), ("id",)),)},
        {
            "checks": (
                Lam(ACCOUNT, Exists(Lam(ACCOUNT, Rel(("account",), BVar(0, ACCOUNT))))),
            )
        },
    ],
)
def test_a_table_with_invalid_columns_keys_or_checks_is_rejected(
    changes: dict[str, object],
) -> None:
    with pytest.raises(SchemaError):
        accounts(**changes)


def test_check_must_be_a_predicate_over_rows() -> None:
    with pytest.raises(SchemaError):
        accounts(checks=(Lam(INT, GT3(BVar(0, INT), Const(0, INT))),))
    with pytest.raises(SchemaError):
        accounts(checks=(Lam(ACCOUNT, Attr(BVar(0, ACCOUNT), 0)),))
    # A dangling variable breaks the IR's scoping, which no DDL can write.
    with pytest.raises(ValueError):
        accounts(checks=(Lam(ACCOUNT, GT3(BVar(1, INT), Const(0, INT))),))


def test_a_foreign_key_has_as_many_columns_as_it_references() -> None:
    with pytest.raises(SchemaError):
        ForeignKey(("a", "b"), ("t",), ("a",))
    with pytest.raises(SchemaError):
        ForeignKey((), ("t",), ())


def test_a_schema_finds_its_tables_by_name_and_rejects_a_repeated_one() -> None:
    schema = Schema((accounts(), transfers()))
    assert schema.table(("transfer",)).foreign_keys[0].table == ("account",)
    with pytest.raises(KeyError):
        schema.table(("missing",))
    with pytest.raises(SchemaError):
        Schema((accounts(), accounts()))


def test_a_foreign_key_references_columns_of_an_existing_table() -> None:
    """Into a key it is a reference, into other columns an inclusion dependency."""
    inclusion = Table(
        ("transfer",),
        (Column("id", INT), Column("balance", MONEY)),
        foreign_keys=(ForeignKey(("balance",), ("account",), ("balance",)),),
    )
    assert Schema((accounts(), inclusion)).table(("transfer",)) == inclusion
    with pytest.raises(SchemaError):
        Schema((transfers(),))


def test_foreign_key_sorts_must_match() -> None:
    bad = Table(
        ("transfer",),
        (Column("source", STRING),),
        foreign_keys=(ForeignKey(("source",), ("account",), ("id",)),),
    )
    with pytest.raises(SchemaError):
        Schema((accounts(), bad))
    decimal_ref = Table(
        ("fee",),
        (Column("owner", STRING), Column("amount", DECIMAL)),
        foreign_keys=(ForeignKey(("owner",), ("account",), ("owner",)),),
    )
    Schema((accounts(), decimal_ref))


def test_every_example_reads_its_tables_at_their_row_sorts() -> None:
    assert EXAMPLE_SCHEMA.table(("r",)).row_sort == R
    assert EXAMPLE_SCHEMA.table(("s",)).row_sort == S
    for term, _ in EXAMPLES.values():
        check_tables(term, EXAMPLE_SCHEMA)


def test_check_tables_rejects_a_wrong_row_sort_and_an_unknown_table() -> None:
    schema = Schema((accounts(),))
    wrong_row = Sigma(
        Lam(TupleSort((INT,)), Rel(("account",), BVar(0, TupleSort((INT,)))))
    )
    with pytest.raises(SortError):
        check_tables(wrong_row, schema)
    unknown = Sigma(
        Lam(
            ACCOUNT,
            UMul(
                (Rel(("other",), BVar(0, ACCOUNT)), Indicator(positive_balance().body))
            ),
        )
    )
    with pytest.raises(KeyError):
        check_tables(unknown, schema)
