"""Regression tests for the 2026-12-11 review.

`sqlsc script` wrote the database's version over every difference, whichever side
moved. A view edited by hand in the repo was overwritten, and a new file with no
object in the database (no sync record yet) was deleted, though `commit` holds both
back. Now script with no objects named leaves them and says why; naming the object,
or --force, writes the database's side.
"""

from __future__ import annotations

import json

from coop_sqlsc.compare import CHANGED, DELETED
from coop_sqlsc.sync import REPO

from .test_unread_objects import (
    VIEW,
    Repo,
    repo,  # noqa: F401  (the faked database and git repo fixture)
    run,
    view_file,
)

HAND_EDIT = "CREATE VIEW dbo.vT AS SELECT Id, 1 AS Flag FROM dbo.T\nGO\n"
NEW_VIEW = "CREATE VIEW dbo.vHand AS SELECT 1 AS One\nGO\n"


def _new_file(repo: Repo):
    return repo / "database" / "Views" / "dbo.vHand.sql"


def test_script_leaves_a_hand_edit_and_a_new_file_and_says_why(repo):  # noqa: F811
    view_file(repo).write_text(HAND_EDIT, encoding="utf-8")
    _new_file(repo).write_text(NEW_VIEW, encoding="utf-8")

    result = run(repo, "--json", "script")
    assert result.exit_code == 0, result.output
    out = json.loads(result.output)
    assert out["files"] == []
    held = {h["object"]: h for h in out["held_back"]}
    assert set(held) == {VIEW.display, "[dbo].[vHand]"}
    assert (held[VIEW.display]["action"], held[VIEW.display]["origin"]) == (CHANGED, REPO)
    assert "sqlsc script <object>" in held[VIEW.display]["reason"]
    assert held["[dbo].[vHand]"]["action"] == DELETED
    assert view_file(repo).read_text(encoding="utf-8") == HAND_EDIT, "the hand edit survives"
    assert _new_file(repo).read_text(encoding="utf-8") == NEW_VIEW, "the new file survives"

    text = run(repo, "script")
    assert text.exit_code == 0, text.output
    assert text.output.count("Left ") == 2 and "vT" in text.output and "vHand" in text.output


def test_naming_the_object_is_the_choice_that_the_database_wins(repo):  # noqa: F811
    # coop-agent scripts an object by name after the person says the database's side wins.
    view_file(repo).write_text(HAND_EDIT, encoding="utf-8")
    _new_file(repo).write_text(NEW_VIEW, encoding="utf-8")
    out = json.loads(run(repo, "--json", "script", "dbo.vT").output)
    assert [f["object"] for f in out["files"]] == [VIEW.display] and out["held_back"] == []
    assert "Flag" not in view_file(repo).read_text(encoding="utf-8")
    assert _new_file(repo).exists(), "an object not named is not touched"


def test_script_force_writes_the_database_side(repo):  # noqa: F811
    view_file(repo).write_text(HAND_EDIT, encoding="utf-8")
    _new_file(repo).write_text(NEW_VIEW, encoding="utf-8")
    dry = json.loads(run(repo, "--json", "script", "--force", "--dry-run").output)
    assert {f["object"] for f in dry["files"]} == {VIEW.display, "[dbo].[vHand]"} and dry["held_back"] == []
    assert view_file(repo).read_text(encoding="utf-8") == HAND_EDIT, "a dry run writes nothing"

    out = json.loads(run(repo, "--json", "script", "--force").output)
    assert out["held_back"] == []
    assert "Flag" not in view_file(repo).read_text(encoding="utf-8")
    assert not _new_file(repo).exists()


def test_script_still_writes_a_change_made_in_the_database(repo):  # noqa: F811
    from coop_sqlsc import catalog

    repo.rows = {
        **repo.rows,
        catalog.MODULES_SQL: [
            (oid, "CREATE VIEW dbo.vT AS SELECT Id, 2 AS Db FROM dbo.T", a, b) if oid == 2 else (oid, text, a, b)
            for oid, text, a, b in repo.rows[catalog.MODULES_SQL]
        ],
    }
    out = json.loads(run(repo, "--json", "script").output)
    assert [f["object"] for f in out["files"]] == [VIEW.display] and out["held_back"] == []
    assert "2 AS Db" in view_file(repo).read_text(encoding="utf-8")
