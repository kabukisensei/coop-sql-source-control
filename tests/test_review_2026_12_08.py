"""Regression tests for the 2026-12-08 review of v1.0.21..main.

1: a control character in a varchar/char static-data value is CHAR(n), not NCHAR(n).
   NCHAR(n) is nchar(1), which outranks varchar, so the `+` chain became non-max
   nvarchar and was cut at 4,000 characters before the CAST to varchar(8000).
2: a merge conflict in Migrations/ makes status incomplete. Only object files were
   checked for markers and against git's unmerged list, so a half-merged migration
   script read as a match (exit 0), or as complete drift (exit 1).
3: Migrations/ is read for .sql files only. A Thumbs.db or .DS_Store beside the
   scripts was decoded too and stopped status, diff and commit with an encoding error.
"""

from __future__ import annotations

import subprocess
from datetime import datetime

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import migrations as mig
from coop_sqlsc.data import DataColumn, render
from coop_sqlsc.objects import ObjectKey

from .test_unread_objects import (
    COMPLETE,
    EXIT_INCOMPLETE,
    MATCH,
    Repo,
    repo,  # noqa: F401  (the faked database and git repo fixture)
    strict_status,
)

NOTE = ObjectKey("data", "dbo", "Note")
MIGRATION = "001_backfill"
MIGRATION_PATH = f"Migrations/{MIGRATION}.sql"
CLEAN = "UPDATE dbo.T SET Id = Id;\nGO\n"
MARKED = "<<<<<<< HEAD\nUPDATE dbo.T SET Id = Id;\n=======\nUPDATE dbo.T SET Id = Id + 0;\n>>>>>>> theirs\nGO\n"


def _values_line(sql_type: str, base: str, kind: str, value: str) -> str:
    columns = [
        DataColumn("Id", "int", "int", False, "num"),
        DataColumn("Body", base, sql_type, False, kind),
    ]
    text = render(NOTE, columns, ["Id"], [(1, value)])
    return next(line for line in text.splitlines() if line.strip().startswith("(1,")).strip()


# --- 1: control characters in varchar/char values ------------------------------------------


def test_a_varchar_value_over_4000_characters_with_a_line_break_stays_varchar():
    # 6,001 characters: over the nvarchar limit, under the varchar one. NCHAR(10)
    # would make the chain nvarchar(4000) and cut it; CHAR(10) keeps it varchar(8000).
    body = "A" * 3000 + "\n" + "B" * 3000
    line = _values_line("varchar(8000)", "varchar", "str", body)
    assert line == "(1, '" + "A" * 3000 + "' + CHAR(10) + '" + "B" * 3000 + "')"
    assert "NCHAR" not in line


def test_a_varchar_value_over_8000_characters_with_a_line_break_starts_as_varchar_max():
    body = "A" * 4000 + "\r\n" + "B" * 4001
    line = _values_line("varchar(8000)", "varchar", "str", body)
    assert line == ("(1, CAST('' AS varchar(max)) + '" + "A" * 4000 + "' + CHAR(13) + CHAR(10) + '" + "B" * 4001 + "')")


def test_a_char_column_writes_its_control_characters_as_char():
    line = _values_line("char(5)", "char", "str", "a\tb")
    assert line == "(1, 'a' + CHAR(9) + 'b')"


def test_an_nvarchar_column_still_writes_nchar():
    line = _values_line("nvarchar(50)", "nvarchar", "nstr", "a\nb")
    assert line == "(1, N'a' + NCHAR(10) + N'b')"
    long = _values_line("nvarchar(max)", "nvarchar", "nstr", "A" * 3000 + "\n" + "B" * 3000)
    assert long == "(1, CAST(N'' AS nvarchar(max)) + N'" + "A" * 3000 + "' + NCHAR(10) + N'" + "B" * 3000 + "')"


# --- 2: merge conflicts in Migrations/ -----------------------------------------------------


def write_migration(where: Repo, text: str) -> None:
    folder = where / "database" / "Migrations"
    folder.mkdir(exist_ok=True)
    (folder / f"{MIGRATION}.sql").write_text(text, encoding="utf-8")


def record_migration(monkeypatch, text: str = CLEAN) -> None:
    """sqlsc.Migration says the script has run, with the checksum `text` gives."""
    applied = mig.Applied(MIGRATION, datetime(2026, 12, 1), "dev@example.com", mig.parse(MIGRATION, text).checksum)
    monkeypatch.setattr(cli_mod.migrations_mod, "read_applied", lambda conn: {MIGRATION: applied})


