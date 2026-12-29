"""#129: static data whose identity column is not in the key its rows are matched on.

A `Code int PRIMARY KEY` table with a separate `Id int IDENTITY`: the repo's row (1, 9)
matches the database's (1, 8) on Code, an identity value cannot be updated, and neither
the INSERT nor the DELETE branch of the MERGE fires. The run was reported as applied and
Id stayed 8. Such a table is refused, and a file that is already tracked is held.
"""

from __future__ import annotations

import json
import subprocess

import pytest
from click.testing import CliRunner

from coop_sqlsc import catalog, cli_release, data, locks
from coop_sqlsc import cli as cli_mod
from coop_sqlsc.compare import compare
from coop_sqlsc.config import Target
from coop_sqlsc.deploy import build_plan
from coop_sqlsc.objects import ObjectKey
from coop_sqlsc.sync import SyncRecord

from .test_unread_catalog import HEALTHY, fake_connection

TARGET = Target(name="dev", kind="sql_server", server="", database="Fixture", auth="entra")
KEY = ObjectKey("data", "dbo", "T")

# name, type, max_length, precision, scale, is_identity, is_computed, is_nullable
CODE = ("Code", "int", 4, 10, 0, False, False, False)
ID = ("Id", "int", 4, 10, 0, True, False, False)
PLAIN_ID = ("Id", "int", 4, 10, 0, False, False, False)
LABEL = ("Label", "nvarchar", 40, 0, 0, False, False, True)
ON_CODE, ON_ID = [("PK", "PK_T", "Code")], [("PK", "PK_T", "Id")]


class Table:
    """One table's static-data answers, as the server gives them."""

    def __init__(self, columns, keys, rows=()):
        self.columns, self.keys, self.rows = columns, keys, list(rows)
        self.ran: list[str] = []
        self.autocommit = True

    def cursor(self):
        return self

    def execute(self, sql, *params):
        self.ran.append(sql)
        return self

    def fetchone(self):
        return (0,)

    def fetchall(self):
        sql = self.ran[-1]
        if sql == data.COLUMNS_SQL:
            return self.columns
        if sql == data.KEY_SQL:
            return self.keys
        return self.rows if " FROM dbo.T ORDER BY " in sql else []

    def commit(self): ...

    def rollback(self): ...

    def close(self): ...

    @property
    def writes(self) -> list[str]:
        return [s for s in self.ran if "MERGE" in s or "DELETE" in s or "IDENTITY_INSERT" in s]


def script(columns, keys, rows) -> str:
    return data.script_data(Table(columns, keys, rows), KEY, TARGET)[0]


def old_file(columns, keys, rows) -> str:
    """The file earlier versions wrote for a table that is refused now."""
    held = [
        data.DataColumn(c[0], c[1], "nvarchar(20)" if c is LABEL else "int", c[5], data._kind(c[1])) for c in columns
    ]
    return data.render(KEY, held, keys, rows)


def plan(db: str | None, repo: str):
    changes = compare({} if db is None else {KEY: db}, {KEY: repo}, SyncRecord(None))
    return build_plan(changes, allow_drops=False)


# --- the table is refused ---------------------------------------------------------------------


@pytest.mark.parametrize("kind, label", [("PK", "primary key"), ("UQ", "unique constraint K")])
@pytest.mark.parametrize("columns", [[CODE, ID], [ID, CODE, LABEL]])
def test_an_identity_column_outside_the_match_key_is_refused(kind, label, columns):
    with pytest.raises(data.DataError) as caught:
        script(columns, [(kind, "K", "Code")], [])
    message = str(caught.value)
    assert "identity column (Id)" in message and label in message and "migration" in message


def test_data_add_refuses_it_and_leaves_an_existing_file(repo):
    before = repo.file.read_text(encoding="utf-8")
    result = repo.run("--json", "data", "add", "dbo.T")
    assert result.exit_code == 2
    error = json.loads(result.output)["error"]
    assert error["kind"] == "data" and "identity column (Id)" in error["message"]
    assert repo.file.read_text(encoding="utf-8") == before


# --- controls: what worked before still does ------------------------------------------------------


def test_an_identity_match_key_still_applies():
    want, have = script([ID, LABEL], ON_ID, [("9", "a")]), script([ID, LABEL], ON_ID, [("8", "a")])
    (step,) = plan(have, want).runnable
    text = "\n".join(step.statements)
    assert step.action == "data" and "ON target.Id = source.Id" in text
    assert "WHEN NOT MATCHED BY TARGET THEN" in text and "WHEN NOT MATCHED BY SOURCE THEN" in text


def test_a_matched_row_with_the_same_identity_still_updates():
    want, have = script([ID, LABEL], ON_ID, [("8", "new")]), script([ID, LABEL], ON_ID, [("8", "old")])
    (step,) = plan(have, want).runnable
    assert "Label = source.Label" in "\n".join(step.statements)


def test_an_identity_that_is_part_of_the_key_still_applies():
    keys = [("PK", "PK_T", "Code"), ("PK", "PK_T", "Id")]
    want, have = script([CODE, ID], keys, [("1", "9")]), script([CODE, ID], keys, [("1", "8")])
    (step,) = plan(have, want).runnable
    assert "ON target.Code = source.Code AND target.Id = source.Id" in "\n".join(step.statements)


