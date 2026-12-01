"""nvarchar lock names: the SQL the upgrade emits, and what a Latin1 database does with it.

The integration tests build a database with collation Latin1_General_CI_AS, whose
varchar code page cannot store 売上. They fail on a build that still creates
sqlsc.ObjectLock with varchar name columns.
"""

from __future__ import annotations

import re
import uuid

import pytest
from click.testing import CliRunner

from coop_sqlsc.cli import main
from coop_sqlsc.locks import (
    CREATE_TABLE,
    GUARD_SQL,
    NVARCHAR_PERMISSION_WARNING,
    CheckArtifact,
    DefaultArtifact,
    ForeignKeyArtifact,
    IndexArtifact,
    IndexedColumn,
    LockColumn,
    LockError,
    LockStore,
    StatisticArtifact,
    _mentions_column,
    column_from_catalog,
    inbound_foreign_keys_from_catalog,
    indexes_from_catalog,
    is_permission_error,
    migration_statements,
    trigger_declares_varchar_owner,
)

from .conftest import connect
from .test_integration import link
from .test_phase3 import as_user

SALES = "売上"
ORDERS = "注文"
LATIN1 = "Latin1_General_CI_AS"

OLD_LOCK_TABLE = """
CREATE TABLE sqlsc.ObjectLock
(
      Repo varchar(400) NOT NULL
     ,ObjectType varchar(20) NOT NULL
     ,SchemaName varchar(128) NOT NULL
     ,ObjectName varchar(128) NOT NULL
     ,LockedBy varchar(256) NOT NULL
     ,LoginName varchar(256) NOT NULL
     ,LockedAt datetime2(0) NOT NULL
     ,Note varchar(400) NULL
)
"""
OLD_GUARD_SQL = """
CREATE TRIGGER sqlsc_guard ON DATABASE
FOR ALTER_TABLE, DROP_TABLE
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @owner varchar(256);
    SELECT TOP (1) @owner = LockedBy FROM sqlsc.ObjectLock WHERE ObjectName = N'x';
END
"""


def _names(**types: tuple[str, int, bool]) -> list[LockColumn]:
    return [LockColumn(name, type_name, length, nullable) for name, (type_name, length, nullable) in types.items()]


def _varchar_names() -> list[LockColumn]:
    return _names(
        Repo=("varchar", 400, False),
        ObjectType=("varchar", 20, False),
        SchemaName=("varchar", 128, False),
        ObjectName=("varchar", 128, False),
        LockedBy=("varchar", 256, False),
        LoginName=("varchar", 256, False),
        Note=("varchar", 400, True),
    )


# --- the SQL the upgrade decides to run -------------------------------------------------------


def test_new_table_and_guard_use_nvarchar_literals():
    assert "SchemaName nvarchar(128) NOT NULL" in CREATE_TABLE
    assert "ObjectName nvarchar(128) NOT NULL" in CREATE_TABLE
    assert "LockedBy nvarchar(256) NOT NULL" in CREATE_TABLE
    assert "SchemaName varchar" not in CREATE_TABLE
    assert "ObjectName varchar" not in CREATE_TABLE
    assert "LockedBy varchar" not in CREATE_TABLE
    assert "Repo varchar(400) NOT NULL" in CREATE_TABLE
    assert "@owner nvarchar(256)" in GUARD_SQL
    assert "@owner varchar" not in GUARD_SQL
    assert "N'sqlsc.ObjectLock'" in GUARD_SQL


def test_catalog_row_lengths_are_characters():
    assert column_from_catalog("SchemaName", "varchar", 128, False) == LockColumn("SchemaName", "varchar", 128, False)
    assert column_from_catalog("SchemaName", "nvarchar", 256, 0) == LockColumn("SchemaName", "nvarchar", 128, False)
    assert column_from_catalog("Note", "varchar", -1, True) == LockColumn("Note", "varchar", -1, True)


