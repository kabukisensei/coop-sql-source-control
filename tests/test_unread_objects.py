"""An object the database has but could not give sqlsc is unknown, not dropped.

#77: a module the catalog lists whose definition comes back NULL (WITH ENCRYPTION, or a
login without VIEW DEFINITION) or not at all. #78: a tracked static-data table that is
still there but whose rows cannot be read as static data (no key now, a column type
static data cannot hold). Either way the file, HEAD and the sync record stay as they
are until a healthy read, and a genuine drop is still a deletion.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from coop_sqlsc import catalog, data
from coop_sqlsc import cli as cli_mod
from coop_sqlsc.compare import DELETED, comparable, compare
from coop_sqlsc.config import Target
from coop_sqlsc.objects import ObjectKey
from coop_sqlsc.sync import SyncRecord

from .test_unread_catalog import HEALTHY, fake_connection

TARGET = Target(name="dev", kind="sql_server", server="", database="Fixture", auth="entra")
VIEW = ObjectKey("view", "dbo", "vT")
DATA = ObjectKey("data", "dbo", "T")
VIEW_ROW = (2, "CREATE VIEW dbo.vT AS SELECT Id FROM dbo.T", True, True)


def without_view_definition(rows: dict, how: str) -> dict:
    """The catalog still lists dbo.vT; its definition is NULL or has no row."""
    modules = [r for r in rows[catalog.MODULES_SQL] if r[0] != 2]
    if how == "null":
        modules.append((2, None, True, True))
    return {**rows, catalog.MODULES_SQL: modules}


# --- the catalog read --------------------------------------------------------------------


@pytest.mark.parametrize("how", ["null", "missing"])
def test_a_listed_module_without_a_definition_is_unread(how):
    result = catalog.read_database(fake_connection(without_view_definition(HEALTHY, how)), TARGET)
    assert VIEW not in result.objects
    assert list(result.unread_objects) == [VIEW]
    assert "[dbo].[vT]" in result.unread_objects[VIEW]
    # Nothing claims encryption as a fact: NULL can also be a missing permission.
    assert "VIEW DEFINITION" in result.unread_objects[VIEW] or "no definition row" in result.unread_objects[VIEW]
    assert result.unread == {}
    assert ObjectKey("table", "dbo", "T") in result.objects


def test_a_healthy_read_has_no_unread_objects():
    result = catalog.read_database(fake_connection(HEALTHY), TARGET)
    assert VIEW in result.objects and result.unread_objects == {}


def test_compare_keeps_the_record_of_a_held_object():
    sync = SyncRecord(None)
    sync.record(VIEW, comparable(VIEW, "CREATE VIEW dbo.vT AS SELECT 1 AS Id;\nGO\n"))
    assert compare({}, {}, sync, held={VIEW}) == []
    assert VIEW in sync
    compare({}, {}, sync)
    assert VIEW not in sync, "an object gone from both sides, and not held, is forgotten"


# --- static data: what is absent, what is unread -------------------------------------------


class DataConn:
    """Answers the static-data queries for one table."""

    def __init__(self, columns, keys):
        self.columns, self.keys = columns, keys

    def cursor(self):
        return self

    def execute(self, sql, *params):
        self.sql = sql
        return self

    def fetchall(self):
        if self.sql == data.COLUMNS_SQL:
            return self.columns
        if self.sql == data.KEY_SQL:
            return self.keys
        return [("1",)]


INT_ID = ("Id", "int", 4, 10, 0, False, False, False)
PK = ("PK", "PK_T", "Id")


@pytest.mark.parametrize(
    "columns, keys, why",
    [
        ([INT_ID], [], "no primary key"),
        ([INT_ID, ("Shape", "geometry", -1, 0, 0, False, False, False)], [PK], "geometry"),
    ],
)
def test_a_present_table_that_cannot_be_read_as_data_is_unread(columns, keys, why):
    into: dict = {}
    unread: dict = {}
    warnings = cli_mod._read_static_data(DataConn(columns, keys), TARGET, [DATA], into, unread=unread)
    assert into == {} and warnings == []
    assert list(unread) == [DATA] and why in unread[DATA]


def test_a_missing_table_is_absent_not_unread():
    into: dict = {}
    unread: dict = {}
    cli_mod._read_static_data(DataConn([], []), TARGET, [DATA], into, unread=unread)
    assert into == {} and unread == {}


# --- through the CLI ------------------------------------------------------------------------


def run(root, *args: str):
    return CliRunner().invoke(cli_mod.main, ["--config", str(root / "sqlsc.yml"), *args])


class Repo:
    def __init__(self, path: Path):
        self.path = path
        self.rows = dict(HEALTHY)
        self.data_columns = [INT_ID]
        self.data_keys = [PK]
        self.executed: list[str] = []

    def __truediv__(self, other: str) -> Path:
        return self.path / other

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.path, check=True, capture_output=True, text=True).stdout.strip()

    def sync_has(self, key: ObjectKey) -> bool:
        return key in SyncRecord.load(self.path, "dev")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    fixture = Repo(tmp_path)

    class Conn:
        autocommit = True

        def cursor(self):
            return self

        def execute(self, sql, *params):
            self.sql = sql
            fixture.executed.append(sql)
            if sql.startswith("CREATE VIEW dbo.vNew"):
                fixture.rows = {
                    **fixture.rows,
                    catalog.OBJECTS_SQL: [*fixture.rows[catalog.OBJECTS_SQL], (3, "dbo", "vNew", "V")],
                    catalog.MODULES_SQL: [*fixture.rows[catalog.MODULES_SQL], (3, sql, True, True)],
                }
            return self

        def fetchone(self):
            return (0,)

        def fetchall(self):
            if self.sql == data.COLUMNS_SQL:
                return fixture.data_columns
            if self.sql == data.KEY_SQL:
                return fixture.data_keys
            if self.sql.startswith(("SELECT CAST(Id ", "SELECT CAST([Id] ")):
                return [("1",), ("2",)]
            return []

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(cli_mod, "open_connection", lambda target: Conn())
    monkeypatch.setattr(
        cli_mod, "read_database", lambda conn, target: catalog.read_database(fake_connection(fixture.rows), target)
    )
    run(tmp_path, "init", "--layout", "type", "--kind", "sql_server", "--server", "s", "--database", "Fixture")
    # Track dbo.T's rows: the Data file is the switch.
    columns, key_columns = data.track_columns(Conn(), DATA)
    text = data.render(DATA, columns, key_columns, [("1",), ("2",)])
    (tmp_path / "database" / "Data").mkdir(parents=True)
    (tmp_path / "database" / "Data" / "dbo.T.sql").write_text(text, encoding="utf-8")
    fixture.git("init", "-q")
    fixture.git("config", "user.email", "dev@example.com")
    fixture.git("config", "user.name", "Dev")
    first = run(tmp_path, "--json", "commit", "-m", "Baseline")
    assert first.exit_code == 0, first.output
    assert fixture.sync_has(VIEW) and fixture.sync_has(DATA)
    return fixture


def view_file(repo: Repo) -> Path:
    return repo / "database" / "Views" / "dbo.vT.sql"


def data_file(repo: Repo) -> Path:
    return repo / "database" / "Data" / "dbo.T.sql"


def assert_held(repo: Repo, key: ObjectKey, path: Path, before: str, head: str) -> None:
    assert path.read_text(encoding="utf-8") == before
    assert repo.git("rev-parse", "HEAD") == head
    assert repo.git("status", "--porcelain") == ""
    assert repo.sync_has(key), "the sync record must survive the unread run"


@pytest.mark.parametrize("how", ["null", "missing"])
def test_an_unread_view_is_held_by_every_command_then_recovers(repo, how):
    path = view_file(repo)
    before, head = path.read_text(encoding="utf-8"), repo.git("rev-parse", "HEAD")
    repo.rows = without_view_definition(HEALTHY, how)

    status = json.loads(run(repo, "--json", "status").output)
    assert status["unread"] == ["Views/dbo.vT.sql"]
    assert [c for c in status["changes"] if c["action"] == DELETED] == []
    assert any("[dbo].[vT] was not compared" in w for w in status["warnings"])
    assert_held(repo, VIEW, path, before, head)

    result = run(repo, "--json", "script")
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["files"] == []
    assert_held(repo, VIEW, path, before, head)

    result = run(repo, "--json", "commit", "-m", "While unread")
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["commit"] is None
    assert_held(repo, VIEW, path, before, head)

    result = run(repo, "--json", "get-latest")
    assert result.exit_code == 0, result.output
    assert not [s for s in repo.executed if "vT" in s], "nothing may be applied for the held view"
    assert_held(repo, VIEW, path, before, head)

    # A healthy read again: in sync, nothing to do, the record still there.
    repo.rows = dict(HEALTHY)
    status = json.loads(run(repo, "--json", "status").output)
    assert status["unread"] == [] and status["changes"] == []
    assert_held(repo, VIEW, path, before, head)


def test_a_repo_edit_to_an_unread_view_waits_for_a_healthy_read(repo):
    path = view_file(repo)
    path.write_text("CREATE VIEW dbo.vT AS SELECT Id, 1 AS One FROM dbo.T\nGO\n", encoding="utf-8")
    repo.rows = without_view_definition(HEALTHY, "null")
    result = run(repo, "--json", "get-latest", "--force")
    assert result.exit_code == 0, result.output
    assert not [s for s in repo.executed if "vT" in s]
    repo.rows = dict(HEALTHY)
    status = json.loads(run(repo, "--json", "status").output)
    assert [(c["object"], c["origin"]) for c in status["changes"]] == [("[dbo].[vT]", "repo")]


def test_a_view_stays_held_through_an_update_that_applies_other_objects(repo):
    path = view_file(repo)
    (repo / "database" / "Views" / "dbo.vNew.sql").write_text(
        "CREATE VIEW dbo.vNew AS SELECT 1 AS One\nGO\n", encoding="utf-8"
    )
    repo.rows = without_view_definition(HEALTHY, "null")
    result = run(repo, "--json", "get-latest")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["done"] == ["[dbo].[vNew]"]
    assert payload["still_different"] == []
    assert path.is_file() and repo.sync_has(VIEW)


def test_a_dropped_view_is_still_a_deletion(repo):
    path = view_file(repo)
    repo.rows = {
        **HEALTHY,
        catalog.OBJECTS_SQL: [r for r in HEALTHY[catalog.OBJECTS_SQL] if r[2] != "vT"],
        catalog.MODULES_SQL: [r for r in HEALTHY[catalog.MODULES_SQL] if r[0] != 2],
    }
    status = json.loads(run(repo, "--json", "status").output)
    assert status["unread"] == []
    assert [(c["object"], c["action"], c["origin"]) for c in status["changes"]] == [("[dbo].[vT]", DELETED, "database")]
    result = run(repo, "--json", "commit", "-m", "Drop vT")
    assert result.exit_code == 0, result.output
    assert not path.exists()
    assert "Views/dbo.vT.sql" not in repo.git("ls-files")
    assert not repo.sync_has(VIEW)


@pytest.mark.parametrize("change", ["key", "type"])
def test_unreadable_static_data_is_held_then_recovers(repo, change):
    path = data_file(repo)
    before, head = path.read_text(encoding="utf-8"), repo.git("rev-parse", "HEAD")
    if change == "key":
        repo.data_keys = []
    else:
        repo.data_columns = [INT_ID, ("Shape", "geometry", -1, 0, 0, False, False, False)]

    status = json.loads(run(repo, "--json", "status").output)
    assert status["unread"] == ["Data/dbo.T.sql"]
    assert status["changes"] == []
    assert any("static data could not be read" in w for w in status["warnings"])
    assert_held(repo, DATA, path, before, head)

    assert json.loads(run(repo, "--json", "script").output)["files"] == []
    assert_held(repo, DATA, path, before, head)
    assert json.loads(run(repo, "--json", "commit", "-m", "While unread").output)["commit"] is None
    assert_held(repo, DATA, path, before, head)
    result = run(repo, "--json", "get-latest")
    assert result.exit_code == 0, result.output
    assert not [s for s in repo.executed if s.startswith("MERGE") or "Static data" in s]
    assert_held(repo, DATA, path, before, head)

    repo.data_keys, repo.data_columns = [PK], [INT_ID]
    status = json.loads(run(repo, "--json", "status").output)
    assert status["unread"] == [] and status["changes"] == []
    assert_held(repo, DATA, path, before, head)


def test_data_remove_still_stops_tracking_an_unreadable_table(repo):
    repo.data_keys = []
    result = run(repo, "--json", "data", "remove", "dbo.T")
    assert result.exit_code == 0, result.output
    assert not data_file(repo).exists()
    result = run(repo, "--json", "commit", "-m", "Stop tracking dbo.T")
    assert result.exit_code == 0, result.output
    assert "Data/dbo.T.sql" not in repo.git("ls-files")


def test_a_dropped_table_still_removes_its_static_data(repo):
    repo.data_columns = []  # sys.columns has nothing for it: the table is gone
    status = json.loads(run(repo, "--json", "status").output)
    assert status["unread"] == []
    assert ("[dbo].[T]", "data", DELETED) in [(c["object"], c["type"], c["action"]) for c in status["changes"]]
    assert run(repo, "script").exit_code == 0
    assert not data_file(repo).exists()


# --- status says when the comparison was incomplete (#109) -----------------------------------
#
# What is held out of the comparison leaves `changes` empty, and an empty `changes` used
# to read as "the repo matches the database" with exit 0 from `status --exit-code`.

MATCH = "The repo matches the database"
COMPLETE = {"complete": True, "reasons": []}
EXIT_INCOMPLETE = 3


def with_view(rows: dict, name: str, definition: str | None, schema: str = "dbo") -> dict:
    """One more view in the catalog (object id 3); a None definition is one the database keeps to itself."""
    return {
        **rows,
        catalog.OBJECTS_SQL: [*rows[catalog.OBJECTS_SQL], (3, schema, name, "V")],
        catalog.MODULES_SQL: [*rows[catalog.MODULES_SQL], (3, definition, True, True)],
    }


def strict_status(repo: Repo) -> tuple[int, str, dict]:
    """`status --exit-code` as text and as JSON, which must exit alike: (exit code, text, JSON document)."""
    text = run(repo, "status", "--exit-code")
    as_json = run(repo, "--json", "status", "--exit-code")
    assert text.exit_code == as_json.exit_code, (text.output, as_json.output)
    return text.exit_code, text.output, json.loads(as_json.output)


def fail_catalog_reads(repo: Repo, monkeypatch, *statements: str) -> None:
    monkeypatch.setattr(
        cli_mod,
        "read_database",
        lambda conn, target: catalog.read_database(fake_connection(repo.rows, set(statements)), target),
    )


def add_migration_script(repo: Repo) -> None:
    folder = repo / "database" / "Migrations"
    folder.mkdir()
    (folder / "001_backfill.sql").write_text("UPDATE dbo.T SET Id = Id;\nGO\n", encoding="utf-8")


def unreadable_history(conn):
    raise RuntimeError("SELECT denied on sqlsc.Migration")


def kinds(status: dict) -> list[str]:
    return [reason["kind"] for reason in status["completeness"]["reasons"]]


def test_a_true_match_is_complete_and_exits_0(repo):
    code, text, status = strict_status(repo)
    assert code == 0
    assert MATCH in text and "incomplete" not in text
    assert status["changes"] == [] and status["completeness"] == COMPLETE


def test_verified_drift_is_complete_and_exits_1(repo):
    repo.rows = with_view(HEALTHY, "vNew", "CREATE VIEW dbo.vNew AS SELECT 1 AS One")
    code, text, status = strict_status(repo)
    assert code == 1
    assert "vNew" in text and MATCH not in text and "incomplete" not in text
    assert [c["object"] for c in status["changes"]] == ["[dbo].[vNew]"]
    assert status["completeness"] == COMPLETE


@pytest.mark.parametrize("how", ["null", "missing"])
def test_an_unread_tracked_object_is_incomplete_not_a_match(repo, how):
    repo.rows = without_view_definition(HEALTHY, how)
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and MATCH not in text
    assert status["ok"] is True and status["changes"] == []
    assert status["unread"] == ["Views/dbo.vT.sql"]
    assert status["completeness"]["complete"] is False
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["object"], reason["type"]) == ("object_unread", "[dbo].[vT]", "view")
    assert (reason["path"], reason["tracked"]) == ("Views/dbo.vT.sql", True)
    assert "[dbo].[vT]" in reason["detail"]


def test_an_unread_object_the_repo_does_not_have_is_incomplete_too(repo):
    """No file is held for it, so `unread` (the held files) stays empty: before #109
    only a warning's text told this run from a match."""
    repo.rows = with_view(HEALTHY, "vHidden", None)
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and MATCH not in text
    assert status["changes"] == [] and status["unread"] == []
    assert status["completeness"]["complete"] is False
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["object"]) == ("object_unread", "[dbo].[vHidden]")
    assert (reason["path"], reason["tracked"]) == ("Views/dbo.vHidden.sql", False)
    assert not (repo / "database" / "Views" / "dbo.vHidden.sql").exists()


