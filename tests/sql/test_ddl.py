"""`read_schema` (design/uexpr.md §5.8, §9: `ddl.py`): tables, keys, foreign keys and
checks from DDL in each of its forms, names in the default schema,
function signatures, and what is invalid or unsupported."""

from fractions import Fraction

import pytest

from parseval.ir.sorts import (
    DECIMAL,
    FLOAT,
    INT,
    STRING,
    DecimalSort,
    StringSort,
    TupleSort,
)
from parseval.ir.specs import Column, ForeignKey, Function, Schema, SchemaError, Table
from parseval.ir.terms import (
    EQ3,
    GT3,
    GTE3,
    LT3,
    Attr,
    BVar,
    Case,
    Cast,
    Const,
    Div,
    Lam,
    Mul,
    Neg,
    Null,
    NullSafeEQ,
    Or3,
    Term,
    Trunc,
)
from parseval.sql import read_schema
from parseval.sql.dialects import dialect_of

MONEY = DecimalSort(10, 2)


def check(row: TupleSort, body: Term) -> Lam:
    return Lam(row, body)


def col(row: TupleSort, index: int) -> Attr:
    return Attr(BVar(0, row), index)


ACCOUNT = TupleSort((INT, StringSort(20), MONEY, INT, INT))
ACCOUNT_DDL = """
CREATE TABLE account (
  id INT PRIMARY KEY,
  owner VARCHAR(20) NOT NULL UNIQUE,
  balance NUMERIC(10,2) CHECK (balance >= 0) DEFAULT 0,
  parent INT REFERENCES account(id),
  doubled INT GENERATED ALWAYS AS (id * 2) STORED,
  CONSTRAINT owner_parent UNIQUE (owner, parent),
  CHECK (balance < 1000)
);
CREATE TABLE transfer (
  id INT,
  source INT NOT NULL,
  amount NUMERIC(10,2),
  PRIMARY KEY (id),
  FOREIGN KEY (source) REFERENCES account
);
"""


def test_read_schema_reads_columns_keys_foreign_keys_and_checks() -> None:
    expected = Schema(
        (
            Table(
                ("public", "account"),
                (
                    Column("id", INT),
                    Column("owner", StringSort(20), nullable=False),
                    Column("balance", MONEY),
                    Column("parent", INT),
                    Column("doubled", INT),
                ),
                primary_key=("id",),
                unique=(("owner",), ("owner", "parent")),
                foreign_keys=(ForeignKey(("parent",), ("public", "account"), ("id",)),),
                checks=(
                    check(ACCOUNT, GTE3(col(ACCOUNT, 2), Const(Fraction(0), DECIMAL))),
                    check(
                        ACCOUNT,
                        NullSafeEQ(
                            col(ACCOUNT, 4), Mul(col(ACCOUNT, 0), Const(2, INT))
                        ),
                    ),
                    check(
                        ACCOUNT, LT3(col(ACCOUNT, 2), Const(Fraction(1000), DECIMAL))
                    ),
                ),
            ),
            Table(
                ("public", "transfer"),
                (
                    Column("id", INT),
                    Column("source", INT, nullable=False),
                    Column("amount", MONEY),
                ),
                primary_key=("id",),
                foreign_keys=(ForeignKey(("source",), ("public", "account"), ("id",)),),
            ),
        ),
        builtins=dialect_of("postgres").builtins,
        dialect="postgres",
    )
    assert read_schema(ACCOUNT_DDL, "postgres") == expected


