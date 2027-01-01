"""What ensure() sends to each kind of lock target, and what it says when it may not.

A fake connection stands in for the server: it answers the catalog queries ensure()
reads and refuses statements the way the real one does, with the error number in the
text and the message in German, so nothing here passes by matching English words.
"""

from __future__ import annotations

import json
import re

import pytest
from click.testing import CliRunner

import coop_sqlsc.cli as cli_mod
from coop_sqlsc import locks
from coop_sqlsc.cli import main
from coop_sqlsc.config import KINDS
from coop_sqlsc.locks import (
    GUARD_SQL,
    NVARCHAR_PERMISSION_WARNING,
    TRANSACTIONAL_KINDS,
    TRIGGER_PERMISSION_WARNING,
    IndexArtifact,
    IndexedColumn,
    LockColumn,
    LockStore,
    StatisticArtifact,
    is_permission_error,
    migration_statements,
)

NAME_TYPES = {
    "sql_server": "nvarchar",
    "azure_sql": "nvarchar",
    "fabric_sql_database": "nvarchar",
    "fabric_warehouse": "varchar",
}
OLD_GUARD = "CREATE TRIGGER sqlsc_guard ON DATABASE FOR ALTER_TABLE AS DECLARE @owner varchar(256);"
INDEX_ROW = ("IX_Key", False, False, False, "NONCLUSTERED", None, False, "ObjectName", False, False, None)

# sys.triggers and the login's rights, as LOCK_TRIGGER_SQL returns them:
# definition, visible, may view definitions, may alter database triggers.
NO_TRIGGER = (None, 0, 1, 1)
HIDDEN_TRIGGER = (None, 0, 0, 0)
ENCRYPTED_TRIGGER = (None, 1, 1, 1)


def denied(number: int) -> Exception:
    return Exception(
        "42000",
        "[42000] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Das Objekt wurde nicht gefunden, weil es "
        f"nicht vorhanden ist oder Sie nicht über die erforderlichen Berechtigungen verfügen. ({number}) "
        "(SQLExecDirectW)",
    )


class Server:
    """One database: `refuse` maps the start of a statement to the error it raises."""

    def __init__(self, *, exists=True, name_type="varchar", trigger=NO_TRIGGER, indexes=(), refuse=None):
        self.exists, self.name_type, self.trigger = exists, name_type, trigger
        self.indexes, self.refuse = list(indexes), refuse or {}
        self.autocommit = True
        self.ran: list[str] = []
        self.commits = self.rollbacks = 0
        self.rows: list[tuple] = []

    def cursor(self):
        return self

    def execute(self, sql, *_params):
        for start, error in self.refuse.items():
            if sql.strip().startswith(start):
                raise error
        self.ran.append(sql)
        self.rows = self._answer(sql)
        return self

    def _answer(self, sql: str) -> list[tuple]:
        if sql == locks.KEY_COUNT:
            return [(0,)]
        if sql == locks.GATE_EXISTS:
            return [(int(self.exists),)]
        if sql == locks.GATE_READ:
            return [(0,)]
        if sql == locks.TABLE_EXISTS:
            return [(1 if self.exists else 0,)]
        if sql == locks.LOCK_COLUMNS_SQL:
            width = 2 if self.name_type == "nvarchar" else 1
            return [(name, self.name_type, length * width, False) for name, length in locks.NAME_COLUMNS]
        if sql == locks.LOCK_INDEXES_SQL:
            return self.indexes
        if sql == locks.LOCK_TRIGGER_SQL:
            return [self.trigger]
        if sql == locks.GUARD_EXISTS:
            return [(1,)]
        if sql == "SELECT SUSER_SNAME()":
            return [("login",)]
        return []

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass

    @property
    def changes(self) -> list[str]:
        return [sql for sql in self.ran if re.match(r"\s*(ALTER|DROP|CREATE|IF OBJECT_ID)", sql)]


def _store(server: Server, kind: str) -> LockStore:
    return LockStore(server, transactional=kind in TRANSACTIONAL_KINDS)