def test_unreadable_static_data_is_incomplete(repo):
    repo.data_keys = []
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE and "incomplete" in text and MATCH not in text
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["type"], reason["path"]) == ("object_unread", "data", "Data/dbo.T.sql")


def test_a_skipped_facet_is_incomplete_and_names_the_held_files(repo, monkeypatch):
    fail_catalog_reads(repo, monkeypatch, catalog.INDEXES_SQL)
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and MATCH not in text
    assert status["changes"] == [] and status["unread"] == ["Tables/dbo.T.sql"]
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["type"], reason["paths"]) == ("catalog_facet_unread", "table", ["Tables/dbo.T.sql"])
    assert "indexes" in reason["detail"]


def test_two_failed_facets_both_appear_and_the_table_is_held_once(repo, monkeypatch):
    """Keys and indexes fail in the same read: each is its own reason, in the order they
    failed, and dbo.T is still one held file under one warning."""
    fail_catalog_reads(repo, monkeypatch, catalog.KEYS_SQL, catalog.INDEXES_SQL)
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE and "incomplete" in text and MATCH not in text
    assert status["changes"] == [] and status["unread"] == ["Tables/dbo.T.sql"]
    reasons = status["completeness"]["reasons"]
    assert len(reasons) == 2, "the second failed read must not be lost"
    assert [(r["kind"], r["type"], r["facet"]) for r in reasons] == [
        ("catalog_facet_unread", "table", "keys"),
        ("catalog_facet_unread", "table", "indexes"),
    ]
    assert [r["paths"] for r in reasons] == [["Tables/dbo.T.sql"], ["Tables/dbo.T.sql"]]
    assert "keys could not be read" in reasons[0]["detail"]
    assert "indexes could not be read" in reasons[1]["detail"]
    assert len([w for w in status["warnings"] if "No table was compared" in w]) == 1
    assert cli_mod._incomplete_text(reasons) == "1 object type(s) not read", "two reads, one type"