def test_only_varchar_name_columns_are_altered_and_nullability_is_kept():
    columns = _names(
        SchemaName=("nvarchar", 128, False),
        ObjectName=("varchar", 200, False),
        LockedBy=("varchar", 256, True),
        Repo=("varchar", 400, False),
        Note=("varchar", 400, True),
    )
    assert migration_statements(columns) == (
        "ALTER TABLE [sqlsc].[ObjectLock] ALTER COLUMN [ObjectName] nvarchar(200) NOT NULL",
        "ALTER TABLE [sqlsc].[ObjectLock] ALTER COLUMN [LockedBy] nvarchar(256) NULL",
    )


def test_already_nvarchar_table_and_guard_produce_no_sql():
    columns = _names(
        SchemaName=("nvarchar", 128, False),
        ObjectName=("nvarchar", 128, False),
        LockedBy=("nvarchar", 256, False),
    )
    assert migration_statements(columns, trigger_definition=GUARD_SQL) == ()
    assert migration_statements(columns, trigger_definition=None) == ()
    assert not trigger_declares_varchar_owner("DECLARE @owner nvarchar(256);")
    assert not trigger_declares_varchar_owner(None)


def test_a_varchar_owner_variable_is_rewritten_and_nothing_else_when_columns_are_done():
    columns = _names(
        SchemaName=("nvarchar", 128, False),
        ObjectName=("nvarchar", 128, False),
        LockedBy=("nvarchar", 256, False),
    )
    assert migration_statements(columns, trigger_definition="DECLARE @owner varchar(256);") == (GUARD_SQL,)
    assert trigger_declares_varchar_owner("DECLARE @Owner  VARCHAR(256);")


def test_index_that_covers_a_name_is_dropped_and_recreated_around_the_alter():
    index = IndexArtifact(
        "IX_ObjectLock_Key",
        "IX_ObjectLock_Key",
        "unique_index",
        "NONCLUSTERED",
        (
            IndexedColumn("Repo"),
            IndexedColumn("SchemaName"),
            IndexedColumn("ObjectName", descending=True),
            IndexedColumn("LockedBy", included=True),
        ),
        filter_definition="([Repo]<>N'other')",
    )
    untouched = IndexArtifact("IX_Repo", "IX_Repo", "index", "NONCLUSTERED", (IndexedColumn("Repo"),))
    statements = migration_statements(_varchar_names(), indexes=[index, untouched])
    assert statements == (
        "DROP INDEX [IX_ObjectLock_Key] ON [sqlsc].[ObjectLock]",
        "ALTER TABLE [sqlsc].[ObjectLock] ALTER COLUMN [SchemaName] nvarchar(128) NOT NULL",
        "ALTER TABLE [sqlsc].[ObjectLock] ALTER COLUMN [ObjectName] nvarchar(128) NOT NULL",
        "ALTER TABLE [sqlsc].[ObjectLock] ALTER COLUMN [LockedBy] nvarchar(256) NOT NULL",
        "CREATE UNIQUE NONCLUSTERED INDEX [IX_ObjectLock_Key] ON [sqlsc].[ObjectLock] "
        "([Repo] ASC, [SchemaName] ASC, [ObjectName] DESC) INCLUDE ([LockedBy]) WHERE ([Repo]<>N'other')",
    )
    assert all("IX_Repo" not in statement for statement in statements)