def _cli(tmp_path, monkeypatch, server: Server, kind: str, *args: str):
    config = tmp_path / "sqlsc.yml"
    config.write_text(
        f"target: dev\ntargets:\n  dev:\n    kind: {kind}\n    server: x\n    database: D\n", encoding="utf-8"
    )
    monkeypatch.setattr(cli_mod, "open_connection", lambda target: server)
    return CliRunner().invoke(main, ["--config", str(config), *args])


# --- which type each kind of target gets ------------------------------------------------------


def test_every_kind_that_holds_the_table_has_a_name_type():
    assert set(NAME_TYPES) == {kind for kind, caps in KINDS.items() if caps["tables"]}
    for kind, expected in NAME_TYPES.items():
        assert locks.name_column_type(transactional=kind in TRANSACTIONAL_KINDS) == expected, kind


@pytest.mark.parametrize("kind", NAME_TYPES)
def test_a_new_lock_table_uses_the_types_its_target_accepts(kind):
    server = Server(exists=False)
    assert _store(server, kind).ensure() is True
    (table,) = [sql for sql in server.ran if "CREATE TABLE" in sql]
    for name, length in locks.NAME_COLUMNS:
        assert f",{name} {NAME_TYPES[kind]}({length}) NOT NULL" in table
    assert ("nvarchar" in table) is (NAME_TYPES[kind] == "nvarchar")
    assert "Repo varchar(400) NOT NULL" in table and "Note varchar(400) NULL" in table


def test_an_existing_warehouse_lock_table_is_left_alone():
    server = Server(refuse={"ALTER": Exception("nvarchar is not supported here")})
    store = _store(server, "fabric_warehouse")
    assert store.ensure() is False
    assert store.warnings == []
    assert server.ran == [locks.TABLE_EXISTS]


@pytest.mark.parametrize("exists", [False, True])
def test_checkout_on_a_warehouse_never_sends_an_nvarchar_column(tmp_path, monkeypatch, exists):
    server = Server(exists=exists)
    result = _cli(tmp_path, monkeypatch, server, "fabric_warehouse", "--json", "checkout", "dbo.vNew", "--type", "view")
    assert result.exit_code == 0, result.output
    answer = json.loads(result.output)
    assert answer["ok"] and answer["warnings"] == [] and answer["created_lock_table"] is not exists
    assert not [sql for sql in server.changes if "nvarchar" in sql]
    assert any(sql.startswith("INSERT INTO sqlsc.ObjectLock") for sql in server.ran)


@pytest.mark.parametrize("kind", TRANSACTIONAL_KINDS)
def test_other_targets_convert_in_one_transaction_and_then_the_trigger(kind):
    server = Server(trigger=(OLD_GUARD, 1, 1, 1), indexes=[INDEX_ROW])
    store = _store(server, kind)
    assert store.ensure() is False
    assert store.warnings == []
    assert [sql.split("[ObjectLock]")[0] for sql in server.changes[:1]] == ["DROP INDEX [IX_Key] ON [sqlsc]."]
    assert len([sql for sql in server.changes if "ALTER COLUMN" in sql and " nvarchar(" in sql]) == 3
    assert server.changes[-1] == GUARD_SQL
    assert (server.commits, server.rollbacks, server.autocommit) == (1, 0, True)


# --- refusals, by number ----------------------------------------------------------------------


@pytest.mark.parametrize("number", [229, 262, 300, 1088, 2104, 3701, 4902, 15151])
def test_a_refusal_is_recognised_by_number_in_any_language(number):
    assert "permission" not in str(denied(number)).lower()
    assert is_permission_error(denied(number))


@pytest.mark.parametrize("number", [102, 1205, 5074, 10880, 37010])
def test_other_errors_are_not_refusals(number):
    assert not is_permission_error(denied(number))