def test_a_skipped_facet_with_no_local_file_is_incomplete(repo, monkeypatch):
    """The repo dropped the schema and the database still has it: a real difference,
    which a failed schema read hides without holding any file."""
    repo.git("rm", "-q", "database/Security/Schemas/sales.sql")
    repo.git("commit", "-q", "-m", "Drop the sales schema")
    code, _, status = strict_status(repo)
    assert code == 1 and [c["object"] for c in status["changes"]] == ["[sales]"]

    fail_catalog_reads(repo, monkeypatch, catalog.SCHEMAS_SQL)
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and MATCH not in text
    assert status["changes"] == [] and status["unread"] == []
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["type"], reason["paths"]) == ("catalog_facet_unread", "schema", [])
    assert "schemas" in reason["detail"]


def test_a_merge_conflict_is_incomplete(repo):
    view_file(repo).write_text(
        "CREATE VIEW dbo.vT AS\n<<<<<<< HEAD\nSELECT Id FROM dbo.T\n=======\nSELECT 1 AS Id\n>>>>>>> theirs\nGO\n",
        encoding="utf-8",
    )
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and MATCH not in text
    assert status["changes"] == [] and status["conflicted"] == ["Views/dbo.vT.sql"]
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["object"], reason["path"]) == ("merge_conflict", "[dbo].[vT]", "Views/dbo.vT.sql")


