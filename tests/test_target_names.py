"""#128: a target name YAML would read as something else (2026, on, null) stays that name.

`init` wrote target names into sqlsc.yml as plain text, so `--locks-name 2026` reported
success and left a file the next command crashed on, or read as the working target twice.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
import yaml
from click.testing import CliRunner

from coop_sqlsc import config
from coop_sqlsc.cli import main

WORKING = ("--kind", "fabric_lakehouse", "--server", "fake.example", "--database", "Sales")
LOCKS = ("--locks-server", "checkout.example", "--locks-database", "Checkouts")
# What YAML 1.1 reads as a number, a boolean, nothing, a date, a mapping or a comment.
AMBIGUOUS = ["2026", "on", "null", "~", "1.5", "2026-01-01", "a: b", "#x", "true", "- x", "o'neil", "売上"]


def cli(folder, *args: str) -> tuple[int, dict]:
    """The installed entry point in its own process: a crash is an exit code, not an exception."""
    done = subprocess.run(
        [sys.executable, "-c", "from coop_sqlsc.cli import main; main()", "--json", *args],
        cwd=folder,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert done.stdout.strip(), f"no JSON on stdout: {done.stderr}"
    return done.returncode, json.loads(done.stdout)


def invoke(path, *args: str):
    return CliRunner().invoke(main, ["--config", str(path), "--json", *args])


@pytest.mark.parametrize("name", ["2026", "on", "null", "shared"])
def test_init_then_targets_keeps_the_checkout_name(tmp_path, name):
    code, answer = cli(tmp_path, "init", *WORKING, *LOCKS, "--locks-name", name)
    assert code == 0 and answer["locks_target"] == name
    code, answer = cli(tmp_path, "targets", "--local")
    assert code == 0, answer
    assert [(t["name"], t["database"], t["default"], t["problem"]) for t in answer["targets"]] == [
        ("dev", "Sales", True, None),
        (name, "Checkouts", False, None),
    ]
    cfg = config.load(config_path=tmp_path / "sqlsc.yml")
    assert cfg.lock_target == name
    assert cfg.target(cfg.lock_target, lookup=False).database == "Checkouts"


@pytest.mark.parametrize("name", AMBIGUOUS)
def test_every_accepted_name_reads_back_as_itself(tmp_path, name):
    path = tmp_path / "sqlsc.yml"
    assert invoke(path, "init", *WORKING, *LOCKS, "--locks-name", name).exit_code == 0
    cfg = config.load(config_path=path)
    assert cfg.target_names() == ["dev", name]
    assert cfg.target(cfg.lock_target, lookup=False).database == "Checkouts"


@pytest.mark.parametrize("name", AMBIGUOUS)
def test_the_working_target_name_reads_back_as_itself(tmp_path, name):
    path = tmp_path / "sqlsc.yml"
    result = invoke(path, "init", "--target", name, "--kind", "sql_server", "--server", "s", "--database", "Sales")
    assert result.exit_code == 0, result.output
    cfg = config.load(config_path=path)
    assert cfg.default_target == name and cfg.target_names() == [name]
    assert cfg.target().database == "Sales"


def test_an_ordinary_name_is_written_plain(tmp_path):
    path = tmp_path / "sqlsc.yml"
    invoke(path, "init", *WORKING, *LOCKS, "--locks-name", "shared")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert "target: dev" in lines and "  dev:" in lines
    assert "  shared:" in lines and "  target: shared" in lines


def test_spaces_around_the_working_target_name_are_dropped(tmp_path):
    path = tmp_path / "sqlsc.yml"
    result = invoke(path, "init", "--target", " dev ", "--kind", "sql_server", "--server", "s", "--database", "Sales")
    assert result.exit_code == 0 and json.loads(result.output)["target"] == "dev"
    assert config.load(config_path=path).target().name == "dev"


@pytest.mark.parametrize("flag", ["--target", "--locks-name"])
def test_a_name_that_cannot_be_read_back_is_refused_before_anything_is_written(tmp_path, flag):
    path = tmp_path / "sqlsc.yml"
    result = invoke(path, "init", *WORKING, *LOCKS, flag, "two\nlines")
    assert result.exit_code == 2, result.output
    assert json.loads(result.output)["error"]["kind"] == "config"
    assert list(tmp_path.iterdir()) == []


def test_a_refused_init_leaves_the_old_config_alone(tmp_path):
    path = tmp_path / "sqlsc.yml"
    path.write_text("target: old\n", encoding="utf-8")
    assert invoke(path, "init", "--force", *WORKING, "--target", "two\nlines").exit_code == 2
    assert path.read_text(encoding="utf-8") == "target: old\n"


def test_a_long_database_name_with_spaces_stays_on_its_line(tmp_path):
    path, database = tmp_path / "sqlsc.yml", " ".join(["Sales"] * 20)
    invoke(path, "init", "--kind", "sql_server", "--server", "s", "--database", database)
    assert config.load(config_path=path).target().database == database


# --- a file an earlier init wrote -----------------------------------------------------------


@pytest.mark.parametrize("key", ["2026", "on", "null", "1.5", "2026-01-01"])
@pytest.mark.parametrize("where", ["sqlsc.yml", "coop"])
def test_an_unquoted_name_on_disk_is_a_config_error(tmp_path, key, where):
    entry = "{kind: azure_sql, server: s, database: Checkouts}"
    path = tmp_path / "sqlsc.yml"
    if where == "coop":
        (tmp_path / ".coop").mkdir()
        (tmp_path / ".coop" / "project.yml").write_text(f"sql_targets:\n  {key}: {entry}\n", encoding="utf-8")
        path.write_text("target: dev\n", encoding="utf-8")
    else:
        path.write_text(f"targets:\n  {key}: {entry}\n", encoding="utf-8")
    with pytest.raises(config.ConfigError, match="quotes"):
        config.load(config_path=path)
    for args in (["targets"], ["targets", "--local"], ["status"]):
        result = invoke(path, *args)
        assert result.exit_code == 2, result.output
        assert json.loads(result.output)["error"]["kind"] == "config"


# --- the other writer of sqlsc.yml ------------------------------------------------------------


@pytest.mark.parametrize("name", ["2026", "on", "null"])
def test_targets_add_and_set_target_quote_the_same_names(tmp_path, name):
    path = tmp_path / "sqlsc.yml"
    path.write_text("targets:\n  dev: {kind: sql_server, server: s, database: Sales}\n", encoding="utf-8")
    values = ("--kind", "azure_sql", "--server", "checkout.example", "--database", "Checkouts")
    assert invoke(path, "targets", "add", name, *values, "--write").exit_code == 0
    assert invoke(path, "locks", "set-target", name, "--write").exit_code == 0
    assert list(yaml.safe_load(path.read_text(encoding="utf-8"))["targets"]) == [name, "dev"]
    cfg = config.load(config_path=path)
    assert cfg.target(cfg.lock_target).database == "Checkouts"