@pytest.mark.parametrize(
    ("statement", "number"),
    [("ALTER TABLE", 1088), ("ALTER TABLE", 4902), ("DROP INDEX", 3701), ("DROP STATISTICS", 3701)],
)
def test_a_refused_conversion_rolls_back_and_warns(monkeypatch, statement, number):
    server = Server(indexes=[INDEX_ROW], refuse={statement: denied(number)})
    if statement == "DROP STATISTICS":
        answer = server._answer
        monkeypatch.setattr(
            server,
            "_answer",
            lambda sql: [("ST_Name", "ObjectName", None)] if sql == locks.LOCK_STATISTICS_SQL else answer(sql),
        )
    store = _store(server, "sql_server")
    assert store.ensure() is False
    assert store.warnings == [NVARCHAR_PERMISSION_WARNING]
    assert (server.commits, server.rollbacks, server.autocommit) == (0, 1, True)


def test_any_other_failure_rolls_back_and_is_raised():
    server = Server(indexes=[INDEX_ROW], refuse={"ALTER TABLE": denied(5074)})
    store = _store(server, "sql_server")
    with pytest.raises(Exception, match="5074"):
        store.ensure()
    assert store.warnings == []
    assert (server.commits, server.rollbacks, server.autocommit) == (0, 1, True)


@pytest.mark.parametrize("number", [262, 2104, 15151])
def test_a_refused_trigger_rewrite_keeps_the_columns_and_warns(number):
    server = Server(trigger=(OLD_GUARD, 1, 1, 0), refuse={"CREATE OR ALTER TRIGGER": denied(number)})
    store = _store(server, "sql_server")
    assert store.ensure() is False
    assert store.warnings == [TRIGGER_PERMISSION_WARNING]
    assert (server.commits, server.rollbacks) == (1, 0)


def test_checkout_goes_on_after_a_refusal_it_only_knows_by_number(tmp_path, monkeypatch):
    server = Server(refuse={"ALTER TABLE": denied(1088)})
    result = _cli(tmp_path, monkeypatch, server, "sql_server", "--json", "checkout", "dbo.vNew", "--type", "view")
    assert result.exit_code == 0, result.output
    answer = json.loads(result.output)
    assert answer["warnings"] == [NVARCHAR_PERMISSION_WARNING]
    assert [item["name"] for item in answer["checked_out"]] == ["vNew"]


# --- a guard trigger this login cannot read ---------------------------------------------------


def test_a_trigger_the_login_cannot_see_is_reported_when_the_columns_change():
    server = Server(trigger=HIDDEN_TRIGGER)
    store = _store(server, "sql_server")
    assert store.ensure() is False
    assert store.warnings == [TRIGGER_PERMISSION_WARNING]
    assert len([sql for sql in server.changes if "ALTER COLUMN" in sql]) == 3
    assert GUARD_SQL not in server.ran


@pytest.mark.parametrize("name_type", ["varchar", "nvarchar"])
def test_a_trigger_without_a_readable_definition_is_reported(name_type):
    server = Server(name_type=name_type, trigger=ENCRYPTED_TRIGGER)
    store = _store(server, "sql_server")
    assert store.ensure() is False
    assert store.warnings == [TRIGGER_PERMISSION_WARNING]


@pytest.mark.parametrize("rights", [(1, 1), (1, 0), (0, 1)])
def test_no_trigger_is_believed_from_a_login_that_would_see_it(rights):
    server = Server(trigger=(None, 0, *rights))
    store = _store(server, "sql_server")
    assert store.ensure() is False
    assert store.warnings == []


def test_a_converted_table_does_not_warn_on_every_checkout():
    """Without the right to see database triggers, "none" and "hidden" look the same. Only
    the run that changes the columns can leave an old trigger behind, so only it says so."""
    server = Server(name_type="nvarchar", trigger=HIDDEN_TRIGGER)
    store = _store(server, "sql_server")
    assert store.ensure() is False
    assert store.warnings == [] and server.changes == []


def test_a_refused_conversion_does_not_also_warn_about_the_trigger():
    server = Server(trigger=HIDDEN_TRIGGER, refuse={"ALTER TABLE": denied(1088)})
    store = _store(server, "sql_server")
    store.ensure()
    assert store.warnings == [NVARCHAR_PERMISSION_WARNING]


