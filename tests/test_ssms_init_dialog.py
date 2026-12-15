"""What the SSMS add-in's "Initialize SQL Source Control" dialog relies on in sqlsc.

The dialog is C# and is not built or run by these tests. What they hold in place is the
other end: the table of kinds the add-in mirrors from config.py, the exact `sqlsc init`
command the dialog runs, and the target names it allows.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import config

SSMS_CORE = Path(__file__).resolve().parents[1] / "ssms" / "Core"
SERVER = "example-server.database.windows.net"


def mirrored_kinds() -> list[tuple[str, ...]]:
    """The rows of TargetKinds.All in ssms/Core/TargetKinds.cs, constants resolved."""
    source = (SSMS_CORE / "TargetKinds.cs").read_text(encoding="utf-8")
    constants = dict(re.findall(r'public const string (\w+) = "([^"]*)";', source))
    rows = re.findall(r"new TargetKind\(([^()]*)\),", source)
    assert rows, "TargetKinds.All was not found; has the table changed shape?"

    def value(text: str) -> str:
        text = text.strip()
        return text[1:-1] if text.startswith('"') else constants.get(text, text)

    return [tuple(value(part) for part in row.split(",")) for row in rows]


def test_the_add_in_lists_the_kinds_config_py_has_in_the_same_order():
    mirrored = mirrored_kinds()
    assert [row[0] for row in mirrored] == list(config.KINDS)


def test_each_mirrored_kind_has_the_label_and_default_auth_of_config_py():
    for name, label, default_auth, *_ in mirrored_kinds():
        assert label == config.KINDS[name]["label"], name
        assert default_auth == config.KINDS[name]["default_auth"], name
        assert default_auth in config.AUTH_MODES


def run(*args: str):
    return CliRunner().invoke(cli_mod.main, list(args))


@pytest.mark.parametrize("kind", list(config.KINDS))
def test_the_command_the_dialog_runs_is_one_sqlsc_accepts(tmp_path, kind):
    """`--json --config <folder>/sqlsc.yml` from the runner, then the plan's arguments:
    `init --target --kind --server --database`, `--auth entra` only for a kind whose
    default it is, and `--git-init`."""
    path = tmp_path / "sqlsc.yml"
    command = ["init", "--target", "dev", "--kind", kind, "--server", SERVER, "--database", "Sales"]
    if config.KINDS[kind]["default_auth"] == "entra":
        command += ["--auth", "entra"]
    command += ["--git-init"]
    result = run("--json", "--config", str(path), *command)
    assert result.exit_code == 0, result.output
    done = json.loads(result.stdout)
    assert done["ok"] is True and done["config"] == str(path) and done["git_initialized"] is True
    target = config.load(config_path=path).target("dev")
    assert (target.kind, target.server, target.database) == (kind, SERVER, "Sales")
    assert target.auth == config.KINDS[kind]["default_auth"]
    assert target.auth != "entra-interactive"


def test_init_takes_no_json_of_its_own_so_the_dialog_leaves_it_to_the_runner(tmp_path):
    path = tmp_path / "sqlsc.yml"
    result = run("--config", str(path), "init", "--kind", "azure_sql", "--server", SERVER, "--database", "S", "--json")
    assert result.exit_code == 2 and "No such option" in result.output
    assert not path.exists()


def test_a_database_name_with_spaces_quotes_or_a_leading_dash_is_one_value(tmp_path):
    for index, database in enumerate(['My "odd" DB', "O'Brien's", "--force", "a/b]c"]):
        path = tmp_path / str(index) / "sqlsc.yml"
        path.parent.mkdir()
        named = ["--kind", "azure_sql", "--server", SERVER, "--database", database]
        result = run("--json", "--config", str(path), "init", "--target", "dev", *named, "--auth", "entra")
        assert result.exit_code == 0, result.output
        assert config.load(config_path=path).target("dev").database == database


@pytest.mark.parametrize("name", ["dev", "Dev-2", "test_env", "a.b", "prod", "x", "nothing", "online", "a" * 64])
def test_a_target_name_the_dialog_allows_reads_back_from_sqlsc_yml_as_itself(tmp_path, name):
    path = tmp_path / "sqlsc.yml"
    named = ["--kind", "azure_sql", "--server", SERVER, "--database", "Sales"]
    assert run("--json", "--config", str(path), "init", "--target", name, *named).exit_code == 0
    loaded = config.load(config_path=path)
    assert loaded.default_target == name and loaded.target().name == name


@pytest.mark.parametrize("name", ["true", "False", "yes", "No", "ON", "off", "NULL", "dev #1", "dev: x"])
def test_a_target_name_the_dialog_refuses_would_not_read_back(tmp_path, name):
    """sqlsc writes the name into sqlsc.yml as it is, and takes any name. These are why the
    dialog is stricter than the command line: `init` accepts each of them, and what it
    wrote then comes back from YAML as something else (true, nothing) or not at all, so no
    later command can use the repo. The dialog's own rule is simpler and stricter still:
    letters, digits, dots, dashes and underscores, starting with a letter."""
    path = tmp_path / "sqlsc.yml"
    named = ["--kind", "azure_sql", "--server", SERVER, "--database", "Sales"]
    assert run("--json", "--config", str(path), "init", "--target", name, *named).exit_code == 0
    try:
        survived = config.load(config_path=path).target().name == name
    except Exception:  # a ConfigError at best; a YAML word is not even that
        survived = False
    assert not survived
