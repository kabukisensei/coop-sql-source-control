"""Where checkouts are kept, and saying early when there is nowhere to keep them.

A Synapse serverless pool or a Lakehouse endpoint cannot hold the checkout table. With no
`locks: target:` in sqlsc.yml, status and Refresh worked, and the only trace was a line
of text among the warnings; then `commit` stopped with "Not committed: Checkouts could
not be read". The commit guard is right and has not changed. What is new:

- `status --json` has a `checkouts` object that says why the checkouts are or are not
  known: `ok`, `not_configured`, `unreachable`, `access_denied` or `sign_in_required`.
- `init` says, for such a kind, that Commit will be blocked until a shared checkout
  database is configured, and `--locks-server` / `--locks-database` write one.

Nothing here connects anywhere: the working database is faked, and the checkout database
is the real `open_connection` over a faked driver and a faked Azure credential.
"""

from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import config, connect
from coop_sqlsc.catalog import CatalogResult
from coop_sqlsc.objects import ObjectKey

from . import entra_samples as samples

SERVER = "<server>.database.windows.net"
SERVERLESS = "<workspace>-ondemand.sql.azuresynapse.net"
VIEW = ObjectKey("view", "dbo", "vSales")
VIEW_SQL = "CREATE VIEW dbo.vSales AS SELECT 1 AS n;\nGO\n"
CANNOT_HOLD = (
    "'dev' is a Synapse serverless SQL pool and cannot hold the lock table. Add `locks: target: <name>` to "
    "sqlsc.yml naming an Azure SQL, SQL Server or Fabric Warehouse target the whole team can reach."
)
# What `commit` has always said when the checkouts cannot be read: the text around the reason.
NOT_COMMITTED = (
    "Not committed: {reason} Fix the connection (or `locks:` in sqlsc.yml) and run again; "
    "--force commits without consulting checkouts. Nothing was changed in the files."
)


class DriverError(Exception):
    """Stands in for pyodbc.Error."""


class Database:
    """A connection to a faked database. `lock_table` is its sqlsc.ObjectLock: None when the
    table does not exist yet, a list of rows when it does, or an exception a read raises."""

    def __init__(self, lock_table=None):
        self.lock_table = lock_table
        self.asked: list[str] = []
        self.last = ""

    def cursor(self):
        return self

    def execute(self, sql, *params):
        self.asked.append(sql)
        self.last = sql
        if isinstance(self.lock_table, Exception) and "ObjectLock" in sql:
            raise self.lock_table
        return self

    def fetchone(self):
        return (0 if self.lock_table is None else 1,)

    def fetchall(self):
        return list(self.lock_table or [])

    def close(self):
        pass


class World:
    """The working database, faked whole, and what was asked of whom."""

    def __init__(self):
        self.objects: dict[ObjectKey, str] = {VIEW: VIEW_SQL}
        self.opened: list[str] = []
        self.read_from: list[str] = []
        self.lock_database: Database | None = None  # set: the checkout database answers like this


@pytest.fixture
def world(monkeypatch):
    """Targets named `dev` are the working database (faked). Any other target is the
    checkout database: `world.lock_database` when set, else the real open_connection, which
    the tests point at a faked driver and credential."""
    made = World()

    def open_connection(target):
        made.opened.append(target.name)
        if target.name == "dev":
            return Database()
        if made.lock_database is not None:
            return made.lock_database
        return connect.open_connection(target)

    def read_database(conn, target):
        made.read_from.append(target.name)
        return CatalogResult(dict(made.objects), [])

    monkeypatch.setattr(cli_mod, "open_connection", open_connection)
    monkeypatch.setattr(cli_mod, "read_database", read_database)
    return made


def fake_driver(monkeypatch, sqlstate: str = "08001", says: str = "no driver message") -> None:
    module = types.ModuleType("pyodbc")
    module.Error = DriverError
    module.pooling = True
    module.drivers = lambda: ["ODBC Driver 18 for SQL Server"]

    def refuse(*args, **kwargs):
        raise DriverError(sqlstate, says)

    module.connect = refuse
    monkeypatch.setitem(sys.modules, "pyodbc", module)