def test_checkout_prints_the_trigger_warning(tmp_path, monkeypatch):
    server = Server(trigger=HIDDEN_TRIGGER)
    args = ("checkout", "dbo.vNew", "--type", "view")
    answer = json.loads(_cli(tmp_path, monkeypatch, server, "azure_sql", "--json", *args).output)
    assert answer["ok"] and answer["warnings"] == [TRIGGER_PERMISSION_WARNING]
    shown = _cli(tmp_path, monkeypatch, server, "azure_sql", *args)
    assert shown.exit_code == 0
    assert "sqlsc_guard" in shown.output + shown.stderr


def test_guard_install_reports_the_conversion_it_could_not_do(tmp_path, monkeypatch):
    server = Server(refuse={"ALTER TABLE": denied(1088)})
    result = _cli(tmp_path, monkeypatch, server, "sql_server", "--json", "guard", "install")
    assert result.exit_code == 0, result.output
    answer = json.loads(result.output)
    assert answer["installed"] is True
    assert answer["warnings"] == [NVARCHAR_PERMISSION_WARNING]
    shown = _cli(tmp_path, monkeypatch, server, "sql_server", "guard", "install")
    assert "ALTER permission was denied" in " ".join((shown.output + shown.stderr).split())


def test_guard_install_does_not_warn_about_the_trigger_it_just_replaced(tmp_path, monkeypatch):
    server = Server(trigger=ENCRYPTED_TRIGGER)
    result = _cli(tmp_path, monkeypatch, server, "sql_server", "--json", "guard", "install")
    assert result.exit_code == 0, result.output
    answer = json.loads(result.output)
    assert answer["installed"] is True and answer["warnings"] == []
    assert server.ran.count(GUARD_SQL) == 1


# --- indexes and statistics that name a column in a filter or under another name --------------


def test_a_filter_that_reads_a_changing_column_is_rebuilt_too():
    columns = [LockColumn("LockedBy", "varchar", 256, False)]
    where = "([LockedBy]<>'')"
    index = IndexArtifact("IX_Repo", "IX_Repo", "index", "NONCLUSTERED", (IndexedColumn("Repo"),), where)
    statements = migration_statements(columns, indexes=[index], statistics=[StatisticArtifact("ST", ("Repo",), where)])
    assert statements == (
        "DROP INDEX [IX_Repo] ON [sqlsc].[ObjectLock]",
        "DROP STATISTICS [sqlsc].[ObjectLock].[ST]",
        "ALTER TABLE [sqlsc].[ObjectLock] ALTER COLUMN [LockedBy] nvarchar(256) NOT NULL",
        f"CREATE STATISTICS [ST] ON [sqlsc].[ObjectLock] ([Repo]) WHERE {where}",
        f"CREATE NONCLUSTERED INDEX [IX_Repo] ON [sqlsc].[ObjectLock] ([Repo] ASC) WHERE {where}",
    )


def test_a_disabled_key_is_disabled_under_the_name_it_was_recreated_with():
    columns = [LockColumn("SchemaName", "varchar", 128, False)]
    key = IndexArtifact("PK", "PK_old", "primary_key", "CLUSTERED", (IndexedColumn("SchemaName"),), disabled=True)
    assert "ALTER INDEX [PK] ON [sqlsc].[ObjectLock] DISABLE" in migration_statements(columns, indexes=[key])