def test_column_table_level_and_altered_constraints_agree() -> None:
    inline = read_schema(
        "CREATE TABLE u (id INT PRIMARY KEY); "
        "CREATE TABLE t (a INT UNIQUE, b INT REFERENCES u(id), c INT CHECK (c > 0))",
        "postgres",
    )
    separate = read_schema(
        "CREATE TABLE u (id INT, PRIMARY KEY (id)); "
        "CREATE TABLE t (a INT, b INT, c INT, UNIQUE (a), FOREIGN KEY (b) REFERENCES u (id), "
        "CHECK (c > 0))",
        "postgres",
    )
    assert inline == separate
    altered = read_schema(
        "CREATE TABLE u (id INT); CREATE TABLE t (a INT, b INT, c INT); "
        "ALTER TABLE t ADD CONSTRAINT t_b FOREIGN KEY (b) REFERENCES u (id); "
        "ALTER TABLE ONLY public.u ADD CONSTRAINT u_pkey PRIMARY KEY (id); "
        "ALTER TABLE T ADD UNIQUE (A); "
        "ALTER TABLE t ADD CONSTRAINT t_c CHECK (c > 0)",
        "postgres",
    )
    assert altered == separate


def test_checks_are_canonicalized() -> None:
    # pg_dump writes enumerations as = ANY (ARRAY[…]).
    dumped = read_schema(
        "CREATE TABLE t (k TEXT CHECK (k = ANY (ARRAY['a'::text, 'b'::text])))",
        "postgres",
    )
    plain = read_schema("CREATE TABLE t (k TEXT CHECK (k IN ('a', 'b')))", "postgres")
    assert dumped == plain


def test_create_function_declares_a_signature_unless_volatile() -> None:
    schema = read_schema(
        "CREATE FUNCTION tax(p NUMERIC(10, 2), r NUMERIC) RETURNS NUMERIC "
        "AS 'select p * r' LANGUAGE sql IMMUTABLE;"
        "CREATE OR REPLACE FUNCTION Other.f(integer) RETURNS text "
        "LANGUAGE plpgsql STABLE AS $$ BEGIN RETURN 'x'; END $$;"
        "CREATE FUNCTION noisy() RETURNS INT AS 'select 1' LANGUAGE sql VOLATILE;"
        "CREATE FUNCTION plain() RETURNS INT AS 'select 1' LANGUAGE sql",
        "postgres",
    )
    assert schema.functions == (
        Function(("public", "tax"), (DecimalSort(10, 2), DECIMAL), DECIMAL),
        Function(("other", "f"), (INT,), STRING),
    )
    assert schema.overloads(("public", "noisy")) == ()  # VOLATILE, also by default


def test_table_functions_are_unsupported() -> None:
    with pytest.raises(SchemaError, match="table function"):
        read_schema(
            "CREATE FUNCTION f(x INT) RETURNS TABLE (a INT) AS 'select 1' "
            "LANGUAGE sql IMMUTABLE",
            "postgres",
        )


def test_foreign_keys_resolve_after_the_last_statement() -> None:
    schema = read_schema(
        "CREATE TABLE t (a INT); CREATE TABLE u (id INT); "
        "ALTER TABLE t ADD FOREIGN KEY (a) REFERENCES u; "
        "ALTER TABLE u ADD PRIMARY KEY (id)",
        "postgres",
    )
    assert schema.table(("public", "t")).foreign_keys == (
        ForeignKey(("a",), ("public", "u"), ("id",)),
    )
    assert not schema.table(("public", "u")).column("id").nullable


def test_names_are_normalized_for_the_dialect() -> None:
    ddl = 'CREATE TABLE "Account" (Id INT, "Owner" TEXT)'
    postgres = read_schema(ddl, "postgres").table(("public", "Account"))
    snowflake = read_schema(ddl, "snowflake").table(("PUBLIC", "Account"))
    assert [c.name for c in postgres.columns] == ["id", "Owner"]
    assert [c.name for c in snowflake.columns] == ["ID", "Owner"]