def fake_credential(monkeypatch, *, fails_with: str | None = None) -> None:
    class Token:
        token = samples.SENTINEL_TOKEN
        expires_on = 4102444800

    class Credential:
        def __init__(self, **kwargs):
            pass

        def get_token(self, *scopes, **kwargs):
            if fails_with is not None:
                raise RuntimeError(fails_with)
            return Token()

    monkeypatch.setattr("azure.identity.DefaultAzureCredential", Credential)
    monkeypatch.setattr(connect, "_tokens", {})


def write_config(
    root: Path, *, kind: str = "synapse_serverless", locks: str = "", lock_kind: str = "azure_sql"
) -> None:
    text = (
        "folder: database\nlayout: type\ntarget: dev\ntargets:\n"
        f"  dev:\n    kind: {kind}\n    server: '{SERVERLESS}'\n    database: Sales\n    auth: entra\n"
        f"  shared:\n    kind: {lock_kind}\n    server: '{SERVER}'\n    database: Checkouts\n    auth: entra\n"
    )
    if locks:
        text += f"locks:\n  target: {locks}\n  repo: sales-db\n"
    (root / "sqlsc.yml").write_text(text, encoding="utf-8")


def run(root: Path, *args: str, as_json: bool = True):
    start = ["--json"] if as_json else []
    return CliRunner().invoke(cli_mod.main, [*start, "--config", str(root / "sqlsc.yml"), *args])


def status(root: Path) -> dict:
    """Verify the additive settings fields before checking the original exact JSON shape."""
    answer = status_with_settings(root)
    checkouts = answer["checkouts"]
    cfg = config.load(config_path=root / "sqlsc.yml")
    assert checkouts.pop("configured") is bool(cfg.lock_target)
    name = checkouts["lock_target"]
    if name in cfg.target_names():
        target = cfg.target(name, lookup=False)
        for field in ("kind", "server", "database"):
            assert checkouts.pop(field) == getattr(target, field)
    return answer


def status_with_settings(root: Path) -> dict:
    result = run(root, "status", "--as", "ada@example.com")
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def git_repo(root: Path) -> None:
    git(root, "init", "-q")
    git(root, "config", "user.email", "ada@example.com")
    git(root, "config", "user.name", "Ada")


# --- not configured ----------------------------------------------------------------------------


def test_a_serverless_target_with_no_checkout_database_is_not_configured(tmp_path, world):
    write_config(tmp_path)
    answer = status(tmp_path)
    assert answer["checkouts"] == {"state": "not_configured", "lock_target": None, "message": CANNOT_HOLD}
    # What was there before is there still, word for word.
    assert f"Checkouts could not be read: {CANNOT_HOLD}" in answer["warnings"]
    assert answer["locks"] == [] and answer["summary"] == {"new": 1, "changed": 0, "deleted": 0}
    assert world.opened == ["dev"], "no checkout database was looked for, and none was guessed"


def test_status_in_text_still_prints_the_warning_it_printed(tmp_path, world):
    write_config(tmp_path)
    result = run(tmp_path, "status", as_json=False)
    assert result.exit_code == 0, result.output
    said = " ".join(result.stderr.split())
    assert f"! Checkouts could not be read: {CANNOT_HOLD}" in said


def test_commit_still_refuses_with_the_same_message_and_exit_code(tmp_path, world):
    """The guard is not this change's to touch: same kind, same words, same exit code, and
    --force still means what it meant."""
    write_config(tmp_path)
    git_repo(tmp_path)
    result = run(tmp_path, "commit", "-m", "first", "--as", "ada@example.com")
    assert result.exit_code == 2, result.output
    answer = json.loads(result.stdout)
    assert answer == {
        "ok": False,
        "error": {
            "kind": "locks",
            "message": NOT_COMMITTED.format(reason=f"Checkouts could not be read: {CANNOT_HOLD}"),
        },
    }
    assert not (tmp_path / "database" / "Views").exists(), "nothing was written"
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, check=False).returncode != 0
    forced = run(tmp_path, "commit", "-m", "first", "--force", "--as", "ada@example.com")
    assert forced.exit_code == 0, forced.output
    assert json.loads(forced.stdout)["commit"], "--force is still the deliberate way past it"