def test_an_unmerged_file_without_markers_is_incomplete(repo):
    """A modify/delete conflict: this branch changed dbo.vT, the merged branch deleted it.
    Git leaves this branch's file on disk whole, with no markers, and lists the path as
    unmerged. The file equals HEAD and the database, which used to read as a match."""
    path = "database/Views/dbo.vT.sql"
    repo.git("checkout", "-q", "-b", "theirs")
    repo.git("rm", "-q", path)
    repo.git("commit", "-q", "-m", "Drop vT")
    repo.git("checkout", "-q", "-")
    changed = (2, "CREATE VIEW dbo.vT AS SELECT Id, 1 AS One FROM dbo.T", True, True)
    repo.rows = {**HEALTHY, catalog.MODULES_SQL: [changed]}
    assert run(repo, "--json", "commit", "-m", "Change vT").exit_code == 0
    assert strict_status(repo)[0] == 0  # the file, HEAD and the database agree

    merge = subprocess.run(["git", "merge", "theirs"], cwd=repo.path, capture_output=True, text=True)
    assert merge.returncode != 0 and "CONFLICT (modify/delete)" in merge.stdout
    on_disk = view_file(repo).read_text(encoding="utf-8")
    assert "1 AS One" in on_disk and "<<<<<<<" not in on_disk
    assert repo.git("show", f"HEAD:{path}") == on_disk.strip()

    code, text, status = strict_status(repo)
    assert status["git"]["unmerged"] == [path]
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and MATCH not in text
    assert status["changes"] == [] and status["conflicted"] == [] and status["unread"] == []
    assert status["completeness"]["complete"] is False
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["object"], reason["path"]) == ("merge_conflict", "[dbo].[vT]", "Views/dbo.vT.sql")
    assert "unmerged" in reason["detail"]
    assert any("Views/dbo.vT.sql is still unmerged" in w for w in status["warnings"])

    # Markers in a file git also lists as unmerged: one reason for the path, not two.
    view_file(repo).write_text(
        "CREATE VIEW dbo.vT AS\n<<<<<<< HEAD\nSELECT Id FROM dbo.T\n=======\nSELECT 1 AS Id\n>>>>>>> theirs\nGO\n",
        encoding="utf-8",
    )
    code, _, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE and status["git"]["unmerged"] == [path]
    assert status["conflicted"] == ["Views/dbo.vT.sql"]
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["path"]) == ("merge_conflict", "Views/dbo.vT.sql")
    assert "markers" in reason["detail"] and "unmerged" not in reason["detail"]

    # Out of scope, the unmerged file is not part of the comparison, so it is no gap in it.
    exclude_dbo(repo)
    code, text, status = strict_status(repo)
    assert status["git"]["unmerged"] == [path]
    assert code == 0 and MATCH in text and status["completeness"] == COMPLETE


