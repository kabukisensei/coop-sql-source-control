"""#116: the read-only commands on a checkout this user really cannot write or read.

test_read_only_sync.py fakes the refusal; here the permissions are changed on disk, so
every write and every read on the way is the real one: .gitignore, the sync record, the
folder it lives in. root passes every permission check and Windows has no such mode
bits, so these are skipped there (CI's Linux runner is an ordinary user).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from coop_sqlsc import catalog
from coop_sqlsc.sync import SyncRecord

from .test_unread_objects import VIEW, VIEW_ROW, Repo, repo, run, view_file  # noqa: F401  (repo is a fixture)

pytestmark = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions and a user they apply to"
)

READ_ONLY = [
    ("status", "--exit-code"),
    ("diff",),
    ("script", "--dry-run"),
    ("migrations",),
    ("get-latest", "--dry-run"),
]
COMPARES = [c for c in READ_ONLY if c != ("migrations",)]
NOT_IGNORED = "Could not add .sqlsc/ to .gitignore (Permission denied)"
NOT_SAVED = "Could not save .sqlsc/sync/dev.json (Permission denied)"
NOT_READ = "Could not read .sqlsc/sync/dev.json (Permission denied)"


@pytest.fixture
def modes():
    """chmod that is undone afterwards, so pytest can remove the folder."""
    before: list[tuple[Path, int]] = []

    def change(path: Path, mode: int) -> None:
        before.append((path, path.stat().st_mode & 0o777))
        path.chmod(mode)

    yield change
    for path, mode in reversed(before):
        path.chmod(mode)


def make_read_only(root: Path, modes) -> None:
    """Every file and folder of the checkout, .git included, as on a `:ro` mount."""
    for path in sorted(root.rglob("*"), reverse=True):
        if not path.is_symlink():
            modes(path, 0o555 if path.is_dir() else 0o444)
    modes(root, 0o555)


def forget_record(repo: Repo) -> None:  # noqa: F811
    """No record yet, as in a fresh clone: the comparison has something to save."""
    (repo / ".sqlsc" / "sync" / "dev.json").unlink()
    (repo / ".sqlsc" / "sync").rmdir()
    (repo / ".sqlsc").rmdir()


def unlink_ignore_line(repo: Repo) -> None:  # noqa: F811
    """A repo linked before the sync record existed: .gitignore has no `.sqlsc/` line."""
    (repo / ".gitignore").write_text("bin/\n", encoding="utf-8")
    repo.git("commit", "-qam", "No .sqlsc line")


def snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        str(p.relative_to(root)): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
        if ".git" not in p.relative_to(root).parts
    }


def change_the_view(repo: Repo) -> None:  # noqa: F811
    changed = (2, "CREATE VIEW dbo.vT AS SELECT Id, 1 AS One FROM dbo.T", True, True)
    modules = [changed if r == VIEW_ROW else r for r in repo.rows[catalog.MODULES_SQL]]
    assert changed in modules
    repo.rows = {**repo.rows, catalog.MODULES_SQL: modules}


def answer(repo: Repo, *command: str) -> dict:  # noqa: F811
    result = run(repo, "--json", *command)
    assert result.exit_code == 0, (result.output, result.exception)
    doc = json.loads(result.output)
    assert doc["ok"] is True
    return doc


def starting(doc: dict, prefix: str) -> list[str]:
    return [w for w in doc["warnings"] if w.startswith(prefix)]


# --- a checkout that cannot be written ------------------------------------------------------


@pytest.mark.parametrize("command", READ_ONLY)
@pytest.mark.parametrize("ignore", ["without the line", "absent"])
def test_a_read_only_checkout_whose_gitignore_lacks_the_line(repo, modes, command, ignore):  # noqa: F811
    unlink_ignore_line(repo)
    if ignore == "absent":
        repo.git("rm", "-q", ".gitignore")
        repo.git("commit", "-qm", "No .gitignore")
    forget_record(repo)
    before = snapshot(repo.path)
    make_read_only(repo.path, modes)

    doc = answer(repo, *command)
    assert len(starting(doc, NOT_IGNORED)) == 1, doc["warnings"]
    assert len(starting(doc, NOT_SAVED)) == (command in COMPARES), doc["warnings"]
    text = run(repo, *command)
    assert text.exit_code == 0, (text.output, text.exception)
    assert "Could not add .sqlsc/" in text.output
    assert snapshot(repo.path) == before


@pytest.mark.parametrize("command", COMPARES)
def test_a_read_only_checkout_gets_one_warning(repo, modes, command):  # noqa: F811
    forget_record(repo)
    make_read_only(repo.path, modes)
    doc = answer(repo, *command)
    assert len(starting(doc, NOT_SAVED)) == 1, doc["warnings"]
    assert [w for w in doc["warnings"] if w.startswith("Could not")] == starting(doc, NOT_SAVED)


def test_exit_1_still_means_drift_on_a_read_only_checkout(repo, modes):  # noqa: F811
    unlink_ignore_line(repo)
    make_read_only(repo.path, modes)
    change_the_view(repo)
    result = run(repo, "--json", "status", "--exit-code")
    doc = json.loads(result.output)
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit)
    assert [(c["name"], c["origin"]) for c in doc["changes"]] == [("vT", "database")]


# --- a record that cannot be read -----------------------------------------------------------


@pytest.mark.parametrize("command", READ_ONLY)
@pytest.mark.parametrize("what", [".sqlsc", ".sqlsc/sync", ".sqlsc/sync/dev.json"])
def test_an_unreadable_record_is_no_record_and_says_why(repo, modes, command, what):  # noqa: F811
    record = repo / ".sqlsc" / "sync" / "dev.json"
    before = record.read_bytes()
    # What another user's 0o700 folder (or 0o600 file) gives everyone else.
    modes(repo / what, 0o000)

    doc = answer(repo, *command)
    assert len(starting(doc, NOT_READ)) == 1, doc["warnings"]
    assert starting(doc, "Could not save") == []
    text = run(repo, *command)
    assert text.exit_code == 0, (text.output, text.exception)
    assert "Could not read .sqlsc/" in text.output

    (repo / what).chmod(0o700)
    assert record.read_bytes() == before, "a record that could not be read must not be replaced"


def test_a_difference_reads_unknown_while_the_record_is_unreadable(repo, modes):  # noqa: F811
    change_the_view(repo)
    assert [c["origin"] for c in answer(repo, "status")["changes"]] == ["database"]
    modes(repo / ".sqlsc", 0o000)
    assert [c["origin"] for c in answer(repo, "status")["changes"]] == ["unknown"]


# --- commands that write keep the hard failure ----------------------------------------------


@pytest.mark.parametrize("command", [("commit", "-m", "Read-only"), ("script", "--force")])
@pytest.mark.parametrize("mode", [0o555, 0o000])
def test_a_writing_command_stops_before_it_changes_anything(repo, modes, command, mode):  # noqa: F811
    path = view_file(repo)
    before, head = path.read_text(encoding="utf-8"), repo.git("rev-parse", "HEAD")
    if mode == 0o555:  # readable: the record must have something to save
        forget_record(repo)
        (repo / ".sqlsc").mkdir()
    change_the_view(repo)
    modes(repo / ".sqlsc", mode)
    result = run(repo, "--json", *command)
    assert result.exit_code != 0
    assert isinstance(result.exception, PermissionError)
    assert path.read_text(encoding="utf-8") == before
    assert repo.git("rev-parse", "HEAD") == head
    assert repo.git("status", "--porcelain") == ""


def test_an_unreadable_record_cannot_be_saved_over_even_with_nothing_recorded(repo, modes):  # noqa: F811
    """commit relies on it: with no object matching there is nothing new to record, and it
    would otherwise go on without knowing which side changed."""
    modes(repo / ".sqlsc", 0o000)
    record = SyncRecord.load(repo.path, "dev")
    assert VIEW not in record and record.unreadable == "Permission denied"
    assert record.try_save() is None
    with pytest.raises(PermissionError):
        record.save()


def test_get_latest_output_writes_only_the_script_it_was_asked_for(repo, modes, tmp_path_factory):  # noqa: F811
    unlink_ignore_line(repo)
    forget_record(repo)
    make_read_only(repo.path, modes)
    script = tmp_path_factory.mktemp("review") / "update.sql"
    doc = answer(repo, "get-latest", "--output", str(script))
    assert script.is_file()
    assert starting(doc, NOT_IGNORED) and starting(doc, NOT_SAVED)
