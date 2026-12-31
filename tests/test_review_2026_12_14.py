"""Regression tests for the 2026-12-14 review.

`.sqlsc/` is not in git, so a fresh clone (or a working copy before its first sync with
a target) has no sync record: an object that differs on the two sides then has no known
side (UNKNOWN). `sqlsc script` with no objects named wrote the database's version over
it, hand edit or not. Now it holds every difference the database is not known to have
made; naming the object, or --force, still writes the database's side.

The reason script gave for a conflict (BOTH) said naming the object "writes the
database's version" even when the database's side is a drop (the file is deleted) or
the repo's side is a deleted file (the file is written back).

And with nothing to write, script said "the repo already matches the database" even
when part of the database could not be read, which that run cannot know.
"""

from __future__ import annotations

import json
import shutil

import pytest

from coop_sqlsc import catalog
from coop_sqlsc.compare import CHANGED, DELETED, NEW
from coop_sqlsc.sync import BOTH, UNKNOWN

from .test_review_2026_12_11 import HAND_EDIT
from .test_unread_catalog import HEALTHY
from .test_unread_objects import (
    VIEW,
    Repo,
    repo,  # noqa: F401  (the faked database and git repo fixture)
    run,
    view_file,
    with_view,
    without_view_definition,
)

MATCH = "the repo already matches the database"


def _fresh_clone(r: Repo) -> None:
    """What a fresh clone has: the files, and no sync record (`.sqlsc/` is gitignored)."""
    shutil.rmtree(r / ".sqlsc")


def test_script_without_a_sync_record_leaves_a_hand_edit_and_says_why(repo):  # noqa: F811
    view_file(repo).write_text(HAND_EDIT, encoding="utf-8")
    _fresh_clone(repo)

    result = run(repo, "--json", "script")
    assert result.exit_code == 0, result.output
    out = json.loads(result.output)
    assert out["files"] == []
    (held,) = out["held_back"]
    assert (held["object"], held["action"], held["origin"]) == (VIEW.display, CHANGED, UNKNOWN)
    assert "no sync record" in held["reason"] and "cannot tell which side changed" in held["reason"]
    assert "sqlsc script <object>" in held["reason"] and "--force" in held["reason"]
    assert view_file(repo).read_text(encoding="utf-8") == HAND_EDIT, "the hand edit survives"

    # The run above wrote a record for the objects that match; the view still has none.
    text = run(repo, "script")
    assert text.exit_code == 0, text.output
    said = " ".join(text.output.split())
    assert said.count("Left ") == 1 and "vT" in said and "no sync record" in said
    assert MATCH not in said and "is a change on the repo's side" not in said, "neither is known"
    assert view_file(repo).read_text(encoding="utf-8") == HAND_EDIT


def test_script_without_a_sync_record_writes_the_object_named(repo):  # noqa: F811
    view_file(repo).write_text(HAND_EDIT, encoding="utf-8")
    _fresh_clone(repo)
    out = json.loads(run(repo, "--json", "script", "dbo.vT").output)
    assert [f["object"] for f in out["files"]] == [VIEW.display] and out["held_back"] == []
    assert "Flag" not in view_file(repo).read_text(encoding="utf-8")
    assert repo.sync_has(VIEW), "written from the database, so the two sides are in sync"


def test_script_force_without_a_sync_record_writes_the_database_side(repo):  # noqa: F811
    view_file(repo).write_text(HAND_EDIT, encoding="utf-8")
    _fresh_clone(repo)
    out = json.loads(run(repo, "--json", "script", "--force").output)
    assert [f["object"] for f in out["files"]] == [VIEW.display] and out["held_back"] == []
    assert "Flag" not in view_file(repo).read_text(encoding="utf-8")


def test_script_without_a_sync_record_and_matching_files_holds_nothing(repo):  # noqa: F811
    before = view_file(repo).read_text(encoding="utf-8")
    _fresh_clone(repo)
    out = json.loads(run(repo, "--json", "script").output)
    assert out["files"] == [] and out["held_back"] == []
    assert view_file(repo).read_text(encoding="utf-8") == before
    assert repo.sync_has(VIEW), "seen matching, so recorded"

    _fresh_clone(repo)
    text = run(repo, "script")
    assert text.exit_code == 0 and MATCH in text.output and "Left " not in text.output


def test_script_without_a_sync_record_still_writes_an_object_the_repo_lacks(repo):  # noqa: F811
    # The first `script` into an empty folder: every object is new, and new in the database.
    before = view_file(repo).read_text(encoding="utf-8")
    view_file(repo).unlink()
    _fresh_clone(repo)
    out = json.loads(run(repo, "--json", "script").output)
    assert [f["object"] for f in out["files"]] == [VIEW.display] and out["held_back"] == []
    assert view_file(repo).read_text(encoding="utf-8") == before


# --- a conflict that is a drop on one side is said the way it happened ----------------------


