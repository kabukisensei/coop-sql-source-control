"""The sign-in a new target gets by default is pinned.

Azure SQL, Fabric and Synapse targets sign in with `auth: entra`: sqlsc takes a token
from the Azure CLI's sign-in and hands it to the driver, and never prompts. That is the
mode `sqlsc sign-in` and the SSMS add-in's "Sign in to Azure" button work with, so a
change of default here would break both without a test failing anywhere else.
"""

from __future__ import annotations

import json

import pytest
import yaml
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import config

ENTRA_KINDS = ["azure_sql", "fabric_sql_database", "fabric_warehouse", "fabric_lakehouse", "synapse_serverless"]


def run(root, *args: str):
    return CliRunner().invoke(cli_mod.main, ["--json", "--config", str(root / "sqlsc.yml"), *args])


def init(root, kind: str, *extra: str) -> dict:
    result = run(root, "init", "--kind", kind, "--server", "example-server.invalid", "--database", "Sales", *extra)
    assert result.exit_code == 0, result.output
    return yaml.safe_load((root / "sqlsc.yml").read_text(encoding="utf-8"))["targets"]["dev"]


@pytest.mark.parametrize("kind", ENTRA_KINDS)
def test_azure_and_fabric_kinds_default_to_entra(kind):
    assert config.KINDS[kind]["default_auth"] == "entra"
    target = config.build_target("dev", {"kind": kind, "server": "example-server.invalid", "database": "Sales"})
    assert target.auth == "entra"
    assert config.build_target("dev", {"kind": kind, "server": "s", "database": "d", "auth": ""}).auth == "entra"
    # A user name alone does not switch an Azure target to SQL authentication.
    assert config.build_target("dev", {"kind": kind, "server": "s", "database": "d", "user": "ada"}).auth == "entra"


def test_the_kinds_that_default_to_entra_are_exactly_these():
    assert sorted(kind for kind, caps in config.KINDS.items() if caps["default_auth"] == "entra") == sorted(ENTRA_KINDS)
    assert config.KINDS["sql_server"]["default_auth"] == "windows"
    assert config.AUTH_MODES == ("sql", "windows", "entra", "entra-interactive")


@pytest.mark.parametrize("kind", ENTRA_KINDS)
def test_init_writes_auth_entra_for_a_new_target(tmp_path, kind):
    entry = init(tmp_path, kind)
    assert entry["auth"] == "entra", "on record in sqlsc.yml, not left to the default"
    assert "    auth: entra\n" in (tmp_path / "sqlsc.yml").read_text(encoding="utf-8")
    assert config.load(config_path=tmp_path / "sqlsc.yml").target("dev").auth == "entra"
    listed = json.loads(run(tmp_path, "targets").stdout)["targets"]
    assert [(row["name"], row["auth"], row["problem"]) for row in listed] == [("dev", "entra", None)]


def test_init_writes_the_auth_that_was_asked_for(tmp_path):
    assert init(tmp_path, "azure_sql", "--auth", "sql", "--user", "app_reader")["auth"] == "sql"
    asked = init(tmp_path, "azure_sql", "--force", "--auth", "entra-interactive", "--user", "ada@example.com")
    assert (asked["auth"], asked["user"]) == ("entra-interactive", "ada@example.com")
    assert init(tmp_path, "azure_sql", "--force", "--auth", "entra")["auth"] == "entra"


def test_init_leaves_a_sql_server_target_as_it_always_wrote_it(tmp_path):
    entry = init(tmp_path, "sql_server")
    assert "auth" not in entry, "Windows sign-in stays the unwritten default"
    assert config.load(config_path=tmp_path / "sqlsc.yml").target("dev").auth == "windows"
    with_user = init(tmp_path, "sql_server", "--force", "--user", "sa")
    assert "auth" not in with_user and with_user["user"] == "sa"
    assert config.load(config_path=tmp_path / "sqlsc.yml").target("dev").auth == "sql"


def test_an_azure_target_with_no_auth_line_still_resolves_to_entra(tmp_path):
    """What every sqlsc.yml written before this holds."""
    (tmp_path / "sqlsc.yml").write_text(
        "target: dev\ntargets:\n  dev:\n    kind: azure_sql\n    server: example-server.invalid\n    database: Sales\n",
        encoding="utf-8",
    )
    target = config.load(config_path=tmp_path / "sqlsc.yml").target("dev")
    assert target.auth == "entra" and target.summary()["auth"] == "entra"