def test_mysql_unsigned_and_enum_columns_become_checks() -> None:
    table = read_schema(
        "CREATE TABLE t (a INT UNSIGNED, e ENUM('x', 'y'), f DOUBLE UNSIGNED)", "mysql"
    ).table(("t",))
    row = table.row_sort
    assert table.checks == (
        check(row, GTE3(col(row, 0), Const(0, INT))),
        check(
            row,
            Or3(
                (
                    EQ3(col(row, 1), Const("x", STRING)),
                    EQ3(col(row, 1), Const("y", STRING)),
                )
            ),
        ),
        check(row, GTE3(col(row, 2), Const(0.0, FLOAT))),
    )


def test_identity_default_and_null_constraints_are_ignored() -> None:
    table = read_schema(
        "CREATE TABLE t (a INT GENERATED ALWAYS AS IDENTITY, b TEXT DEFAULT 'x', "
        "c INT NULL)",
        "postgres",
    ).table(("public", "t"))
    assert table == Table(
        ("public", "t"), (Column("a", INT), Column("b", STRING), Column("c", INT))
    )


@pytest.mark.parametrize(
    ("ddl", "dialect"),
    [
        ('CREATE TABLE t (b TEXT COLLATE "C")', "postgres"),
        ("CREATE TABLE t (b TEXT CHARACTER SET latin1)", "mysql"),
    ],
)
def test_a_collation_is_unsupported(ddl: str, dialect: str) -> None:
    """It changes how strings compare and sort (design/uexpr.md §5.8)."""
    with pytest.raises(SchemaError):
        read_schema(ddl, dialect)


def test_unqualified_tables_belong_to_the_default_schema() -> None:
    qualified = read_schema("CREATE TABLE public.t (a INT)", "postgres")
    unqualified = read_schema("CREATE TABLE t (a INT)", "postgres")
    assert qualified == unqualified
    assert unqualified.table(("public", "t")).columns == (Column("a", INT),)
    other = read_schema(
        "CREATE TABLE other.t (a INT); CREATE TABLE t (a INT)", "postgres"
    )
    assert [table.name for table in other.tables] == [("other", "t"), ("public", "t")]
    # A reference resolves to the default schema too, and to the primary key.
    referencing = read_schema(
        "CREATE TABLE public.u (id INT PRIMARY KEY); CREATE TABLE t (a INT REFERENCES u)",
        "postgres",
    )
    assert referencing.table(("public", "t")).foreign_keys == (
        ForeignKey(("a",), ("public", "u"), ("id",)),
    )


def test_a_dialect_without_a_fixed_default_schema_leaves_tables_unqualified() -> None:
    """MySQL's default schema is the current database (design/uexpr.md §9)."""
    assert read_schema("CREATE TABLE t (a INT)", "mysql").tables[0].name == ("t",)


def test_a_table_has_a_catalog_only_where_the_ddl_names_one() -> None:
    schema = read_schema(
        "CREATE TABLE t (a INT PRIMARY KEY); CREATE TABLE mydb.public.v (c INT)",
        "postgres",
    )
    assert [table.name for table in schema.tables] == [
        ("public", "t"),
        ("mydb", "public", "v"),
    ]


def test_a_check_on_a_decimal_column_compares_with_a_decimal() -> None:
    table = read_schema(
        "CREATE TABLE t (p NUMERIC(5, 1) CHECK (p > 1.5))", "postgres"
    ).table(("public", "t"))
    row = table.row_sort
    assert table.checks == (
        check(row, GT3(col(row, 0), Const(Fraction(3, 2), DecimalSort(2, 1)))),
    )


def test_a_mysql_check_divides_as_a_query_over_its_table_does() -> None:
    """A CHECK is typed over its table's columns as declared, as a query over the
    table is (design/uexpr.md §9), so MySQL's quotient of integers has its scale and
    is held to nine places (design/dialects.md §6.5)."""
    table = read_schema(
        "CREATE TABLE t (a INT, b INT, CHECK (a / b > 1))", "mysql"
    ).table(("t",))
    row = table.row_sort
    a, b = Cast(col(row, 0), DECIMAL), Cast(col(row, 1), DECIMAL)
    zero = EQ3(b, Const(Fraction(0), DECIMAL))
    quotient = Trunc(Case(((zero, Null(DECIMAL)),), Div(a, b)), Const(9, INT))
    assert table.checks == (check(row, GT3(quotient, Const(Fraction(1), DECIMAL))),)