def test_script_says_it_deletes_the_file_of_an_object_dropped_and_edited(repo):  # noqa: F811
    view_file(repo).write_text(HAND_EDIT, encoding="utf-8")
    repo.rows = {
        **repo.rows,
        catalog.OBJECTS_SQL: [r for r in repo.rows[catalog.OBJECTS_SQL] if r[0] != 2],
        catalog.MODULES_SQL: [],
    }
    out = json.loads(run(repo, "--json", "script").output)
    (held,) = out["held_back"]
    assert (held["object"], held["action"], held["origin"]) == (VIEW.display, DELETED, BOTH)
    assert "dropped from the database and changed in the repo since your last sync" in held["reason"]
    assert "`sqlsc script <object>` deletes the file" in held["reason"]
    assert "writes the database's version" not in held["reason"]
    assert view_file(repo).read_text(encoding="utf-8") == HAND_EDIT

    assert json.loads(run(repo, "--json", "script", "dbo.vT").output)["held_back"] == []
    assert not view_file(repo).exists(), "naming it does what the reason said"


def test_script_says_it_writes_back_the_file_of_an_object_changed_and_deleted(repo):  # noqa: F811
    view_file(repo).unlink()
    repo.rows = {
        **repo.rows,
        catalog.MODULES_SQL: [(2, "CREATE VIEW dbo.vT AS SELECT Id, 2 AS Db FROM dbo.T", True, True)],
    }
    out = json.loads(run(repo, "--json", "script").output)
    (held,) = out["held_back"]
    assert (held["object"], held["action"], held["origin"]) == (VIEW.display, NEW, BOTH)
    assert "changed in the database and deleted from the repo since your last sync" in held["reason"]
    assert "`sqlsc script <object>` writes the file back" in held["reason"]
    assert "writes the database's version" not in held["reason"]
    assert not view_file(repo).exists()

    assert json.loads(run(repo, "--json", "script", "dbo.vT").output)["held_back"] == []
    assert "2 AS Db" in view_file(repo).read_text(encoding="utf-8"), "naming it does what the reason said"


def test_script_still_says_it_writes_the_database_version_of_a_two_sided_edit(repo):  # noqa: F811
    view_file(repo).write_text(HAND_EDIT, encoding="utf-8")
    repo.rows = {
        **repo.rows,
        catalog.MODULES_SQL: [(2, "CREATE VIEW dbo.vT AS SELECT Id, 2 AS Db FROM dbo.T", True, True)],
    }
    (held,) = json.loads(run(repo, "--json", "script").output)["held_back"]
    assert (held["action"], held["origin"]) == (CHANGED, BOTH)
    assert "`sqlsc script <object>` writes the database's version" in held["reason"]


# --- nothing to write is not "the repo matches" when the read was incomplete ----------------


@pytest.mark.parametrize(
    "rows, reason",
    [
        (without_view_definition(HEALTHY, "null"), "1 object(s) not read"),  # a tracked view, held
        (with_view(HEALTHY, "vHidden", None), "1 object(s) not read"),  # one the repo does not have
    ],
)
def test_script_with_an_incomplete_read_does_not_say_the_repo_matches(repo, rows, reason):  # noqa: F811
    complete = json.loads(run(repo, "--json", "script").output)
    before = view_file(repo).read_text(encoding="utf-8")
    repo.rows = rows

    text = run(repo, "script")
    assert text.exit_code == 0, text.output
    said = " ".join(text.output.split())
    assert "matches" not in said
    assert "Nothing was written" in said and f"The comparison is incomplete ({reason})" in said
    assert "does not show that the repo and the database are the same" in said

    result = run(repo, "--json", "script")
    assert result.exit_code == 0, result.output
    out = json.loads(result.output)
    assert set(out) == set(complete), "the JSON keeps its shape"
    assert out["files"] == [] and out["held_back"] == []
    assert any("SQL Server returned no definition" in w for w in out["warnings"]), "the warnings carry the reason"
    assert view_file(repo).read_text(encoding="utf-8") == before


def test_commit_without_sync_record_keeps_hand_edit_across_retries(repo):  # noqa: F811
    view_file(repo).write_text(HAND_EDIT, encoding="utf-8")
    _fresh_clone(repo)
    result = run(repo, "--json", "commit", "--no-pull", "-m", "first")
    assert result.exit_code == 0, result.output
    out = json.loads(result.output)
    assert view_file(repo).read_text(encoding="utf-8") == HAND_EDIT
    assert out["commit"] is None and not out["files"]
    (held,) = out["held_back"]
    assert (held["object"], held["origin"]) == (VIEW.display, UNKNOWN)
    assert "no sync record" in held["reason"] and "sqlsc commit <object>" in held["reason"]
    assert "--force" in held["reason"]
    retry = run(repo, "commit", "--no-pull")
    assert retry.exit_code == 0 and MATCH not in retry.output and "Left " in retry.output
    assert view_file(repo).read_text(encoding="utf-8") == HAND_EDIT


@pytest.mark.parametrize("choice", ["dbo.vT", "--force"])
def test_commit_without_sync_record_allows_explicit_overwrite(repo, choice):  # noqa: F811
    original = view_file(repo).read_text(encoding="utf-8")
    view_file(repo).write_text(HAND_EDIT, encoding="utf-8")
    _fresh_clone(repo)
    result = run(repo, "--json", "commit", "--no-pull", choice)
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["held_back"] == []
    assert view_file(repo).read_text(encoding="utf-8") == original