def test_an_unknown_migration_history_is_incomplete_when_the_repo_has_scripts(repo, monkeypatch):
    add_migration_script(repo)
    # Read: the script is known to be pending, which is a difference, not a gap.
    code, _, status = strict_status(repo)
    assert code == 1 and status["completeness"] == COMPLETE
    assert len(status["migrations"]["pending"]) == 1

    monkeypatch.setattr(cli_mod.migrations_mod, "read_applied", unreadable_history)
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and MATCH not in text
    assert status["migrations"]["pending"] == [] and status["migrations"]["history_unknown"] is True
    (reason,) = status["completeness"]["reasons"]
    assert reason["kind"] == "migration_history_unknown" and "SELECT denied" in reason["detail"]


def test_a_history_nothing_needs_is_not_read_and_not_missed(repo, monkeypatch):
    monkeypatch.setattr(cli_mod.migrations_mod, "read_applied", unreadable_history)
    code, text, status = strict_status(repo)  # no Migrations/ scripts: nothing to know
    assert code == 0 and MATCH in text and status["completeness"] == COMPLETE


def test_incomplete_with_differences_shows_both_and_exits_3(repo):
    """An unread dbo.vT next to a readable new dbo.vNew: both are shown, and the exit code
    is the incomplete one, not 1. Exit 1 is drift from a complete comparison; with a gap,
    the differences listed are not known to be all of them."""
    repo.rows = with_view(without_view_definition(HEALTHY, "null"), "vNew", "CREATE VIEW dbo.vNew AS SELECT 1 AS One")
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert "vNew" in text and "1 new" in text and "incomplete" in text and MATCH not in text
    assert [(c["object"], c["action"]) for c in status["changes"]] == [("[dbo].[vNew]", "new")]
    assert status["summary"] == {"new": 1, "changed": 0, "deleted": 0}
    assert status["completeness"]["complete"] is False and kinds(status) == ["object_unread"]
    assert status["unread"] == ["Views/dbo.vT.sql"]
    (reason,) = status["completeness"]["reasons"]
    assert (reason["object"], reason["path"], reason["tracked"]) == ("[dbo].[vT]", "Views/dbo.vT.sql", True)

    # Readable again, the same new view is confirmed drift: exit 1 from a complete comparison.
    repo.rows = with_view(HEALTHY, "vNew", "CREATE VIEW dbo.vNew AS SELECT 1 AS One")
    code, _, status = strict_status(repo)
    assert code == 1 and status["completeness"] == COMPLETE