def test_a_lakehouse_is_the_same(tmp_path, world):
    write_config(tmp_path, kind="fabric_lakehouse")
    found = status(tmp_path)["checkouts"]
    assert (found["state"], found["lock_target"]) == ("not_configured", None)
    assert found["message"].startswith("'dev' is a Fabric Lakehouse SQL endpoint and cannot hold the lock table.")


def test_a_locks_target_that_does_not_exist_is_not_configured(tmp_path, world):
    write_config(tmp_path, locks="nowhere")
    found = status(tmp_path)["checkouts"]
    assert (found["state"], found["lock_target"]) == ("not_configured", "nowhere")
    assert found["message"] == "There is no target called 'nowhere'. Known targets: dev, shared."
    assert world.opened == ["dev"]


def test_a_locks_target_that_cannot_hold_the_table_is_not_configured(tmp_path, world):
    write_config(tmp_path, locks="shared", lock_kind="fabric_lakehouse")
    found = status(tmp_path)["checkouts"]
    assert (found["state"], found["lock_target"]) == ("not_configured", "shared")
    assert found["message"].startswith("The locks target 'shared' cannot hold the lock table.")
    assert world.opened == ["dev"]


# --- a configured checkout database that does not answer -----------------------------------------


def test_a_checkout_database_that_cannot_be_connected_to_is_unreachable(tmp_path, world, monkeypatch):
    write_config(tmp_path, locks="shared")
    fake_credential(monkeypatch)
    fake_driver(monkeypatch, "08001", "TCP Provider: A network-related error occurred. Login timeout expired")
    answer = status(tmp_path)
    found = answer["checkouts"]
    assert list(found) == ["state", "lock_target", "message"], "no Entra code, so no `code`"
    assert (found["state"], found["lock_target"]) == ("unreachable", "shared")
    assert found["message"].startswith(f"Could not connect to Azure SQL Database 'shared' ({SERVER}): the server did")
    assert f"Checkouts could not be read from 'shared': {found['message']}" in answer["warnings"]
    assert samples.SENTINEL_TOKEN not in json.dumps(answer)


def test_a_firewall_in_front_of_the_checkout_database_is_unreachable(tmp_path, world, monkeypatch):
    write_config(tmp_path, locks="shared")
    fake_credential(monkeypatch)
    fake_driver(monkeypatch, "42000", samples.DRIVER_FIREWALL)
    found = status(tmp_path)["checkouts"]
    assert (found["state"], found["lock_target"]) == ("unreachable", "shared") and "40615" in found["message"]


def test_a_denied_login_to_the_checkout_database_is_access_denied(tmp_path, world, monkeypatch):
    write_config(tmp_path, locks="shared")
    fake_credential(monkeypatch)
    fake_driver(monkeypatch, "28000", samples.DRIVER_LOGIN_FAILED)
    found = status(tmp_path)["checkouts"]
    assert list(found) == ["state", "lock_target", "message"]
    assert (found["state"], found["lock_target"]) == ("access_denied", "shared")
    assert "signing in again will not help" in found["message"]


def test_a_read_the_checkout_database_refuses_is_access_denied(tmp_path, world):
    write_config(tmp_path, locks="shared")
    world.lock_database = Database(RuntimeError("SELECT permission was denied on the object 'ObjectLock' (229)"))
    answer = status(tmp_path)
    found = answer["checkouts"]
    assert (found["state"], found["lock_target"]) == ("access_denied", "shared")
    assert found["message"] == "SELECT permission was denied on the object 'ObjectLock' (229)"
    assert f"Checkouts could not be read from 'shared': {found['message']}" in answer["warnings"]


def test_an_expired_entra_sign_in_for_the_checkout_database_is_sign_in_required(tmp_path, world, monkeypatch):
    """The same classifier as for a working database, on the Azure CLI's real words."""
    write_config(tmp_path, locks="shared")
    fake_driver(monkeypatch)
    fake_credential(monkeypatch, fails_with=samples.REAL_AADSTS70043)
    found = status(tmp_path)["checkouts"]
    assert list(found) == ["state", "lock_target", "message", "code"]
    assert (found["state"], found["lock_target"], found["code"]) == ("sign_in_required", "shared", "AADSTS70043")
    assert "Run `sqlsc sign-in --target shared`" in found["message"]