@pytest.mark.parametrize("columns", [[CODE, LABEL], [CODE, PLAIN_ID, LABEL]])
def test_a_table_without_an_identity_still_applies(columns):
    rest = [("7",)] if len(columns) == 3 else [()]
    want = script(columns, ON_CODE, [("1", *rest[0], "new")])
    have = script(columns, ON_CODE, [("1", *rest[0], "old")])
    (step,) = plan(have, want).runnable
    assert step.action == "data" and "IDENTITY_INSERT" not in "\n".join(step.statements)


# --- a file that is already tracked: its own MERGE is what cannot work -------------------------------


@pytest.mark.parametrize("columns, rows", [([CODE, ID], [(1, 9)]), ([CODE, ID, LABEL], [(1, 9, "ON x")])])
def test_an_old_file_is_held_whatever_the_database_holds(columns, rows):
    text = old_file(columns, ["Code"], rows)
    healthy = script([ID, CODE], ON_ID, [("8", "1")])  # there the key is Id already
    for db in (healthy, None):  # None: the table is not there yet
        made = plan(db, text)
        assert made.runnable == []
        (step,) = made.held_back
        assert step.action == "manual" and "identity column (Id)" in step.notes[0]
        assert "MERGE" not in made.script(TARGET)


def test_names_that_need_brackets_are_read_from_the_file():
    names = ["Code, x] = source.y", "Id AS z", "Id"]
    columns = [data.DataColumn(n, "int", "int", n == "Id AS z", "num") for n in names]
    text = data.render(KEY, columns, names[:1], [(1, 9, 3)])
    assert data.identity_outside_key(text) == ["[Id AS z]"]
    assert data.identity_outside_key(data.render(KEY, columns, names[:2], [(1, 9, 3)])) == []


# --- through the CLI -----------------------------------------------------------------------------------


class Repo:
    def __init__(self, path, table):
        self.path, self.table = path, table
        self.file = path / "database" / "Data" / "dbo.T.sql"

    def run(self, *args: str):
        return CliRunner().invoke(cli_mod.main, ["--config", str(self.path / "sqlsc.yml"), *args])

    def json(self, *args: str) -> dict:
        result = self.run("--json", *args)
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.path, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """dbo.T holds (Code 1, Id 8); the repo has tracked it since before #129, with (1, 9)."""
    table = Table([CODE, ID], ON_CODE, [("1", "8")])
    monkeypatch.setattr(cli_mod, "open_connection", lambda target: table)
    monkeypatch.setattr(cli_release, "open_connection", lambda target: table)
    monkeypatch.setattr(
        cli_mod, "read_database", lambda conn, target: catalog.read_database(fake_connection(HEALTHY), target)
    )
    monkeypatch.setattr(
        locks, "lookup", lambda conn, name: type("Found", (), {"type": "table", "schema": "dbo", "name": "T"})()
    )
    made = Repo(tmp_path, table)
    made.run("init", "--layout", "type", "--kind", "sql_server", "--server", "s", "--database", "Fixture")
    made.git("init", "-q")
    made.git("config", "user.email", "dev@example.com")
    made.git("config", "user.name", "Dev")
    made.json("commit", "-m", "Baseline")
    made.file.parent.mkdir(parents=True)
    made.file.write_text(old_file([CODE, ID], ["Code"], [(1, 9)]), encoding="utf-8")
    made.git("add", ".")
    made.git("commit", "-qm", "Tracked by an earlier version")
    table.ran.clear()
    return made


def test_a_tracked_file_is_held_by_every_command(repo):
    before, head = repo.file.read_text(encoding="utf-8"), repo.git("rev-parse", "HEAD")
    status = repo.json("status")
    assert status["unread"] == ["Data/dbo.T.sql"] and status["changes"] == []
    assert any("identity column (Id)" in w for w in status["warnings"])
    assert repo.json("script")["files"] == []
    assert repo.json("commit", "-m", "While held")["commit"] is None
    for args in (["get-latest"], ["get-latest", "--force"], ["get-latest", "--dry-run"], ["deploy", "--dry-run"]):
        answer = repo.json(*args)
        assert answer["applied"] is False and answer["steps"] == [], args
        assert any("identity column (Id)" in w for w in answer["warnings"]), args
    assert repo.table.writes == []
    assert repo.file.read_text(encoding="utf-8") == before
    assert repo.git("rev-parse", "HEAD") == head and repo.git("status", "--porcelain") == ""


@pytest.mark.parametrize("args", [["get-latest"], ["deploy", "--dry-run"]])
def test_the_text_output_does_not_say_the_database_matches(repo, args):
    result = repo.run(*args)
    text = " ".join(result.output.split())
    assert result.exit_code == 0 and "already matches the repo" not in text
    assert "1 file(s) could not be compared" in text and "identity column (Id)" in text


def test_an_old_file_is_held_back_where_the_identity_is_the_key_then_commit_rewrites_it(repo):
    """The way out: a migration makes Id the key, and commit writes the file again."""
    repo.table.columns, repo.table.keys, repo.table.rows = [ID, CODE], ON_ID, [("8", "1")]
    answer = repo.json("get-latest", "--force")
    assert answer["applied"] is False and repo.table.writes == []
    assert [(s["object"], s["action"]) for s in answer["held_back"]] == [("[dbo].[T]", "manual")]
    repo.json("script", "--force", "dbo.T")
    assert "Rows are matched on Id." in repo.file.read_text(encoding="utf-8")
    assert repo.json("status")["unread"] == []
