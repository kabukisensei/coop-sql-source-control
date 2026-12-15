"""`auth: entra-interactive` works without `user:`, and a failed prompt says what to use.

A teammate was told to run `sqlsc init ... --auth entra-interactive`. Under the SSMS add-in
every Refresh then failed with "Failed to authenticate the user '' in Entra ID
(Authentication option is 'ActiveDirectoryInteractive'). Error code 0x534; state 11".

The first reading blamed the empty `UID`, and such a target was refused when sqlsc.yml was
read. That was wrong: for this method ODBC Driver 18 takes `UID` only as a hint for its
sign-in window (Microsoft Learn, "Using Microsoft Entra ID with the ODBC Driver"), so a
target without `user:` is a working setup from a terminal. What fails is the window itself
when sqlsc runs in the background, where nobody can answer it.

So the target loads and connects as it always did, `init` writes it, and only when the
driver reports that failure does the error gain one sentence saying to use `auth: entra`
and `sqlsc sign-in`. The kind stays `connect`.
"""

from __future__ import annotations

import json
import sys
import types

import pytest
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import config, connect
from coop_sqlsc.config import Target
from coop_sqlsc.connect import connection_string

from . import entra_samples as samples

AZURE = {"kind": "azure_sql", "server": "example-server.database.windows.net", "database": "Sales"}
INIT = ["init", "--kind", "azure_sql", "--server", "example-server.database.windows.net", "--database", "Sales"]
HINT = (
    "`auth: entra-interactive` needs a person at a sign-in prompt; when sqlsc runs in the background "
    "(for example under the SSMS add-in), use `auth: entra` and `sqlsc sign-in`."
)


class DriverError(Exception):
    """Stands in for pyodbc.Error."""


def run(root, *args: str):
    return CliRunner().invoke(cli_mod.main, ["--json", "--config", str(root / "sqlsc.yml"), *args])


def target(auth: str = "entra-interactive", user: str = "") -> Target:
    return Target("dev", "azure_sql", "example-server.database.windows.net", "Sales", auth, user=user)


def fake_driver(monkeypatch, sqlstate: str, says: str) -> list[str]:
    """Replaces pyodbc with a driver that refuses every connect with this SQLSTATE and
    message, the two arguments a pyodbc.Error carries; returns the connection strings it
    was handed."""
    seen: list[str] = []
    module = types.ModuleType("pyodbc")
    module.Error = DriverError
    module.pooling = True
    module.drivers = lambda: ["ODBC Driver 18 for SQL Server"]

    def refuse(conn_str, **kwargs):
        seen.append(conn_str)
        raise DriverError(sqlstate, says)

    module.connect = refuse
    monkeypatch.setitem(sys.modules, "pyodbc", module)
    return seen


def write_config(root, *, auth: str = "entra-interactive", user: str = "") -> None:
    lines = ["folder: database", "target: dev", "targets:", "  dev:"]
    lines += [f"    {key}: {value}" for key, value in AZURE.items()]
    lines.append(f"    auth: {auth}")
    if user:
        lines.append(f"    user: {user}")
    (root / "sqlsc.yml").write_text("\n".join(lines) + "\n", encoding="utf-8")


# --- the target loads, with or without a user -----------------------------------------------------


@pytest.mark.parametrize("user", ["", "   ", None])
def test_entra_interactive_without_a_user_loads(user):
    built = config.build_target("dev", {**AZURE, "auth": "entra-interactive", "user": user})
    assert (built.auth, built.user) == ("entra-interactive", "")


def test_without_a_user_the_driver_is_given_no_uid():
    text = connection_string(target(), "ODBC Driver 18 for SQL Server")
    assert "Authentication=ActiveDirectoryInteractive;" in text and "UID=" not in text


def test_entra_interactive_with_a_user_is_unchanged():
    built = config.build_target("dev", {**AZURE, "auth": "entra-interactive", "user": "ada@example.com"})
    assert (built.auth, built.user) == ("entra-interactive", "ada@example.com")
    text = connection_string(built, "ODBC Driver 18 for SQL Server")
    assert "Authentication=ActiveDirectoryInteractive;UID={ada@example.com};" in text


def test_targets_lists_it_without_a_problem(tmp_path):
    (tmp_path / "sqlsc.yml").write_text(
        "folder: database\ntarget: dev\ntargets:\n"
        "  dev:\n    kind: azure_sql\n    server: example-server.database.windows.net\n    database: Sales\n"
        "  prompt:\n    kind: azure_sql\n    server: example-server.database.windows.net\n    database: Sales\n"
        "    auth: entra-interactive\n",
        encoding="utf-8",
    )
    result = run(tmp_path, "targets")
    assert result.exit_code == 0, result.output
    rows = {row["name"]: row for row in json.loads(result.stdout)["targets"]}
    assert rows["dev"]["problem"] is None and rows["dev"]["auth"] == "entra"
    assert rows["prompt"]["problem"] is None and rows["prompt"]["auth"] == "entra-interactive"