def test_a_sign_in_a_policy_blocks_is_unreachable_and_keeps_its_code(tmp_path, world, monkeypatch):
    write_config(tmp_path, locks="shared")
    fake_driver(monkeypatch)
    fake_credential(monkeypatch, fails_with=samples.aggregated(samples.az_error("AADSTS53003")))
    found = status(tmp_path)["checkouts"]
    assert (found["state"], found["code"]) == ("unreachable", "AADSTS53003")
    assert "Signing in again will not fix this" in found["message"]


def test_a_missing_azure_cli_is_unreachable(tmp_path, world, monkeypatch):
    write_config(tmp_path, locks="shared")
    fake_driver(monkeypatch)
    fake_credential(monkeypatch, fails_with=samples.REAL_CLI_NOT_FOUND)
    found = status(tmp_path)["checkouts"]
    assert (found["state"], found["lock_target"]) == ("unreachable", "shared") and "code" not in found
    assert "Azure CLI" in found["message"]


def test_nothing_that_looks_like_a_token_is_in_the_message(tmp_path, world):
    write_config(tmp_path, locks="shared")
    world.lock_database = Database(RuntimeError(f"refused: Bearer {samples.FAKE_JWT}"))
    answer = status(tmp_path)
    assert answer["checkouts"]["state"] == "unreachable"
    assert samples.FAKE_JWT not in answer["checkouts"]["message"] and "[removed]" in answer["checkouts"]["message"]


def test_checkout_token_is_absent_from_the_whole_status_document(tmp_path, world):
    write_config(tmp_path, locks="shared")
    world.lock_database = Database(RuntimeError(f"refused: Bearer {samples.FAKE_JWT}"))
    answer = status(tmp_path)
    assert samples.FAKE_JWT not in json.dumps(answer)
    assert any("refused: Bearer [removed]" in warning for warning in answer["warnings"])


def test_checkout_token_is_absent_from_text_status(tmp_path, world):
    write_config(tmp_path, locks="shared")
    world.lock_database = Database(RuntimeError(f"refused: Bearer {samples.FAKE_JWT}"))
    result = run(tmp_path, "status", as_json=False)
    assert result.exit_code == 0, result.output
    for stream in (result.stdout, result.stderr):
        assert samples.FAKE_JWT not in "".join(stream.split())
    assert "refused: Bearer [removed]" in " ".join(result.stderr.split())


def test_checkout_token_is_absent_from_the_commit_refusal(tmp_path, world):
    write_config(tmp_path, locks="shared")
    git_repo(tmp_path)
    world.lock_database = Database(RuntimeError(f"refused: Bearer {samples.FAKE_JWT}"))
    # fail scrubs again. Check the reason commit received as well as what it printed.
    with patch.object(cli_mod, "fail", wraps=cli_mod.fail) as fail:
        result = run(tmp_path, "commit", "-m", "first", "--as", "ada@example.com")
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert error["kind"] == "locks" and "refused: Bearer [removed]" in error["message"]
    assert samples.FAKE_JWT not in error["message"]
    assert samples.FAKE_JWT not in fail.call_args.args[2]


def test_commit_says_what_it_always_said_when_the_checkout_database_is_down(tmp_path, world, monkeypatch):
    write_config(tmp_path, locks="shared")
    git_repo(tmp_path)
    fake_credential(monkeypatch)
    fake_driver(monkeypatch, "42000", samples.DRIVER_FIREWALL)
    warned = [line for line in status(tmp_path)["warnings"] if line.startswith("Checkouts could not be read")]
    assert len(warned) == 1 and warned[0].startswith(
        f"Checkouts could not be read from 'shared': Could not connect to Azure SQL Database 'shared' ({SERVER}): "
    )
    result = run(tmp_path, "commit", "-m", "first", "--as", "ada@example.com")
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert list(error) == ["kind", "message"] and error["kind"] == "locks"
    assert error["message"] == NOT_COMMITTED.format(reason=warned[0])
    assert "40615" in error["message"]


# --- healthy -------------------------------------------------------------------------------------