def test_primary_key_defaults_checks_and_keys_come_back_in_order():
    columns = _names(
        SchemaName=("varchar", 128, False),
        ObjectName=("nvarchar", 128, False),
        LockedBy=("nvarchar", 256, False),
    )
    primary = IndexArtifact(
        "PK_ObjectLock",
        "PK_ObjectLock_idx",
        "primary_key",
        "CLUSTERED",
        (IndexedColumn("Repo"), IndexedColumn("SchemaName")),
        disabled=True,
    )
    statements = migration_statements(
        columns,
        indexes=[primary],
        defaults=[DefaultArtifact("DF_Schema", "SchemaName", "('dbo')"), DefaultArtifact("DF_Note", "Note", "('')")],
        checks=[
            CheckArtifact("CK_Schema", "([SchemaName]<>'')"),
            CheckArtifact("CK_Note", "([Note]<>'')"),
        ],
        foreign_keys=[
            ForeignKeyArtifact("FK_Out", ("SchemaName",), "dbo", "Other", ("Name",), on_delete="CASCADE"),
            ForeignKeyArtifact(
                "FK_In",
                ("HoldSchema",),
                "sqlsc",
                "ObjectLock",
                ("SchemaName",),
                child_schema="dbo",
                child_table="Child",
            ),
        ],
        statistics=[StatisticArtifact("STAT_Schema", ("SchemaName",), "([SchemaName]<>'')")],
        trigger_definition="DECLARE @owner varchar(256);",
    )
    assert statements == (
        "ALTER TABLE [dbo].[Child] DROP CONSTRAINT [FK_In]",
        "ALTER TABLE [sqlsc].[ObjectLock] DROP CONSTRAINT [FK_Out]",
        "ALTER TABLE [sqlsc].[ObjectLock] DROP CONSTRAINT [CK_Schema]",
        "ALTER TABLE [sqlsc].[ObjectLock] DROP CONSTRAINT [DF_Schema]",
        "ALTER TABLE [sqlsc].[ObjectLock] DROP CONSTRAINT [PK_ObjectLock]",
        "DROP STATISTICS [sqlsc].[ObjectLock].[STAT_Schema]",
        "ALTER TABLE [sqlsc].[ObjectLock] ALTER COLUMN [SchemaName] nvarchar(128) NOT NULL",
        "CREATE STATISTICS [STAT_Schema] ON [sqlsc].[ObjectLock] ([SchemaName]) WHERE ([SchemaName]<>'')",
        "ALTER TABLE [sqlsc].[ObjectLock] ADD CONSTRAINT [PK_ObjectLock] PRIMARY KEY CLUSTERED "
        "([Repo] ASC, [SchemaName] ASC)",
        "ALTER INDEX [PK_ObjectLock_idx] ON [sqlsc].[ObjectLock] DISABLE",
        "ALTER TABLE [sqlsc].[ObjectLock] ADD CONSTRAINT [DF_Schema] DEFAULT ('dbo') FOR [SchemaName]",
        "ALTER TABLE [sqlsc].[ObjectLock] WITH CHECK ADD CONSTRAINT [CK_Schema] CHECK ([SchemaName]<>'')",
        "ALTER TABLE [sqlsc].[ObjectLock] WITH CHECK ADD CONSTRAINT [FK_Out] FOREIGN KEY ([SchemaName]) "
        "REFERENCES [dbo].[Other] ([Name]) ON DELETE CASCADE",
        "ALTER TABLE [dbo].[Child] WITH CHECK ADD CONSTRAINT [FK_In] FOREIGN KEY ([HoldSchema]) "
        "REFERENCES [sqlsc].[ObjectLock] ([SchemaName])",
        GUARD_SQL,
    )
    assert all("DF_Note" not in statement and "CK_Note" not in statement for statement in statements)


def test_disabled_untrusted_check_is_added_nocheck_and_left_disabled():
    columns = _names(SchemaName=("varchar", 128, False))
    statements = migration_statements(columns, checks=[CheckArtifact("CK_Schema", "([SchemaName]<>'')", True, True)])
    assert statements == (
        "ALTER TABLE [sqlsc].[ObjectLock] DROP CONSTRAINT [CK_Schema]",
        "ALTER TABLE [sqlsc].[ObjectLock] ALTER COLUMN [SchemaName] nvarchar(128) NOT NULL",
        "ALTER TABLE [sqlsc].[ObjectLock] WITH NOCHECK ADD CONSTRAINT [CK_Schema] CHECK ([SchemaName]<>'')",
        "ALTER TABLE [sqlsc].[ObjectLock] NOCHECK CONSTRAINT [CK_Schema]",
    )


def test_index_rows_keep_the_constraint_name_and_column_order():
    rows = [
        ("PK_idx", True, True, False, "CLUSTERED", None, False, "Repo", False, False, "PK_ObjectLock"),
        ("PK_idx", True, True, False, "CLUSTERED", None, False, "SchemaName", True, False, "PK_ObjectLock"),
        ("IX_Note", False, False, False, "NONCLUSTERED", "([Note] IS NOT NULL)", True, "Note", False, False, None),
    ]
    primary, note = indexes_from_catalog(rows)
    assert primary.name == "PK_ObjectLock" and primary.index_name == "PK_idx"
    assert primary.kind == "primary_key" and primary.type_desc == "CLUSTERED"
    assert [column.name for column in primary.columns] == ["Repo", "SchemaName"]
    assert primary.columns[1].descending
    assert note.kind == "index" and note.disabled and note.filter_definition == "([Note] IS NOT NULL)"