def test_a_command_reaches_the_driver_instead_of_stopping_at_the_config(tmp_path, monkeypatch):
    write_config(tmp_path)
    seen = fake_driver(monkeypatch, "08001", "no driver message")
    result = run(tmp_path, "status")
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["error"]["kind"] == "connect"
    assert seen and all("Authentication=ActiveDirectoryInteractive;" in text and "UID=" not in text for text in seen)


# --- init writes it ---------------------------------------------------------------------------------


def test_init_writes_it_without_a_user(tmp_path):
    result = run(tmp_path, *INIT, "--auth", "entra-interactive")
    assert result.exit_code == 0, result.output
    written = (tmp_path / "sqlsc.yml").read_text(encoding="utf-8")
    assert "auth: entra-interactive" in written and "user:" not in written
    loaded = config.load(config_path=tmp_path / "sqlsc.yml").target("dev")
    assert (loaded.auth, loaded.user) == ("entra-interactive", "")


def test_init_accepts_it_with_a_user(tmp_path):
    result = run(tmp_path, *INIT, "--auth", "entra-interactive", "--user", "ada@example.com")
    assert result.exit_code == 0, result.output
    loaded = config.load(config_path=tmp_path / "sqlsc.yml").target("dev")
    assert (loaded.auth, loaded.user) == ("entra-interactive", "ada@example.com")


def test_init_without_auth_still_gets_entra(tmp_path):
    result = run(tmp_path, *INIT)
    assert result.exit_code == 0, result.output
    assert config.load(config_path=tmp_path / "sqlsc.yml").target("dev").auth == "entra"
    assert config.KINDS["azure_sql"]["default_auth"] == "entra"


# --- the hint, on that failure only ---------------------------------------------------------------


def test_a_failed_prompt_says_what_to_use_and_stays_connect():
    error = connect.driver_error(target(), DriverError("FA004", samples.DRIVER_INTERACTIVE_FAILED))
    assert (error.kind, error.code, error.action, error.target) == ("connect", "", "", "dev")
    text = str(error)
    assert text.endswith(HINT)
    assert "Failed to authenticate the user ''" in text, "the driver's own words are kept"


@pytest.mark.parametrize(
    "said",
    [
        "[FA004] [Microsoft][ODBC Driver 18 for SQL Server]Failed to authenticate the user 'ada@example.com' in "
        "Entra ID (Authentication option is 'ActiveDirectoryInteractive').",
        "[HY000] [Microsoft][ODBC Driver 18 for SQL Server]Error code 0x534; state 11",
        "FA004",
    ],
)
def test_each_way_the_driver_words_it_gets_the_hint(said):
    assert str(connect.driver_error(target(user="ada@example.com"), DriverError(said))).endswith(HINT)


@pytest.mark.parametrize(
    "said",
    [
        samples.DRIVER_LOGIN_FAILED,
        samples.DRIVER_CANNOT_OPEN,
        samples.DRIVER_FIREWALL,
        samples.DRIVER_UNAVAILABLE,
        "[08001] [Microsoft][ODBC Driver 18 for SQL Server]TCP Provider: Error code 0x2746 (10054) (SQLDriverConnect)",
        "[HYT00] [Microsoft][ODBC Driver 18 for SQL Server]Login timeout expired (0) (SQLDriverConnect)",
    ],
)
def test_another_failure_of_an_entra_interactive_target_gets_no_hint(said):
    error = connect.driver_error(target(), DriverError(said))
    assert error.kind == "connect"
    assert "needs a person" not in str(error)
    assert str(error) == connect._explain(target(), DriverError(said)), "the message is the one it has always been"


@pytest.mark.parametrize("auth, user", [("entra", ""), ("sql", "app_reader"), ("windows", "")])
def test_the_same_driver_text_under_another_auth_mode_gets_no_hint(auth, user):
    other = target(auth, user)
    error = connect.driver_error(other, DriverError(samples.DRIVER_INTERACTIVE_FAILED))
    assert error.kind == "connect" and "needs a person" not in str(error)
    assert str(error) == connect._explain(other, DriverError(samples.DRIVER_INTERACTIVE_FAILED))


def test_status_shows_the_hint_in_json_and_as_text(tmp_path, monkeypatch):
    write_config(tmp_path)
    fake_driver(monkeypatch, "FA004", samples.DRIVER_INTERACTIVE_FAILED)
    result = run(tmp_path, "status")
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert list(error) == ["kind", "message", "target"], "no new kind, no code, no action"
    assert (error["kind"], error["target"]) == ("connect", "dev")
    assert error["message"].endswith(HINT)
    plain = CliRunner().invoke(cli_mod.main, ["--config", str(tmp_path / "sqlsc.yml"), "status"])
    assert plain.exit_code == 2
    assert "use `auth: entra` and `sqlsc sign-in`" in " ".join(plain.stderr.split())


def test_status_gives_no_hint_for_another_failure(tmp_path, monkeypatch):
    write_config(tmp_path)
    fake_driver(monkeypatch, "42000", samples.DRIVER_FIREWALL)
    error = json.loads(run(tmp_path, "status").stdout)["error"]
    assert error["kind"] == "connect" and "needs a person" not in error["message"]
