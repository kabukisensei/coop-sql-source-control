"""#116: status, diff and script --dry-run on a checkout whose .sqlsc/ cannot be written.

The sync record is optional (its own note says "Safe to delete"), so a read-only
checkout must still answer: exit as usual, valid JSON, and one warning that says
the record was not saved. Commands that write the repo keep failing when there is a
record to save that cannot be.
"""

from __future__ import annotations

import json
import shutil

import pytest

from coop_sqlsc import catalog
from coop_sqlsc import sync as sync_mod
from coop_sqlsc.objects import ObjectKey
from coop_sqlsc.sync import SyncRecord

from .test_unread_objects import VIEW_ROW, repo, run, view_file  # noqa: F401  (repo: faked database and git repo)

WARNING = "Could not save .sqlsc/sync/dev.json"


def _sqlsc_is_a_file(repo) -> None:  # noqa: F811
    """`.sqlsc` exists as a file, so `.sqlsc/sync/` cannot be made (works as root too)."""
    shutil.rmtree(repo / ".sqlsc")
    (repo / ".sqlsc").write_text("not a folder\n", encoding="utf-8")


def _permission_denied(repo, monkeypatch) -> None:  # noqa: F811
    """Every write of the record is refused, as on a read-only mount."""

    def refuse(path, text):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(sync_mod, "atomic_write_text", refuse)
    # The record must be dirty for save to write: forget it, so status records it again.
    shutil.rmtree(repo / ".sqlsc")


def _one_warning(doc: dict) -> str:
    found = [w for w in doc["warnings"] if w.startswith(WARNING)]
    assert len(found) == 1, doc["warnings"]
    return found[0]


@pytest.mark.parametrize("how", ["file", "permission"])
@pytest.mark.parametrize("command", [("status", "--exit-code"), ("diff",), ("script", "--dry-run")])
def test_a_read_only_command_answers_with_a_warning(repo, monkeypatch, how, command):  # noqa: F811
    if how == "file":
        _sqlsc_is_a_file(repo)
    else:
        _permission_denied(repo, monkeypatch)
    result = run(repo, "--json", *command)
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["ok"] is True
    warning = _one_warning(doc)
    if how == "permission":
        assert "Permission denied" in warning
    text = run(repo, *command)
    assert text.exit_code == 0, text.output
    assert WARNING in text.output


def test_commit_still_stops_before_it_changes_anything(repo):  # noqa: F811
    _sqlsc_is_a_file(repo)
    head = repo.git("rev-parse", "HEAD")
    # Something to commit: without it HEAD stays where it is whether commit stops or not.
    before = view_file(repo).read_text(encoding="utf-8")
    changed = (2, "CREATE VIEW dbo.vT AS SELECT Id, 1 AS One FROM dbo.T", True, True)
    modules = [changed if row == VIEW_ROW else row for row in repo.rows[catalog.MODULES_SQL]]
    repo.rows = {**repo.rows, catalog.MODULES_SQL: modules}
    result = run(repo, "--json", "commit", "dbo.vT", "-m", "Read-only")
    assert result.exit_code != 0
    assert isinstance(result.exception, OSError)
    assert repo.git("rev-parse", "HEAD") == head
    assert view_file(repo).read_text(encoding="utf-8") == before
    # Restoring write access does not restore the baseline. Only the named commit goes through.
    (repo / ".sqlsc").unlink()
    retry = run(repo, "--json", "commit", "-m", "Writable")
    assert retry.exit_code == 0 and json.loads(retry.output)["held_back"][0]["origin"] == "unknown"
    assert repo.git("rev-parse", "HEAD") == head
    assert view_file(repo).read_text(encoding="utf-8") == before
    assert run(repo, "--json", "commit", "dbo.vT", "-m", "Writable").exit_code == 0
    assert repo.git("rev-parse", "HEAD") != head
    assert view_file(repo).read_text(encoding="utf-8") != before


def test_try_save_keeps_the_record_dirty_in_memory(tmp_path):
    (tmp_path / ".sqlsc").write_text("", encoding="utf-8")
    record = SyncRecord.load(tmp_path, "dev")
    key = ObjectKey("view", "dbo", "V")
    record.record(key, "select 1")
    assert record.try_save()
    assert record.dirty and key in record
    with pytest.raises(OSError):
        record.save()


@pytest.mark.parametrize("command", [("status",), ("diff",), ("script", "--dry-run"), ("get-latest", "--dry-run")])
def test_a_read_only_command_tries_to_save_the_record_once(repo, monkeypatch, command):  # noqa: F811
    _sqlsc_is_a_file(repo)
    tried = []
    save = SyncRecord.save
    monkeypatch.setattr(SyncRecord, "save", lambda self: (tried.append(self.dirty), save(self))[1])
    assert run(repo, "--json", *command).exit_code == 0
    assert tried == [True]