def test_inbound_foreign_key_rows_point_at_the_child_table():
    rows = [
        ("FK_Child", "dbo", "Child", "HoldSchema", "SchemaName", "NO_ACTION", "SET_NULL", False, True),
        ("FK_Child", "dbo", "Child", "HoldName", "ObjectName", "NO_ACTION", "SET_NULL", False, True),
    ]
    (fk,) = inbound_foreign_keys_from_catalog(rows)
    assert fk.inbound
    assert fk.child_schema == "dbo" and fk.child_table == "Child"
    assert fk.columns == ("HoldSchema", "HoldName")
    assert fk.ref_schema == "sqlsc" and fk.ref_table == "ObjectLock"
    assert fk.ref_columns == ("SchemaName", "ObjectName")
    assert fk.on_update == "SET_NULL" and fk.not_trusted
    statements = migration_statements(
        _names(SchemaName=("varchar", 128, False), ObjectName=("varchar", 128, False)),
        foreign_keys=[fk],
    )
    assert "ALTER TABLE [dbo].[Child] DROP CONSTRAINT [FK_Child]" in statements
    assert any("ON UPDATE SET NULL" in statement and "WITH NOCHECK" in statement for statement in statements)


def test_a_columnstore_index_is_refused_before_any_change():
    index = IndexArtifact("CCI", "CCI", "index", "CLUSTERED COLUMNSTORE", (IndexedColumn("SchemaName"),))
    with pytest.raises(LockError, match="cannot rebuild"):
        migration_statements(_names(SchemaName=("varchar", 128, False)), indexes=[index])


def test_permission_errors_are_the_ones_that_leave_the_table_alone():
    denied = Exception(
        "('42000', \"[42000] [SQL Server]The ALTER TABLE permission was denied on object 'ObjectLock'. (229)\")"
    )
    assert is_permission_error(denied)
    assert is_permission_error(Exception("VIEW SERVER STATE permission was denied"))
    assert not is_permission_error(Exception("Incorrect syntax near 'ALTER'."))
    assert "left unchanged" in NVARCHAR_PERMISSION_WARNING
    assert "ASCII names still work" in NVARCHAR_PERMISSION_WARNING


def test_a_bracket_in_a_longer_name_is_not_the_column():
    assert _mentions_column("([SchemaName]<>N'')", "SchemaName")
    assert _mentions_column("(SchemaName <> '')", "SchemaName")
    assert not _mentions_column("([SchemaNameExtra]<>'')", "SchemaName")


# --- against a live SQL Server ----------------------------------------------------------------


def _column_types(conn) -> dict[str, tuple[str, int, bool]]:
    rows = (
        conn.cursor()
        .execute(
            """
        SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.is_nullable
        FROM sys.columns AS c
        WHERE c.object_id = OBJECT_ID(N'sqlsc.ObjectLock')
        """
        )
        .fetchall()
    )
    return {row[0]: (row[1], row[2], bool(row[3])) for row in rows}


def _stamps(conn) -> list[tuple[str, str]]:
    rows = (
        conn.cursor()
        .execute(
            """
        SELECT o.name, CONVERT(varchar(30), o.modify_date, 121)
        FROM sys.objects AS o
        WHERE o.object_id = OBJECT_ID(N'sqlsc.ObjectLock')
           OR o.parent_object_id = OBJECT_ID(N'sqlsc.ObjectLock')
        UNION ALL
        SELECT t.name, CONVERT(varchar(30), t.modify_date, 121)
        FROM sys.triggers AS t
        WHERE t.parent_class = 0 AND t.name = N'sqlsc_guard'
        """
        )
        .fetchall()
    )
    return sorted((row[0], row[1]) for row in rows)