def test_a_checkout_database_that_answers_is_ok(tmp_path, world):
    write_config(tmp_path, locks="shared")
    world.lock_database = Database(lock_table=[])
    answer = status(tmp_path)
    assert answer["checkouts"] == {"state": "ok", "lock_target": "shared", "message": None}
    assert not any("Checkouts" in warning for warning in answer["warnings"])


def test_a_lock_table_that_does_not_exist_yet_still_reads_as_ok(tmp_path, world):
    write_config(tmp_path, locks="shared")
    world.lock_database = Database(lock_table=None)
    answer = status(tmp_path)
    assert answer["checkouts"] == {"state": "ok", "lock_target": "shared", "message": None}
    assert answer["locks"] == []


def test_without_a_locks_target_the_working_database_holds_the_checkouts(tmp_path, world):
    write_config(tmp_path, kind="azure_sql")
    assert status(tmp_path)["checkouts"] == {"state": "ok", "lock_target": "dev", "message": None}


def test_the_objects_still_come_from_the_working_target(tmp_path, world):
    """An Azure SQL checkout database beside a serverless working target holds checkouts
    and nothing else: scripting and comparison never look at it."""
    write_config(tmp_path, locks="shared")
    world.lock_database = Database(lock_table=[])
    answer = status(tmp_path)
    assert world.read_from == ["dev"], "the catalog is read from the working target alone"
    assert world.opened == ["dev", "shared"]
    assert answer["target"]["name"] == "dev" and answer["target"]["kind"] == "synapse_serverless"
    assert [change["object"] for change in answer["changes"]] == ["[dbo].[vSales]"]
    assert answer["checkouts"]["lock_target"] == "shared"
    # The checkout database was asked about the lock table and nothing else.
    assert world.lock_database.asked and all("ObjectLock" in sql for sql in world.lock_database.asked)


def test_the_fields_status_had_are_all_still_there(tmp_path, world):
    write_config(tmp_path, kind="azure_sql")
    answer = status(tmp_path)
    for key in ("ok", "command", "target", "folder", "git", "summary", "sides", "user", "changes", "locks", "warnings"):
        assert key in answer
    assert list(answer).index("checkouts") == list(answer).index("locks") + 1


# --- init: saying so early ------------------------------------------------------------------------

INIT_WARNING = (
    "No checkout database is configured: a {label} cannot hold the checkout table. `sqlsc status` and Refresh "
    "work, but Commit will be blocked until `locks: target:` in sqlsc.yml names an Azure SQL, SQL Server or "
    "Fabric Warehouse target the whole team can reach (see *Checkout and check-in* in the README)."
)


def init(root: Path, *args: str, kind: str = "synapse_serverless", as_json: bool = True):
    named = ["--kind", kind, "--server", SERVERLESS, "--database", "Sales"]
    return run(root, "init", *named, *args, as_json=as_json)


def never_connect(monkeypatch) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("init must not connect to anything")

    monkeypatch.setattr(cli_mod, "open_connection", refuse)
    monkeypatch.setattr(connect, "open_connection", refuse)
    monkeypatch.setattr(connect, "entra_token", refuse)


@pytest.mark.parametrize(
    "kind, label",
    [("synapse_serverless", "Synapse serverless SQL pool"), ("fabric_lakehouse", "Fabric Lakehouse SQL endpoint")],
)
def test_init_warns_for_a_kind_that_cannot_hold_the_checkout_table(tmp_path, monkeypatch, kind, label):
    never_connect(monkeypatch)
    result = init(tmp_path, kind=kind)
    assert result.exit_code == 0, result.output
    done = json.loads(result.stdout)
    assert done["ok"] is True and done["warnings"] == [INIT_WARNING.format(label=label)]
    written = yaml.safe_load((tmp_path / "sqlsc.yml").read_text(encoding="utf-8"))
    assert "locks" not in written and list(written["targets"]) == ["dev"], "no checkout database is guessed"
    assert config.load(config_path=tmp_path / "sqlsc.yml").target("dev").kind == kind, "the setup is valid"


def test_init_says_it_in_text_too_and_still_exits_0(tmp_path, monkeypatch):
    never_connect(monkeypatch)
    result = init(tmp_path, as_json=False)
    assert result.exit_code == 0, result.output
    said = " ".join(result.stderr.split())
    assert "! " + INIT_WARNING.format(label="Synapse serverless SQL pool") in said
    assert "Wrote" in result.stdout