def test_a_pending_migration_next_to_an_unread_object_exits_3(repo):
    """A script known to be pending is a difference (exit 1 on its own); an unread
    object beside it makes the run incomplete, and that is the exit code it gets."""
    add_migration_script(repo)
    code, _, status = strict_status(repo)
    assert code == 1 and status["completeness"] == COMPLETE

    repo.rows = without_view_definition(HEALTHY, "null")
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and "migration script(s) have not run" in text and MATCH not in text
    assert status["changes"] == [] and len(status["migrations"]["pending"]) == 1
    assert status["migrations"]["history_unknown"] is False
    assert status["completeness"]["complete"] is False and kinds(status) == ["object_unread"]


def test_every_gap_gets_its_own_typed_reason(repo, monkeypatch):
    add_migration_script(repo)
    monkeypatch.setattr(cli_mod.migrations_mod, "read_applied", unreadable_history)
    fail_catalog_reads(repo, monkeypatch, catalog.KEYS_SQL)
    repo.rows = with_view(HEALTHY, "vHidden", None)
    view_file(repo).write_text("<<<<<<< HEAD\nCREATE VIEW dbo.vT AS SELECT 1 AS Id\n=======\n>>>>>>> theirs\n")
    code, _, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert sorted(kinds(status)) == [
        "catalog_facet_unread",
        "merge_conflict",
        "migration_history_unknown",
        "object_unread",
    ]