def _require_latin1(conn) -> None:
    collation = (
        conn.cursor().execute("SELECT CAST(DATABASEPROPERTYEX(DB_NAME(), N'Collation') AS nvarchar(128))").fetchone()[0]
    )
    assert collation == LATIN1
    mangled = conn.cursor().execute("SELECT CAST(N'売上' AS varchar(128))").fetchone()[0]
    assert mangled == "??"


def _install_old_lock_table(conn) -> None:
    cur = conn.cursor()
    cur.execute("IF SCHEMA_ID(N'sqlsc') IS NULL EXEC (N'CREATE SCHEMA sqlsc')")
    cur.execute(OLD_LOCK_TABLE)
    cur.execute(
        "INSERT INTO sqlsc.ObjectLock (Repo, ObjectType, SchemaName, ObjectName, LockedBy, LoginName, LockedAt, Note) "
        "VALUES (?, ?, ?, ?, ?, ?, SYSUTCDATETIME(), ?)",
        "github.com/org/repo",
        "view",
        "dbo",
        "Customer",
        "ada@example.com",
        "sa",
        "keep",
    )
    cur.execute(
        "CREATE UNIQUE NONCLUSTERED INDEX IX_ObjectLock_Key ON sqlsc.ObjectLock "
        "(Repo ASC, ObjectType ASC, SchemaName ASC, ObjectName DESC) INCLUDE (LockedBy)"
    )
    cur.execute(OLD_GUARD_SQL)


def _index_shape(conn) -> list[tuple]:
    rows = (
        conn.cursor()
        .execute(
            """
        SELECT c.name, ic.is_descending_key, ic.is_included_column, i.is_unique, i.type_desc
        FROM sys.indexes AS i
        JOIN sys.index_columns AS ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
        JOIN sys.columns AS c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
        WHERE i.object_id = OBJECT_ID(N'sqlsc.ObjectLock') AND i.name = N'IX_ObjectLock_Key'
        ORDER BY ic.is_included_column, ic.key_ordinal, ic.index_column_id
        """
        )
        .fetchall()
    )
    return [(row[0], bool(row[1]), bool(row[2]), bool(row[3]), row[4]) for row in rows]


def _guard_definition(conn) -> str:
    row = (
        conn.cursor()
        .execute(
            """
        SELECT m.definition
        FROM sys.triggers AS t
        JOIN sys.sql_modules AS m ON m.object_id = t.object_id
        WHERE t.parent_class = 0 AND t.name = N'sqlsc_guard'
        """
        )
        .fetchone()
    )
    assert row is not None and row[0]
    return row[0]


def _lock_rows(conn) -> list[tuple]:
    rows = (
        conn.cursor()
        .execute(
            "SELECT Repo, ObjectType, SchemaName, ObjectName, LockedBy, LoginName, Note FROM sqlsc.ObjectLock "
            "ORDER BY ObjectName"
        )
        .fetchall()
    )
    return [tuple(row) for row in rows]


@pytest.mark.integration
def test_new_lock_table_stores_names_as_nvarchar(server, make_db):
    conn = connect(server, make_db(collation=LATIN1))
    _require_latin1(conn)
    store = LockStore(conn, transactional=True)
    assert store.ensure() is True
    assert store.warnings == []
    types = _column_types(conn)
    assert types["SchemaName"] == ("nvarchar", 256, False)
    assert types["ObjectName"] == ("nvarchar", 256, False)
    assert types["LockedBy"] == ("nvarchar", 512, False)
    assert types["Repo"][0] == "varchar"
    assert types["LoginName"][0] == "varchar"
    assert types["Note"] == ("varchar", 400, True)
    stamps = _stamps(conn)
    assert store.ensure() is False
    assert _stamps(conn) == stamps
    assert store.warnings == []