@pytest.mark.parametrize("number", [24556, 24706])
def test_warehouse_overlapping_checkouts_only_one_commit(number):
    # Both see a free key. Interleave B just before A commits. Only writes to
    # the same existing row conflict in this model; plain inserts both stick.
    committed = []
    version = 0
    key = locks.key_from_name("view", "dbo.vNew")

    class Snapshot(Server):
        def __init__(self):
            super().__init__()
            self.pending = []
            self.updated = False

        def execute(self, sql, *params):
            if sql == locks.GATE_READ:
                assert not self.autocommit
                self.snapshot = version
            if sql == "UPDATE sqlsc.LockGate SET TurnNumber = 1 - TurnNumber":
                assert not self.autocommit
                self.updated = True
            if sql.startswith("INSERT INTO sqlsc.ObjectLock"):
                assert not self.autocommit
                self.pending.append(params)
            super().execute(sql, *params)
            if sql == locks.KEY_COUNT:
                self.rows = [(len(committed),)]
            elif "FROM sqlsc.ObjectLock" in sql:
                assert "UPDLOCK" not in sql
                self.rows = committed.copy()
            return self

        def commit(self):
            nonlocal version
            if self is a and not committed:
                assert checkout(b, "bob") == ([key], [])
            if self.updated:
                if version != self.snapshot:
                    raise Exception(f"update conflict ({number})")
                version += 1
            committed.extend(self.pending)
            super().commit()

        def rollback(self):
            self.pending.clear()
            super().rollback()

    def checkout(conn, who):
        return _store(conn, "fabric_warehouse").acquire([key, key], repo="r", who=who, note=None)

    a, b = Snapshot(), Snapshot()
    with pytest.raises(locks.LockError, match="retry"):
        checkout(a, "alice")
    assert a.rollbacks == b.commits == 1
    assert a.autocommit and b.autocommit
    assert [row[4] for row in committed] == ["bob"]
    granted, conflicts = checkout(Snapshot(), "alice")
    assert not granted and [lock.locked_by for lock in conflicts] == ["bob"]


@pytest.mark.parametrize("release", [True, False])
@pytest.mark.parametrize("broken_gate", [True, False])
def test_warehouse_fails_closed_on_missing_gate_row_or_duplicate_locks(release, broken_gate):
    class Broken(Server):
        def _answer(self, sql):
            if broken_gate and sql == locks.GATE_READ:
                return []
            if "FROM sqlsc.ObjectLock" in sql:
                return [("r", "view", "dbo", "vNew", owner, "login", None, None) for owner in ("bob", "alice")]
            return super()._answer(sql)

    server = Broken()
    store = _store(server, "fabric_warehouse")
    keys = [locks.key_from_name("view", "dbo.vNew")]
    with pytest.raises(locks.LockError, match="LockGate" if broken_gate else "Duplicate"):
        if release:
            store.release(keys, repo="r", who="alice")
        else:
            store.acquire(keys, repo="r", who="alice", note=None)
    assert server.rollbacks == 1 and server.autocommit
    assert not any(sql.startswith(("DELETE", "INSERT")) for sql in server.ran)
    assert (locks.GATE_UPDATE in server.ran) is not broken_gate


@pytest.mark.parametrize("release", [True, False])
def test_warehouse_respects_case_insensitive_delete_predicate(release):
    class Insensitive(Server):
        def _answer(self, sql):
            if sql == locks.KEY_COUNT:
                return [(2 if release else 1,)]
            if "FROM sqlsc.ObjectLock" in sql:
                rows = [("r", "view", "dbo", "Foo", "bob", "login", None, None)]
                if release:
                    rows.append(("r", "view", "dbo", "foo", "alice", "login", None, None))
                return rows
            return super()._answer(sql)

    server = Insensitive()
    store = _store(server, "fabric_warehouse")
    keys = [locks.key_from_name("view", "dbo.foo")]
    with pytest.raises(locks.LockError, match="Ambiguous"):
        if release:
            store.release(keys, repo="r", who="alice")
        else:
            store.acquire(keys, repo="r", who="alice", note=None)
    assert not any(sql.startswith(("DELETE", "INSERT")) for sql in server.ran)
    assert server.rollbacks == 1


@pytest.mark.parametrize("number", [24556, 24706, 229])
def test_rollback_failure_preserves_original_warehouse_error(number):
    original = denied(number)

    class BrokenRollback(Server):
        def rollback(self):
            raise RuntimeError("secondary rollback error")

    server = BrokenRollback(refuse={locks.GATE_UPDATE: original})
    store = _store(server, "fabric_warehouse")
    with pytest.raises(Exception) as caught:
        store.release([], repo="r", who="alice")
    if number == 229:
        assert caught.value is original
    else:
        assert isinstance(caught.value, locks.LockError) and caught.value.__cause__ is original
        assert "retry only the lock operation" in str(caught.value)
    # Never turn autocommit back on after a failed rollback: that could commit pending work.
    assert not server.autocommit
