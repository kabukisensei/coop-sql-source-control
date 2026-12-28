"""checkout, checkin, locks and the edit guard."""

from __future__ import annotations

import json
import uuid

import pytest
from click.testing import CliRunner

from coop_sqlsc.cli import main
from coop_sqlsc.config import build_target, load
from coop_sqlsc.locks import GUARD_EVENTS, GUARD_SQL, LockError, check_lock_target, key_from_name
from coop_sqlsc.objects import ObjectKey

from .conftest import SAMPLE, connect
from .test_integration import link, sqlsc
from .test_phase2 import git

# --- units ----------------------------------------------------------------------------------


def test_new_object_keys_default_to_dbo():
    assert key_from_name("view", "vNew") == ObjectKey("view", "dbo", "vNew")
    assert key_from_name("procedure", "[sales].[usp_X]") == ObjectKey("procedure", "sales", "usp_X")
    assert key_from_name("schema", "[audit]") == ObjectKey("schema", "", "audit")


def test_lakehouse_cannot_hold_locks():
    lake = build_target("lake", {"kind": "fabric_lakehouse", "server": "x.fabric.microsoft.com", "database": "L"})
    with pytest.raises(LockError, match="locks: target:"):
        check_lock_target(lake, configured=False)
    check_lock_target(build_target("wh", {"kind": "fabric_warehouse", "server": "x", "database": "W"}), configured=True)


def test_locks_section_is_read(tmp_path):
    (tmp_path / "sqlsc.yml").write_text("target: dev\nlocks:\n  target: shared\n  repo: sales\n")
    cfg = load(tmp_path)
    assert (cfg.lock_target, cfg.lock_repo) == ("shared", "sales")


def test_lakehouse_checkout_explains_where_locks_go(tmp_path):
    (tmp_path / "sqlsc.yml").write_text(
        "target: lake\ntargets:\n  lake:\n    kind: fabric_lakehouse\n    server: x.fabric.microsoft.com\n"
        "    database: L\n"
    )
    (tmp_path / "database" / "Views").mkdir(parents=True)
    (tmp_path / "database" / "Views" / "dbo.v.sql").write_text("CREATE VIEW dbo.v AS SELECT 1 AS x\n")
    result = CliRunner().invoke(main, ["--json", "--config", str(tmp_path / "sqlsc.yml"), "checkout", "dbo.v"])
    assert result.exit_code == 2
    error = json.loads(result.output)["error"]
    assert error["kind"] == "locks" and "cannot hold the lock table" in error["message"]


# --- against a live SQL Server ----------------------------------------------------------------


def as_user(config, who: str, *args: str) -> dict:
    return sqlsc(config, *args, "--as", who)


@pytest.mark.integration
def test_checkout_conflicts_status_commit_and_checkin(tmp_path, server, make_db):
    db = make_db(SAMPLE.read_text())
    config = link(tmp_path, server, db)
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "dev@example.com")
    git(tmp_path, "config", "user.name", "Dev")
    sqlsc(config, "commit", "-m", "Initial script")

    first = as_user(config, "alice@example.com", "checkout", "sales.vCustomerTotals", "-m", "adding order count")
    assert first["ok"] and first["created_lock_table"]
    assert [o["object"] for o in first["checked_out"]] == ["[sales].[vCustomerTotals]"]

    clash = as_user(config, "bob@example.com", "checkout", "vCustomerTotals", "sales.usp_GetCustomer")
    assert not clash["ok"]
    assert [c["locked_by"] for c in clash["conflicts"]] == ["alice@example.com"]
    assert [o["object"] for o in clash["checked_out"]] == ["[sales].[usp_GetCustomer]"]
    again = as_user(config, "ALICE@example.com", "checkout", "sales.vCustomerTotals")  # case-insensitive owner
    assert again["ok"]

    listed = as_user(config, "bob@example.com", "locks")
    assert {(lock["object"], lock["locked_by"]) for lock in listed["locks"]} == {
        ("[sales].[vCustomerTotals]", "alice@example.com"),
        ("[sales].[usp_GetCustomer]", "bob@example.com"),
    }
    assert [lock["object"] for lock in as_user(config, "bob@example.com", "locks", "--mine")["locks"]] == [
        "[sales].[usp_GetCustomer]"
    ]

    # Both edit the shared database; the lock table itself never shows up as a change.
    conn = connect(server, db)
    cur = conn.cursor()
    cur.execute(
        "ALTER VIEW sales.vCustomerTotals AS SELECT c.CustomerID, SUM(o.Amount) AS Total, COUNT(*) AS Orders "
        "FROM sales.Customer AS c JOIN sales.[Order] AS o ON o.CustomerID = c.CustomerID GROUP BY c.CustomerID"
    )
    cur.execute("CREATE VIEW dbo.vLoose AS SELECT 1 AS One")
    status = as_user(config, "bob@example.com", "status")
    owners = {c["object"]: c["locked_by"] for c in status["changes"]}
    assert owners == {"[sales].[vCustomerTotals]": "alice@example.com", "[dbo].[vLoose]": None}

    # Bob's commit leaves Alice's view alone.
    bobs = as_user(config, "bob@example.com", "commit", "-m", "Bob's work")
    assert [f["object"] for f in bobs["files"]] == ["[dbo].[vLoose]"]
    assert [s["object"] for s in bobs["skipped"]] == ["[sales].[vCustomerTotals]"]

    # Alice checks in: her view is committed and released.
    done = as_user(config, "alice@example.com", "checkin", "-m", "Order count")
    assert done["ok"] and done["commit"]
    assert [f["object"] for f in done["files"]] == ["[sales].[vCustomerTotals]"]
    assert [r["object"] for r in done["released"]] == ["[sales].[vCustomerTotals]"]
    assert git(tmp_path, "log", "-1", "--format=%s") == "Order count"
    assert git(tmp_path, "show", "--name-only", "--format=", "HEAD") == "database/Views/sales.vCustomerTotals.sql"
    assert [lock["object"] for lock in sqlsc(config, "locks")["locks"]] == ["[sales].[usp_GetCustomer]"]

    # Releasing someone else's checkout takes --force.
    refused = as_user(config, "alice@example.com", "unlock", "sales.usp_GetCustomer")
    assert not refused["ok"] and refused["refused"][0]["locked_by"] == "bob@example.com"
    forced = as_user(config, "alice@example.com", "unlock", "sales.usp_GetCustomer", "--force")
    assert forced["ok"] and sqlsc(config, "locks")["locks"] == []
    assert sqlsc(config, "status")["changes"] == []