@pytest.mark.integration
def test_existing_varchar_lock_table_migrates_once(server, make_db):
    conn = connect(server, make_db(collation=LATIN1))
    _require_latin1(conn)
    _install_old_lock_table(conn)
    ascii_row = ("github.com/org/repo", "view", "dbo", "Customer", "ada@example.com", "sa", "keep")
    assert _lock_rows(conn) == [ascii_row]
    store = LockStore(conn, transactional=True)
    assert store.ensure() is False
    assert store.warnings == []
    types = _column_types(conn)
    assert types["SchemaName"] == ("nvarchar", 256, False)
    assert types["ObjectName"] == ("nvarchar", 256, False)
    assert types["LockedBy"] == ("nvarchar", 512, False)
    assert types["Repo"][0] == "varchar" and types["Note"][2] is True
    assert _lock_rows(conn) == [ascii_row]
    assert _index_shape(conn) == [
        ("Repo", False, False, True, "NONCLUSTERED"),
        ("ObjectType", False, False, True, "NONCLUSTERED"),
        ("SchemaName", False, False, True, "NONCLUSTERED"),
        ("ObjectName", True, False, True, "NONCLUSTERED"),
        ("LockedBy", False, True, True, "NONCLUSTERED"),
    ]
    definition = _guard_definition(conn)
    assert re.search(r"@owner\s+nvarchar\b", definition, re.IGNORECASE)
    assert not re.search(r"@owner\s+varchar\b", definition, re.IGNORECASE)
    stamps = _stamps(conn)
    shape = _index_shape(conn)
    assert store.ensure() is False
    assert store.warnings == []
    assert _stamps(conn) == stamps
    assert _lock_rows(conn) == [ascii_row]
    assert _index_shape(conn) == shape


@pytest.mark.integration
def test_unicode_name_locks_guards_and_releases_on_latin1(tmp_path, server, make_db):
    db = make_db(collation=LATIN1)
    conn = connect(server, db)
    _require_latin1(conn)
    conn.cursor().execute(f"CREATE TABLE dbo.[{SALES}] (Id int NOT NULL)")
    config = link(tmp_path, server, db)
    checked = as_user(config, "alice@example.com", "checkout", f"dbo.{SALES}", "-m", "editing")
    assert checked["ok"] and checked["warnings"] == []
    assert checked["checked_out"] == [{"object": f"[dbo].[{SALES}]", "type": "table", "schema": "dbo", "name": SALES}]
    stored = conn.cursor().execute("SELECT SchemaName, ObjectName, LockedBy, Note FROM sqlsc.ObjectLock").fetchone()
    assert tuple(stored) == ("dbo", SALES, "alice@example.com", "editing")

    login, password = f"sqlsc_bob_{uuid.uuid4().hex[:6]}", "Bob_Pw_" + uuid.uuid4().hex[:10] + "!"
    conn.cursor().execute(f"CREATE LOGIN [{login}] WITH PASSWORD = '{password}', CHECK_POLICY = OFF")
    try:
        conn.cursor().execute(f"CREATE USER [{login}] FOR LOGIN [{login}]; ALTER ROLE db_owner ADD MEMBER [{login}]")
        assert as_user(config, "alice@example.com", "guard", "install")["installed"] is True
        import pyodbc

        from coop_sqlsc.connect import pick_driver

        bob = pyodbc.connect(
            f"Driver={{{pick_driver(pyodbc.drivers())}}};Server={server};Database={db};UID={login};PWD={password};"
            "Encrypt=yes;TrustServerCertificate=yes;",
            autocommit=True,
        )
        with pytest.raises(pyodbc.Error, match=SALES):
            bob.cursor().execute(f"ALTER TABLE dbo.[{SALES}] ADD Extra int NULL")
        bob.close()
        conn.cursor().execute(f"ALTER TABLE dbo.[{SALES}] ADD Extra int NULL")
    finally:
        conn.cursor().execute(f"DROP USER IF EXISTS [{login}]")
        conn.close()
        master = connect(server, "master")
        sessions = (
            master.cursor()
            .execute("SELECT session_id FROM sys.dm_exec_sessions WHERE login_name = ?", login)
            .fetchall()
        )
        for (spid,) in sessions:
            master.cursor().execute(f"KILL {spid}")
        master.cursor().execute(f"DROP LOGIN [{login}]")
        master.close()
        conn = connect(server, db)

    released = as_user(config, "alice@example.com", "unlock", f"dbo.{SALES}")
    assert released["ok"]
    assert [row["name"] for row in released["released"]] == [SALES]
    assert _lock_rows(conn) == []
    conn.close()


