"""`sqlsc init` names a new repo's scripts folder after the database.

A repo for the Sales database used to get its objects in a folder called `database`.
Now, when `--folder` is not given, a new repo gets a folder named after the target's
database, as far as that can be a folder name. A repo that already has its scripts
keeps them where they are, and an sqlsc.yml with no `folder:` still means `database`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import config, sqlproj

# The older tests get `database` from init (see conftest); this module tests the real choice.
INIT_NAMES_THE_FOLDER = True

VIEW_SQL = "CREATE VIEW dbo.vOne AS SELECT 1 AS One;\nGO\n"


def run(root: Path, *args: str):
    return CliRunner().invoke(cli_mod.main, ["--json", "--config", str(root / "sqlsc.yml"), *args])


def init(root: Path, database: str | None, *extra: str) -> dict:
    named = ["--kind", "azure_sql", "--server", "example-server.database.windows.net", "--database", database]
    result = run(root, "init", *(named if database is not None else []), *extra)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def folders(root: Path) -> list[str]:
    return sorted(path.name for path in root.iterdir() if path.is_dir())


def scripts_in(folder: Path) -> None:
    (folder / "dbo" / "Views").mkdir(parents=True)
    (folder / "dbo" / "Views" / "vOne.sql").write_text(VIEW_SQL, encoding="utf-8")


# --- a new repo ----------------------------------------------------------------------------


def test_a_new_repo_gets_a_folder_named_after_the_database(tmp_path):
    done = init(tmp_path, "Sales")
    assert done["folder"] == "Sales"
    assert "folder: Sales\n" in (tmp_path / "sqlsc.yml").read_text(encoding="utf-8"), "the choice is on record"
    assert folders(tmp_path) == ["Sales"], "and there is no `database` folder"
    assert (tmp_path / "Sales" / ".editorconfig").is_file()
    cfg = config.load(config_path=tmp_path / "sqlsc.yml")
    assert cfg.folder == "Sales" and cfg.scripts_dir == (tmp_path / "Sales").resolve()


def test_an_explicit_folder_always_wins(tmp_path):
    done = init(tmp_path, "Sales", "--folder", "db/objects")
    assert done["folder"] == "db/objects"
    assert config.load(config_path=tmp_path / "sqlsc.yml").folder == "db/objects"
    assert not (tmp_path / "Sales").exists()
    # Even the old name, and even over a database folder that could have been used.
    other = tmp_path / "other"
    other.mkdir()
    assert init(other, "Sales", "--folder", "database")["folder"] == "database"
    assert folders(other) == ["database"]


@pytest.mark.parametrize(
    "database, folder",
    [
        ("Sales", "Sales"),
        ("Sales DB", "Sales DB"),
        ("WH_Gold-2", "WH_Gold-2"),
        ("Müller & Söhne", "Müller & Söhne"),
        ("Sales-00000000-0000-0000-0000-00000000abcd", "Sales-00000000-0000-0000-0000-00000000abcd"),
        ('a/b\\c:d*e?f"g<h>i|j', "abcdefghij"),
        ("tab\tand\nnewline\x00", "tabandnewline"),
        ("  .hidden. ", "hidden"),
        ("..\\..\\elsewhere", "elsewhere"),
        ("-rf", "rf"),
        ("trailing. . ", "trailing"),
        ("x" * 100, "x" * 64),
        ("y" * 63 + ". more", "y" * 63),
        ("Console", "Console"),
        ("Nulls", "Nulls"),
    ],
)
def test_a_database_name_is_made_safe_as_a_folder_name(database, folder):
    assert config.folder_name_for(database) == folder
    assert len(folder) <= config.FOLDER_NAME_LIMIT


@pytest.mark.parametrize(
    "database",
    [
        "",
        "   ",
        "...",
        "///",
        "?*|",
        "CON",
        "con",
        "NUL",
        "nul.backup",
        "AUX",
        "PRN",
        "COM1",
        "com9.old",
        "LPT1",
        " CON ",
    ],
)
def test_a_name_with_nothing_usable_or_a_device_name_gives_database(database):
    assert config.folder_name_for(database) == "database"


def test_a_safe_name_never_leaves_the_repo(tmp_path):
    for database in ("../outside", "..\\outside", "/abs/olute", "C:\\Windows", "a/../../b", ".git", ".sqlsc"):
        name = config.folder_name_for(database)
        assert "/" not in name and "\\" not in name and ":" not in name and not name.startswith(".")
        assert (tmp_path / name).resolve().parent == tmp_path.resolve()


@pytest.mark.parametrize(
    "database", ["true", "null", "2024", "007", "1e3", "yes", "~", "a #b", "[x]", "{y}", "'q'", "Müller", "k: v", "@x"]
)
def test_a_name_yaml_would_read_as_something_else_still_comes_back_as_written(tmp_path, database):
    expected = config.folder_name_for(database)
    done = init(tmp_path, database)
    assert done["folder"] == expected
    cfg = config.load(config_path=tmp_path / "sqlsc.yml")
    assert cfg.folder == expected, (tmp_path / "sqlsc.yml").read_text(encoding="utf-8")
    assert cfg.scripts_dir.is_dir() and folders(tmp_path) == [expected]


def test_the_folder_line_is_written_plainly_for_plain_names(tmp_path):
    init(tmp_path, "Sales DB", "--force")
    assert "folder: Sales DB\n" in (tmp_path / "sqlsc.yml").read_text(encoding="utf-8")
    init(tmp_path, "Sales", "--force", "--folder", "database")
    assert "folder: database\n" in (tmp_path / "sqlsc.yml").read_text(encoding="utf-8"), "as it always was"


# --- coop's contract, and no database name at all ----------------------------------------------


def coop_contract(root: Path, sql_targets: str) -> None:
    (root / ".coop").mkdir()
    (root / ".coop" / "project.yml").write_text(f"sql_targets:\n{sql_targets}", encoding="utf-8")


def test_init_from_coops_contract_uses_that_targets_database(tmp_path):
    coop_contract(
        tmp_path,
        "  dev:\n    kind: azure_sql\n    server: example-server.database.windows.net\n    database: Sales\n"
        "  prod:\n    kind: azure_sql\n    server: example-server.database.windows.net\n    database: SalesProd\n",
    )
    assert init(tmp_path, None)["folder"] == "Sales", "the default target, dev"
    assert init(tmp_path, None, "--force", "--target", "prod")["folder"] == "SalesProd"


@pytest.mark.parametrize(
    "sql_targets",
    [
        "  dev:\n    kind: fabric_warehouse\n    workspace_id: w\n    item_id: i\n",  # no database yet
        "  dev:\n    kind: azure_sql\n    server: s\n    database: TODO fill this in\n",
        "  test:\n    kind: azure_sql\n    server: s\n    database: Sales\n",  # no target called dev
        "  dev: not-a-mapping\n",
    ],
)
def test_no_database_name_gives_database(tmp_path, sql_targets):
    coop_contract(tmp_path, sql_targets)
    assert init(tmp_path, None)["folder"] == "database"
    assert "folder: database\n" in (tmp_path / "sqlsc.yml").read_text(encoding="utf-8")


# --- existing repos are never changed ---------------------------------------------------------


def test_an_old_sqlsc_yml_without_folder_still_means_database(tmp_path):
    (tmp_path / "sqlsc.yml").write_text(
        "target: dev\ntargets:\n  dev:\n    kind: azure_sql\n    server: example-server.database.windows.net\n"
        "    database: Sales\n",
        encoding="utf-8",
    )
    cfg = config.load(config_path=tmp_path / "sqlsc.yml")
    assert cfg.folder == "database" and cfg.scripts_dir == (tmp_path / "database").resolve()
    assert cfg.target("dev").database == "Sales", "the database's name plays no part once the repo exists"
    assert config.Config(path=tmp_path / "sqlsc.yml").folder == "database"


def test_init_where_database_already_holds_scripts_keeps_database(tmp_path):
    scripts_in(tmp_path / "database")
    done = init(tmp_path, "Sales")
    assert done["folder"] == "database" and done["layout"] == "schema"
    assert folders(tmp_path) == ["database"]
    assert (tmp_path / "database" / "dbo" / "Views" / "vOne.sql").read_text(encoding="utf-8") == VIEW_SQL


def test_an_empty_database_folder_is_not_an_existing_repo(tmp_path):
    (tmp_path / "database").mkdir()
    (tmp_path / "database" / "notes.txt").write_text("not a script\n", encoding="utf-8")
    assert init(tmp_path, "Sales")["folder"] == "Sales"


def test_init_force_keeps_the_folder_the_old_sqlsc_yml_names_when_it_holds_the_scripts(tmp_path):
    init(tmp_path, "Sales", "--folder", "objects")
    scripts_in(tmp_path / "objects")
    again = init(tmp_path, "Sales", "--force")
    assert again["folder"] == "objects", "re-linking a repo must not strand its scripts"
    # An old sqlsc.yml with no `folder:` names `database`, and keeps it the same way.
    old = tmp_path / "old"
    scripts_in(old / "database")
    (old / "sqlsc.yml").write_text("target: dev\n", encoding="utf-8")
    assert init(old, "Sales", "--force")["folder"] == "database"


def test_init_force_over_a_repo_with_no_scripts_yet_is_a_new_repo(tmp_path):
    init(tmp_path, "Sales", "--folder", "objects")
    assert init(tmp_path, "Sales", "--force")["folder"] == "Sales"
    (tmp_path / "sqlsc.yml").write_text("folder: [not, text\n", encoding="utf-8")  # unreadable: not a reason to fail
    assert init(tmp_path, "Sales", "--force")["folder"] == "Sales"


# --- the names that fall back on the folder -----------------------------------------------------


def test_the_project_name_still_comes_from_the_database_then_the_folder():
    assert sqlproj.project_name("Sales", "Sales") == "Sales"
    assert sqlproj.project_name("WH Gold", "WH Gold") == "WHGold"
    assert sqlproj.project_name("???", "Sales DB") == "Sales DB", "no usable database name: the folder's"
    assert sqlproj.project_name("", "database") == "database"
    assert sqlproj.project_name("", "") == "database"


def test_init_with_sqlproj_puts_the_project_in_the_named_folder(tmp_path):
    done = init(tmp_path, "WH Gold", "--sqlproj")
    assert done["folder"] == "WH Gold" and done["sqlproj"] == "WH Gold/WHGold.sqlproj"
    assert (tmp_path / "WH Gold" / "WHGold.sqlproj").is_file()
    again = json.loads(run(tmp_path, "sqlproj").stdout)
    assert again["written"] is False and again["path"] == "WH Gold/WHGold.sqlproj"


def test_a_project_ssms_made_in_a_folder_named_after_the_database_is_picked_up(tmp_path):
    """SSMS puts a new database project in a folder with the database's name; `sqlsc init`
    at the repo root now lands on that folder by itself and reads its layout."""
    scripts_in(tmp_path / "Sales")
    (tmp_path / "Sales" / "Sales.sqlproj").write_text('<Project Sdk="Microsoft.Build.Sql/2.3.0" />\n', encoding="utf-8")
    done = init(tmp_path, "Sales")
    assert done["folder"] == "Sales" and done["layout"] == "schema"
    assert json.loads(run(tmp_path, "sqlproj").stdout)["path"] == "Sales/Sales.sqlproj"