@pytest.mark.parametrize("kind", [name for name, caps in config.KINDS.items() if caps["tables"]])
def test_init_has_nothing_to_warn_about_for_a_kind_that_holds_tables(tmp_path, kind):
    result = init(tmp_path, kind=kind)
    assert result.exit_code == 0, result.output
    assert "warnings" not in json.loads(result.stdout), "the document is the one it always was"


def test_init_with_a_checkout_database_writes_a_second_target_and_no_warning(tmp_path, monkeypatch):
    never_connect(monkeypatch)
    result = init(tmp_path, "--locks-server", SERVER, "--locks-database", "Checkouts")
    assert result.exit_code == 0, result.output
    done = json.loads(result.stdout)
    assert "warnings" not in done and done["locks_target"] == "checkout-locks" and done["target"] == "dev"
    written = yaml.safe_load((tmp_path / "sqlsc.yml").read_text(encoding="utf-8"))
    assert written["target"] == "dev", "the working target is still the working target"
    assert written["locks"] == {"target": "checkout-locks"}
    assert written["targets"] == {
        "dev": {"kind": "synapse_serverless", "server": SERVERLESS, "database": "Sales", "auth": "entra"},
        "checkout-locks": {"kind": "azure_sql", "server": SERVER, "database": "Checkouts", "auth": "entra"},
    }
    text = (tmp_path / "sqlsc.yml").read_text(encoding="utf-8")
    assert text.endswith("locks:\n  target: checkout-locks\n")
    cfg = config.load(config_path=tmp_path / "sqlsc.yml")
    assert cfg.lock_target == "checkout-locks" and cfg.default_target == "dev"
    assert cfg.target().kind == "synapse_serverless" and cfg.target("checkout-locks").caps["tables"]


def test_the_checkout_database_is_then_where_status_looks(tmp_path, world):
    assert init(tmp_path, "--locks-server", SERVER, "--locks-database", "Checkouts").exit_code == 0
    world.lock_database = Database(lock_table=[])
    world.opened.clear()
    answer = status(tmp_path)
    assert answer["checkouts"] == {"state": "ok", "lock_target": "checkout-locks", "message": None}
    assert world.read_from == ["dev"] and world.opened == ["dev", "checkout-locks"]


def test_init_takes_the_checkout_databases_name_kind_and_auth(tmp_path):
    asked = ["--locks-kind", "sql_server", "--locks-auth", "windows", "--locks-name", "team-locks"]
    result = init(tmp_path, "--locks-server", "locksrv,1433", "--locks-database", "Checkouts", *asked)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["locks_target"] == "team-locks"
    written = yaml.safe_load((tmp_path / "sqlsc.yml").read_text(encoding="utf-8"))
    assert written["locks"] == {"target": "team-locks"}
    assert written["targets"]["team-locks"] == {
        "kind": "sql_server",
        "server": "locksrv,1433",
        "database": "Checkouts",
        "auth": "windows",
    }


def test_init_says_in_text_that_nothing_was_created_in_the_checkout_database(tmp_path):
    result = init(tmp_path, "--locks-server", SERVER, "--locks-database", "Checkouts", as_json=False)
    assert result.exit_code == 0, result.output
    said = " ".join(result.stdout.split())
    assert "Checkouts will be kept in the target checkout-locks." in said
    assert "the first sqlsc checkout creates the table, and needs the rights to." in said
    assert "No checkout database" not in result.stderr


@pytest.mark.parametrize(
    "given",
    [
        ["--locks-server", SERVER],
        ["--locks-database", "Checkouts"],
        ["--locks-kind", "azure_sql"],
        ["--locks-auth", "entra"],
        ["--locks-name", "team-locks"],
        ["--locks-server", SERVER, "--locks-kind", "azure_sql", "--locks-name", "team-locks"],
    ],
)
def test_half_a_checkout_database_is_refused_and_nothing_is_written(tmp_path, given):
    result = init(tmp_path, *given)
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert error["kind"] == "config"
    assert "--locks-server and --locks-database together" in error["message"]
    assert error["message"].endswith("Nothing was written.")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("kind", [name for name, caps in config.KINDS.items() if not caps["tables"]])