@pytest.mark.integration
def test_same_length_cjk_names_do_not_collide(tmp_path, server, make_db):
    db = make_db(collation=LATIN1)
    conn = connect(server, db)
    _require_latin1(conn)
    conn.cursor().execute(f"CREATE TABLE dbo.[{SALES}] (Id int NOT NULL)")
    conn.cursor().execute(f"CREATE TABLE dbo.[{ORDERS}] (Id int NOT NULL)")
    config = link(tmp_path, server, db)
    both = as_user(config, "alice@example.com", "checkout", f"dbo.{SALES}", f"dbo.{ORDERS}")
    assert both["ok"]
    assert {item["name"] for item in both["checked_out"]} == {SALES, ORDERS}
    assert {row[3] for row in _lock_rows(conn)} == {SALES, ORDERS}
    released = as_user(config, "alice@example.com", "unlock", f"dbo.{SALES}")
    assert [row["name"] for row in released["released"]] == [SALES]
    assert [row[3] for row in _lock_rows(conn)] == [ORDERS]
    conn.close()


@pytest.mark.integration
def test_checkout_without_alter_warns_and_still_locks(tmp_path, server, make_db, monkeypatch):
    db = make_db(collation=LATIN1)
    admin = connect(server, db)
    _install_old_lock_table(admin)
    login, password = f"sqlsc_lock_{uuid.uuid4().hex[:6]}", "Lock_Pw_" + uuid.uuid4().hex[:10] + "!"
    monkeypatch.setenv("SQLSC_LOCK_USER_PASSWORD", password)
    master = connect(server, "master")
    master.cursor().execute(f"CREATE LOGIN [{login}] WITH PASSWORD = '{password}', CHECK_POLICY = OFF")
    try:
        admin.cursor().execute(
            f"CREATE USER [{login}] FOR LOGIN [{login}]; "
            f"GRANT SELECT, INSERT, UPDATE, DELETE, VIEW DEFINITION ON sqlsc.ObjectLock TO [{login}]"
        )
        config = tmp_path / "sqlsc.yml"
        config.write_text(
            "folder: database\n"
            "target: dev\n"
            "targets:\n"
            "  dev:\n"
            "    kind: sql_server\n"
            f"    server: '{server}'\n"
            f"    database: {db}\n"
            "    auth: sql\n"
            f"    user: {login}\n"
            "    password_env: SQLSC_LOCK_USER_PASSWORD\n"
            "    trust_server_certificate: true\n",
            encoding="utf-8",
        )
        checked = as_user(config, "alice@example.com", "checkout", "dbo.Customer", "--type", "table")
        assert checked["ok"] and checked["created_lock_table"] is False
        assert checked["warnings"] == [NVARCHAR_PERMISSION_WARNING]
        assert [item["name"] for item in checked["checked_out"]] == ["Customer"]
        assert _column_types(admin)["SchemaName"][0] == "varchar"
        assert _column_types(admin)["ObjectName"][0] == "varchar"
        assert _column_types(admin)["LockedBy"][0] == "varchar"
        rows = _lock_rows(admin)
        original = ("github.com/org/repo", "view", "dbo", "Customer", "ada@example.com", "sa", "keep")
        assert original in rows
        assert any(row[3] == "Customer" and row[4] == "alice@example.com" for row in rows)
        human = CliRunner().invoke(
            main,
            ["--config", str(config), "checkout", "dbo.Other", "--type", "view", "--as", "alice@example.com"],
        )
        shown = human.output + (human.stderr or "")
        assert human.exit_code == 0
        assert "ALTER permission was denied" in shown
        assert "left unchanged" in shown
        assert _column_types(admin)["SchemaName"][0] == "varchar"
    finally:
        admin.cursor().execute(f"DROP USER IF EXISTS [{login}]")
        admin.close()
        sessions = (
            master.cursor()
            .execute("SELECT session_id FROM sys.dm_exec_sessions WHERE login_name = ?", login)
            .fetchall()
        )
        for (spid,) in sessions:
            master.cursor().execute(f"KILL {spid}")
        master.cursor().execute(f"DROP LOGIN [{login}]")
        master.close()