@pytest.mark.integration
def test_a_person_checks_in_what_their_agent_checked_out(tmp_path, server, make_db):
    config = link(tmp_path, server, make_db(SAMPLE.read_text()))
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "alice@example.com")
    git(tmp_path, "config", "user.name", "Alice")
    sqlsc(config, "commit", "-m", "Initial script")

    agent = as_user(config, "coop-agent:alice@example.com", "checkout", "sales.vCustomerTotals", "-m", "task 12")
    assert agent["ok"]
    assert not as_user(config, "bob@example.com", "checkout", "sales.vCustomerTotals")["ok"]
    mine = as_user(config, "alice@example.com", "checkout", "sales.Customer")
    assert not as_user(config, "coop-agent:alice@example.com", "checkout", "sales.Customer")["ok"]
    assert mine["ok"]

    status = sqlsc(config, "status")
    assert {lock["object"]: lock["mine"] for lock in status["locks"]} == {
        "[sales].[vCustomerTotals]": True,
        "[sales].[Customer]": True,
    }

    done = sqlsc(config, "checkin", "--no-commit")
    assert {r["object"] for r in done["released"]} == {"[sales].[vCustomerTotals]", "[sales].[Customer]"}
    assert sqlsc(config, "locks")["locks"] == []


@pytest.mark.integration
def test_checkout_of_a_new_object_needs_its_type(tmp_path, server, make_db):
    config = link(tmp_path, server, make_db(SAMPLE.read_text()))
    result = CliRunner().invoke(main, ["--json", "--config", str(config), "checkout", "sales.vNotYet"])
    assert result.exit_code == 2 and json.loads(result.output)["error"]["kind"] == "not_found"
    ok = as_user(config, "alice@example.com", "checkout", "sales.vNotYet", "--type", "view")
    assert ok["checked_out"] == [{"object": "[sales].[vNotYet]", "type": "view", "schema": "sales", "name": "vNotYet"}]
    undo = as_user(config, "alice@example.com", "checkin", "--no-commit")
    assert undo["commit"] is None and [r["object"] for r in undo["released"]] == ["[sales].[vNotYet]"]


@pytest.mark.integration
def test_locks_can_live_in_another_database(tmp_path, server, make_db):
    work, shared = make_db(SAMPLE.read_text()), make_db()
    config = link(tmp_path, server, work)
    text = config.read_text().replace("targets:\n", "locks:\n  target: shared\n  repo: sales-db\ntargets:\n")
    text += (
        "  shared:\n    kind: sql_server\n"
        f"    server: '{server}'\n    database: {shared}\n    auth: sql\n    user: sa\n"
        "    trust_server_certificate: true\n"
    )
    config.write_text(text)
    result = as_user(config, "alice@example.com", "checkout", "sales.Customer")
    assert result["lock_target"]["name"] == "shared" and result["repo"] == "sales-db"
    row = connect(server, shared).cursor().execute("SELECT Repo, ObjectName FROM sqlsc.ObjectLock").fetchall()
    assert [tuple(r) for r in row] == [("sales-db", "Customer")]
    guard = CliRunner().invoke(main, ["--json", "--config", str(config), "guard", "install"])
    assert guard.exit_code == 2 and "only works when locks live" in json.loads(guard.output)["error"]["message"]