def test_a_function_in_a_check_reads_its_column_typed() -> None:
    table = read_schema(
        "CREATE TABLE t (n NUMERIC(5, 2) CHECK (ABS(n) < 5))", "postgres"
    ).table(("public", "t"))
    row = table.row_sort
    n, sort = col(row, 0), DecimalSort(5, 2)
    absolute = Case(((LT3(n, Const(Fraction(0), sort)), Neg(n)),), n)
    assert table.checks == (check(row, LT3(absolute, Const(Fraction(5), DECIMAL))),)


@pytest.mark.parametrize(
    "ddl",
    [
        "CREATE TABLE t (a INT PRIMARY KEY, b INT, PRIMARY KEY (b))",
        "CREATE TABLE u (x INT); CREATE TABLE t (a INT REFERENCES u)",
        "CREATE TABLE t (a INT); CREATE TABLE t (b INT)",
        "ALTER TABLE t ADD PRIMARY KEY (a); CREATE TABLE t (a INT)",
        "CREATE TABLE t (a INT PRIMARY KEY); ALTER TABLE t ADD PRIMARY KEY (a)",
        (
            "CREATE FUNCTION f(x INT) RETURNS INT AS 'select 1' LANGUAGE sql IMMUTABLE;"
            "CREATE FUNCTION f(y INT) RETURNS INT AS 'select 2' LANGUAGE sql IMMUTABLE"
        ),
    ],
)
def test_conflicting_or_dangling_declarations_are_schema_errors(ddl: str) -> None:
    with pytest.raises(SchemaError):
        read_schema(ddl, "postgres")


@pytest.mark.parametrize(
    "ddl",
    [
        "CREATE TABLE t (a INT CHECK (missing > 0))",
        "CREATE TABLE t (a INT); ALTER TABLE t ADD CONSTRAINT k CHECK (missing > 0)",
    ],
)
def test_a_check_on_an_unknown_column_is_a_schema_error(ddl: str) -> None:
    with pytest.raises(SchemaError, match="no column"):
        read_schema(ddl, "postgres")


@pytest.mark.parametrize(
    "ddl",
    [
        "CREATE TABLE t AS SELECT 1 AS a",
        "CREATE TABLE t (a JSON)",
        "CREATE TABLE t (a INT); ALTER TABLE t ADD COLUMN b INT",
        "CREATE TABLE t (a INT); ALTER TABLE t ADD CHECK (a > 0)",  # sqlglot: Command
        "CREATE TABLE t (a INT); ALTER VIEW t RENAME TO u",
        "CREATE TABLE t (a INT CHECK (a IN (SELECT 1)))",
    ],
)
def test_ddl_beyond_tables_keys_checks_and_functions_is_unsupported(ddl: str) -> None:
    with pytest.raises(SchemaError):
        read_schema(ddl, "postgres")


KEYLESS = (
    "CREATE TABLE p (id INT, start DATE, PRIMARY KEY (id, start));"
    "CREATE TABLE q (id INT, FOREIGN KEY (id) REFERENCES p (id));"
)


def test_a_foreign_key_into_no_key_is_read_only_where_the_dialect_allows_it() -> None:
    """MySQL references any columns, an inclusion dependency; PostgreSQL only a key
    (design/dialects.md §2, §6.6)."""
    schema = read_schema(KEYLESS, "mysql")
    assert schema.table(("q",)).foreign_keys == (ForeignKey(("id",), ("p",), ("id",)),)
    with pytest.raises(SchemaError, match="must reference a key"):
        read_schema(KEYLESS, "postgres")