def test_without_exit_code_an_incomplete_status_still_exits_0(repo):
    """--exit-code is the strict check; a plain status (what the SSMS add-in and coop-agent
    run) keeps answering exit 0 and `ok: true`, with the gap in `completeness`."""
    repo.rows = without_view_definition(HEALTHY, "null")
    result = run(repo, "--json", "status")
    assert result.exit_code == 0, result.output
    status = json.loads(result.output)
    assert status["ok"] is True and status["completeness"]["complete"] is False
    text = run(repo, "status")
    assert text.exit_code == 0 and "incomplete" in text.output and MATCH not in text.output


def test_an_excluded_schema_is_not_a_gap(repo):
    """What sqlsc.yml leaves out was never to be compared: an unreadable view there is no unread result."""
    hidden = with_view(HEALTHY, "vS", None, schema="sales")
    repo.rows = hidden
    assert strict_status(repo)[0] == EXIT_INCOMPLETE  # in scope, it is one

    config = repo / "sqlsc.yml"
    config.write_text(config.read_text(encoding="utf-8") + "exclude_schemas: [sales]\n", encoding="utf-8")
    code, text, status = strict_status(repo)
    assert code == 0 and MATCH in text and "incomplete" not in text
    assert status["changes"] == [] and status["completeness"] == COMPLETE


def exclude_dbo(repo: Repo) -> None:
    config = repo / "sqlsc.yml"
    config.write_text(config.read_text(encoding="utf-8") + "exclude_schemas: [dbo]\n", encoding="utf-8")


def test_a_failed_facet_for_an_excluded_schema_is_not_a_gap(repo, monkeypatch):
    """The collation is read before the tables are listed, and only tables use it. With
    dbo left out the one table, dbo.T, is out of scope: the failed read describes nothing
    that is compared, and sales still is, in full."""
    fail_catalog_reads(repo, monkeypatch, catalog.COLLATION_SQL)
    code, _, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE and status["unread"] == ["Tables/dbo.T.sql"]  # in scope, it is a gap

    exclude_dbo(repo)
    code, text, status = strict_status(repo)
    assert code == 0 and MATCH in text and "incomplete" not in text
    assert status["changes"] == [] and status["unread"] == []
    assert status["completeness"] == COMPLETE
    assert not any("No table was compared" in w for w in status["warnings"])
    assert any("Skipped collation" in w for w in status["warnings"]), "the failed read itself is still reported"