@pytest.mark.integration
def test_guard_stops_other_logins_changing_a_checked_out_object(tmp_path, server, make_db):
    db = make_db(SAMPLE.read_text())
    config = link(tmp_path, server, db)
    login, password = f"sqlsc_bob_{uuid.uuid4().hex[:6]}", "Bob_Pw_" + uuid.uuid4().hex[:10] + "!"
    admin = connect(server, db)
    admin.cursor().execute(f"CREATE LOGIN [{login}] WITH PASSWORD = '{password}', CHECK_POLICY = OFF")
    try:
        admin.cursor().execute(f"CREATE USER [{login}] FOR LOGIN [{login}]; ALTER ROLE db_owner ADD MEMBER [{login}]")
        assert sqlsc(config, "guard", "install")["installed"] is True
        assert sqlsc(config, "status")["changes"][0]["action"] == "new"  # the guard is not scripted
        checked_out = ("sales.vCustomerTotals", "sales.Customer", "sales.trCustomer_Touch")
        as_user(config, "alice@example.com", "checkout", *checked_out)

        import pyodbc

        from coop_sqlsc.connect import pick_driver

        bob = pyodbc.connect(
            f"Driver={{{pick_driver(pyodbc.drivers())}}};Server={server};Database={db};UID={login};PWD={password};"
            "Encrypt=yes;TrustServerCertificate=yes;",
            autocommit=True,
        )
        with pytest.raises(pyodbc.Error, match="checked out by alice@example.com"):
            bob.cursor().execute("ALTER VIEW sales.vCustomerTotals AS SELECT 1 AS CustomerID, 0 AS Total")
        # sp_rename raises RENAME, not ALTER_VIEW (#117): a rename would orphan alice's checkout.
        with pytest.raises(pyodbc.Error, match="checked out by alice@example.com"):
            bob.cursor().execute("EXEC sp_rename 'sales.vCustomerTotals', 'vRenamedByBob'")
        exists = "SELECT OBJECT_ID('sales.vCustomerTotals'), OBJECT_ID('sales.vRenamedByBob')"
        found, renamed = admin.cursor().execute(exists).fetchone()
        assert found is not None and renamed is None
        # A column, index or trigger rename changes the checked-out table or trigger too.
        for rename in (
            "EXEC sp_rename 'sales.Customer.Notes', 'Remarks', 'COLUMN'",
            "EXEC sp_rename 'sales.Customer.IX_Customer_Active', 'IX_RenamedByBob', 'INDEX'",
            "EXEC sp_rename 'sales.trCustomer_Touch', 'trRenamedByBob'",
        ):
            with pytest.raises(pyodbc.Error, match="checked out by alice@example.com"):
                bob.cursor().execute(rename)
        assert admin.cursor().execute("SELECT COL_LENGTH('sales.Customer', 'Notes')").fetchone()[0] is not None
        # A column that only shares a checked-out object's name is not that object.
        bob.cursor().execute("CREATE TABLE sales.Scratch (vCustomerTotals int)")
        bob.cursor().execute("EXEC sp_rename 'sales.Scratch.vCustomerTotals', 'Renamed', 'COLUMN'")
        bob.cursor().execute("DROP TABLE sales.Scratch")
        bob.cursor().execute("ALTER VIEW sales.vAllTotals AS SELECT SUM(Total) AS Total FROM sales.vCustomerTotals")
        bob.close()
        # The login that checked it out may change it, and rename it.
        admin.cursor().execute("ALTER VIEW sales.vCustomerTotals AS SELECT 1 AS CustomerID, 0 AS Total")
        admin.cursor().execute("EXEC sp_rename 'sales.vCustomerTotals', 'vRenamedByAlice'")
        admin.cursor().execute("EXEC sp_rename 'sales.vRenamedByAlice', 'vCustomerTotals'")
        admin.cursor().execute("EXEC sp_rename 'sales.Customer.Notes', 'Remarks', 'COLUMN'")
        admin.cursor().execute("EXEC sp_rename 'sales.Customer.Remarks', 'Notes', 'COLUMN'")
        assert sqlsc(config, "guard", "remove")["installed"] is False
    finally:
        admin.cursor().execute(f"DROP USER IF EXISTS [{login}]")
        admin.close()
        master = connect(server, "master")
        for (spid,) in (
            master.cursor()
            .execute("SELECT session_id FROM sys.dm_exec_sessions WHERE login_name = ?", login)
            .fetchall()
        ):
            master.cursor().execute(f"KILL {spid}")  # the driver pools bob's connection
        master.cursor().execute(f"DROP LOGIN [{login}]")
        master.close()


def test_the_guard_listens_for_sp_rename():
    """sp_rename raises the RENAME event, not ALTER_TABLE or ALTER_VIEW (#117)."""
    events = [e.strip() for e in GUARD_EVENTS.split(",")]
    assert "RENAME" in events
    assert f"FOR {GUARD_EVENTS}\n" in GUARD_SQL


def test_the_guard_reads_a_renamed_column_as_its_table():
    """A column rename's ObjectName is the column and TargetObjectName its table (#117)."""
    assert "WHEN @type IN (N'INDEX', N'COLUMN', N'STATISTICS')" in GUARD_SQL