def assert_migration_conflict(status: dict, detail: str) -> None:
    assert status["completeness"]["complete"] is False
    (reason,) = status["completeness"]["reasons"]
    assert (reason["kind"], reason["type"], reason["path"]) == ("merge_conflict", "migration", MIGRATION_PATH)
    assert detail in reason["detail"]
    assert any(w.startswith(MIGRATION_PATH) for w in status["warnings"])


def test_a_recorded_migration_with_conflict_markers_is_incomplete_not_a_match(repo, monkeypatch):  # noqa: F811
    record_migration(monkeypatch)
    write_migration(repo, MARKED)
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and MATCH not in text
    assert status["changes"] == [] and status["migrations"]["pending"] == []
    assert_migration_conflict(status, "markers")


def test_a_pending_migration_with_conflict_markers_is_incomplete_not_drift(repo):  # noqa: F811
    write_migration(repo, MARKED)
    code, text, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and MATCH not in text
    assert len(status["migrations"]["pending"]) == 1
    assert_migration_conflict(status, "markers")


def test_an_unmerged_migration_without_markers_is_incomplete(repo, monkeypatch):  # noqa: F811
    """A modify/delete conflict on a migration script: this branch changed it, the
    merged branch deleted it. Git leaves this branch's file whole and lists it unmerged."""
    path = f"database/{MIGRATION_PATH}"
    write_migration(repo, CLEAN)
    repo.git("add", path)
    repo.git("commit", "-q", "-m", "Add migration")
    repo.git("checkout", "-q", "-b", "theirs")
    repo.git("rm", "-q", path)
    repo.git("commit", "-q", "-m", "Drop migration")
    repo.git("checkout", "-q", "-")
    changed = "UPDATE dbo.T SET Id = Id + 0;\nGO\n"
    write_migration(repo, changed)
    repo.git("commit", "-q", "-am", "Change migration")
    record_migration(monkeypatch, changed)
    assert strict_status(repo)[0] == 0  # the script has run as it stands

    merge = subprocess.run(["git", "merge", "theirs"], cwd=repo.path, capture_output=True, text=True)
    assert merge.returncode != 0 and "CONFLICT (modify/delete)" in merge.stdout
    assert "<<<<<<<" not in (repo / "database" / MIGRATION_PATH).read_text(encoding="utf-8")

    code, text, status = strict_status(repo)
    assert status["git"]["unmerged"] == [path]
    assert code == EXIT_INCOMPLETE
    assert "incomplete" in text and MATCH not in text
    assert status["changes"] == [] and status["migrations"]["pending"] == []
    assert_migration_conflict(status, "unmerged")

    # Markers in the unmerged file as well: one reason for the path, not two.
    write_migration(repo, MARKED)
    code, _, status = strict_status(repo)
    assert code == EXIT_INCOMPLETE and status["git"]["unmerged"] == [path]
    assert_migration_conflict(status, "markers")


def test_a_clean_migration_folder_is_unchanged(repo, monkeypatch):  # noqa: F811
    write_migration(repo, CLEAN)
    code, _, status = strict_status(repo)  # pending: a difference from a complete comparison
    assert code == 1 and status["completeness"] == COMPLETE
    record_migration(monkeypatch)
    code, text, status = strict_status(repo)
    assert code == 0 and MATCH in text and status["completeness"] == COMPLETE


# --- 3: files in Migrations/ that are not .sql ---------------------------------------------

# Bytes that are neither UTF-8 nor marked UTF-16, as a thumbnail cache or Finder file has.
BINARY = b"\x00\x00\x00\x01Bud1\x00\x00\x10\x00\x81\xc3\x28\xfe\xff\x00"


def test_read_folder_skips_files_in_migrations_that_are_not_sql(tmp_path):
    folder = tmp_path / "Migrations"
    folder.mkdir()
    (folder / f"{MIGRATION}.sql").write_text(CLEAN, encoding="utf-8")
    (folder / "002_upper.SQL").write_text("SELECT 2;\nGO\n", encoding="utf-8")
    (folder / "Thumbs.db").write_bytes(BINARY)
    (folder / ".DS_Store").write_bytes(BINARY)
    (folder / "notes.txt").write_bytes(BINARY)
    found = mig.read_folder(tmp_path)
    assert [(m.id, m.text) for m in found] == [(MIGRATION, CLEAN), ("002_upper", "SELECT 2;\nGO\n")]


def test_status_reads_past_a_binary_file_in_migrations(repo, monkeypatch):  # noqa: F811
    write_migration(repo, CLEAN)
    (repo / "database" / "Migrations" / "Thumbs.db").write_bytes(BINARY)
    record_migration(monkeypatch)
    code, text, status = strict_status(repo)
    assert code == 0 and MATCH in text and status["completeness"] == COMPLETE