def test_a_failed_facet_is_a_gap_for_a_table_still_in_scope(repo, monkeypatch):
    """dbo is left out, but the database has a table in sales that the repo has no file
    for: the failed collation read is about that one, and hides it."""
    exclude_dbo(repo)
    repo.rows = {
        **HEALTHY,
        catalog.OBJECTS_SQL: [*HEALTHY[catalog.OBJECTS_SQL], (3, "sales", "Order", "U")],
        catalog.COLUMNS_SQL: [
            *HEALTHY[catalog.COLUMNS_SQL],
            (3, 1, "Id", "int", "sys", False, 4, 10, 0, False, False, False, None),
        ],
    }
    code, _, status = strict_status(repo)
    assert code == 1 and [c["object"] for c in status["changes"]] == ["[sales].[Order]"]

    fail_catalog_reads(repo, monkeypatch, catalog.COLLATION_SQL)
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE and "incomplete" in text and MATCH not in text
    assert status["changes"] == [] and status["unread"] == []
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["type"], reason["paths"]) == ("catalog_facet_unread", "table", [])
    assert reason["facet"] == "collation"
    assert "collation" in reason["detail"]


def test_a_failed_facet_is_a_gap_for_a_held_file_in_scope(repo, monkeypatch):
    """dbo is left out and the database has no table in scope, but the repo has a table
    file in sales. It is held for the failed read as before (#50), so it was not compared."""
    exclude_dbo(repo)
    (repo / "database" / "Tables" / "sales.Order.sql").write_text(
        "CREATE TABLE [sales].[Order] (\n    [Id] INT NOT NULL\n);\nGO\n", encoding="utf-8"
    )
    code, _, status = strict_status(repo)
    assert code == 1 and [c["object"] for c in status["changes"]] == ["[sales].[Order]"]

    fail_catalog_reads(repo, monkeypatch, catalog.COLLATION_SQL)
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE and "incomplete" in text and MATCH not in text
    assert status["changes"] == [] and status["unread"] == ["Tables/sales.Order.sql"]
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["type"]) == ("catalog_facet_unread", "table")
    assert reason["facet"] == "collation"
    assert reason["paths"] == ["Tables/sales.Order.sql"]


def test_a_failed_schema_read_is_not_a_gap_when_the_filters_leave_no_schema_in_scope(repo, monkeypatch):
    """`schemas: [sales]` next to `exclude_schemas: [sales]`: the exclusion wins, so no
    schema and no file can be in scope, and the failed list of schemas held nothing back."""
    config = repo / "sqlsc.yml"
    config.write_text(config.read_text(encoding="utf-8") + "schemas: [sales]\n", encoding="utf-8")
    fail_catalog_reads(repo, monkeypatch, catalog.SCHEMAS_SQL)
    code, _, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE and status["unread"] == ["Security/Schemas/sales.sql"]  # in scope, it is a gap
    assert [(r["kind"], r["type"], r["facet"]) for r in status["completeness"]["reasons"]] == [
        ("catalog_facet_unread", "schema", "schemas")
    ]

    config.write_text(config.read_text(encoding="utf-8") + "exclude_schemas: [sales]\n", encoding="utf-8")
    code, text, status = strict_status(repo)
    assert code == 0 and MATCH in text and "incomplete" not in text
    assert status["changes"] == [] and status["unread"] == []
    assert status["completeness"] == COMPLETE
    assert not any("No schema was compared" in w for w in status["warnings"])
    assert any("Skipped schemas" in w for w in status["warnings"]), "the failed read itself is still reported"


def test_what_the_platform_cannot_hold_is_not_a_gap(repo, monkeypatch):
    """A Lakehouse endpoint scripts no tables and keeps no sqlsc.Migration: a failed
    table facet and migration scripts it skips are not unread results there."""
    config = repo / "sqlsc.yml"
    config.write_text(
        config.read_text(encoding="utf-8").replace("kind: sql_server", "kind: fabric_lakehouse"), encoding="utf-8"
    )
    add_migration_script(repo)
    monkeypatch.setattr(cli_mod.migrations_mod, "read_applied", unreadable_history)
    fail_catalog_reads(repo, monkeypatch, catalog.COLLATION_SQL)
    code, text, status = strict_status(repo)
    assert code == 0 and MATCH in text and "incomplete" not in text
    assert status["changes"] == [] and status["completeness"] == COMPLETE
    assert any("tables are not scripted" in w for w in status["warnings"])
    assert any("Migration scripts are skipped" in w for w in status["warnings"])