def test_a_checkout_database_of_a_kind_that_cannot_hold_a_table_is_refused(tmp_path, kind):
    result = init(tmp_path, "--locks-server", SERVER, "--locks-database", "Checkouts", "--locks-kind", kind)
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert error["kind"] == "config"
    assert (
        f"--locks-kind {kind} will not do" in error["message"] and "cannot hold the checkout table" in error["message"]
    )
    assert "Use one of: sql_server, azure_sql, fabric_sql_database, fabric_warehouse." in error["message"]
    assert list(tmp_path.iterdir()) == []


def test_the_checkout_database_cannot_take_the_working_targets_name(tmp_path):
    result = init(tmp_path, "--locks-server", SERVER, "--locks-database", "Checkouts", "--locks-name", "dev")
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert error["kind"] == "config" and "never replaces it" in error["message"]
    assert list(tmp_path.iterdir()) == []


def test_a_checkout_database_with_sql_authentication_and_no_user_is_refused(tmp_path):
    result = init(tmp_path, "--locks-server", SERVER, "--locks-database", "Checkouts", "--locks-auth", "sql")
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert error["kind"] == "config" and "has no `user`" in error["message"]
    assert list(tmp_path.iterdir()) == []


def test_a_checkout_database_beside_a_working_target_that_holds_tables_is_fine(tmp_path):
    """Teams where everyone has their own dev database share one checkout database."""
    result = init(tmp_path, "--locks-server", SERVER, "--locks-database", "Checkouts", kind="azure_sql")
    assert result.exit_code == 0, result.output
    cfg = config.load(config_path=tmp_path / "sqlsc.yml")
    assert cfg.lock_target == "checkout-locks" and cfg.target().kind == "azure_sql"


def test_an_existing_sqlsc_yml_is_refused_before_the_checkout_database_is_looked_at(tmp_path):
    (tmp_path / "sqlsc.yml").write_text("folder: database\ntarget: dev\n", encoding="utf-8")
    result = init(tmp_path, "--locks-server", SERVER)
    assert result.exit_code == 2
    assert "already exists" in json.loads(result.stdout)["error"]["message"]


def test_checkout_settings_scrub_every_host_field_and_expose_no_credentials(tmp_path, world):
    write_config(tmp_path, locks="shared")
    path = tmp_path / "sqlsc.yml"
    text = path.read_text().replace(SERVER, samples.FAKE_JWT).replace("Checkouts", "Bearer secret")
    path.write_text(text.replace("    database: Bearer", "    user: <private>\n    database: Bearer"))
    world.lock_database = Database(lock_table=[])
    answer = status_with_settings(tmp_path)
    assert answer["checkouts"] == {
        "state": "ok",
        "lock_target": "shared",
        "message": None,
        "configured": True,
        "kind": "azure_sql",
        "server": "[removed]",
        "database": "Bearer [removed]",
    }
    assert samples.FAKE_JWT not in json.dumps(answer) and "<private>" not in json.dumps(answer)


def test_local_target_list_for_setup_does_not_resolve_fabric_or_print_secrets(tmp_path, monkeypatch):
    write_config(tmp_path)
    path = tmp_path / "sqlsc.yml"
    path.write_text(path.read_text().replace(SERVER, samples.FAKE_JWT))
    monkeypatch.setattr(config, "_fill_fabric_server", lambda *_: pytest.fail("network lookup"))
    result = run(tmp_path, "targets", "--local")
    assert result.exit_code == 0 and samples.FAKE_JWT not in result.output
    assert json.loads(result.stdout)["targets"][1]["server"] == "[removed]"


@pytest.mark.parametrize("as_json", [True, False])
def test_working_database_as_checkout_host_does_not_echo_tokens(tmp_path, world, as_json):
    write_config(tmp_path, kind="azure_sql")
    path = tmp_path / "sqlsc.yml"
    path.write_text(path.read_text().replace(SERVERLESS, samples.FAKE_JWT))
    result = run(tmp_path, "status", as_json=as_json)
    assert result.exit_code == 0
    assert samples.FAKE_JWT not in "".join(result.output.split())
    assert "[removed]" in result.output
