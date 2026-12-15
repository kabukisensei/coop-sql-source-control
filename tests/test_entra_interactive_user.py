"""`auth: entra-interactive` without `user:` is refused when the target is read.

A teammate was told to run `sqlsc init ... --auth entra-interactive`. The target had no
`user:`, so the ODBC driver was handed `Authentication=ActiveDirectoryInteractive` with an
empty UID and every Refresh failed with "Failed to authenticate the user '' in Entra ID
(Authentication option is 'ActiveDirectoryInteractive'). Error code 0x534; state 11",
which says nothing about what to change. What he needed was `auth: entra`, the default.
"""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import config
from coop_sqlsc.connect import connection_string

AZURE = {"kind": "azure_sql", "server": "example-server.database.windows.net", "database": "Sales"}
INIT = ["init", "--kind", "azure_sql", "--server", "example-server.database.windows.net", "--database", "Sales"]


def run(root, *args: str):
    return CliRunner().invoke(cli_mod.main, ["--json", "--config", str(root / "sqlsc.yml"), *args])


def test_entra_interactive_without_a_user_is_refused_when_the_target_is_read():
    with pytest.raises(config.ConfigError) as refused:
        config.build_target("dev", {**AZURE, "auth": "entra-interactive"})
    message = str(refused.value)
    assert "Target 'dev' uses `auth: entra-interactive`, which needs `user:`" in message
    assert "the account to sign in as" in message
    assert "use `auth: entra`, which is the default for Azure SQL" in message


@pytest.mark.parametrize("user", ["", "   ", None])
def test_a_blank_user_is_no_user(user):
    with pytest.raises(config.ConfigError, match="needs `user:`"):
        config.build_target("dev", {**AZURE, "auth": "entra-interactive", "user": user})


def test_entra_interactive_with_a_user_is_unchanged():
    target = config.build_target("dev", {**AZURE, "auth": "entra-interactive", "user": "ada@example.com"})
    assert (target.auth, target.user) == ("entra-interactive", "ada@example.com")
    text = connection_string(target, "ODBC Driver 18 for SQL Server")
    assert "Authentication=ActiveDirectoryInteractive;UID={ada@example.com};" in text


def test_a_command_reports_it_as_a_config_error_before_connecting(tmp_path, monkeypatch):
    (tmp_path / "sqlsc.yml").write_text(
        "folder: database\ntarget: dev\ntargets:\n  dev:\n    kind: azure_sql\n"
        "    server: example-server.database.windows.net\n    database: Sales\n    auth: entra-interactive\n",
        encoding="utf-8",
    )

    def no_connection(target):
        raise AssertionError("the target must be refused before any connection")

    monkeypatch.setattr(cli_mod, "open_connection", no_connection)
    for command in (("status",), ("get-latest", "--dry-run"), ("sign-in",)):
        result = run(tmp_path, *command)
        assert result.exit_code == 2, result.output
        error = json.loads(result.stdout)["error"]
        assert error["kind"] == "config" and "needs `user:`" in error["message"], command


def test_targets_lists_it_with_the_problem_and_the_others_still_work(tmp_path):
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
    assert "needs `user:`" in rows["prompt"]["problem"]


def test_init_refuses_it_and_writes_nothing(tmp_path):
    result = run(tmp_path, *INIT, "--auth", "entra-interactive")
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert error["kind"] == "config" and "needs `user:`" in error["message"] and "auth: entra" in error["message"]
    assert list(tmp_path.iterdir()) == [], "not sqlsc.yml, not .gitattributes, not the scripts folder"


def test_init_accepts_it_with_a_user(tmp_path):
    result = run(tmp_path, *INIT, "--auth", "entra-interactive", "--user", "ada@example.com")
    assert result.exit_code == 0, result.output
    target = config.load(config_path=tmp_path / "sqlsc.yml").target("dev")
    assert (target.auth, target.user) == ("entra-interactive", "ada@example.com")


def test_init_without_auth_still_gets_entra(tmp_path):
    result = run(tmp_path, *INIT)
    assert result.exit_code == 0, result.output
    assert config.load(config_path=tmp_path / "sqlsc.yml").target("dev").auth == "entra"
