"""Regression tests for the 2026-12-08 review of v1.0.21..main.

1: a control character in a varchar/char static-data value is CHAR(n), not NCHAR(n).
   NCHAR(n) is nchar(1), which outranks varchar, so the `+` chain became non-max
   nvarchar and was cut at 4,000 characters before the CAST to varchar(8000).
1b: a file written with NCHAR(n) in a varchar column (v1.0.21 and earlier) compares
   as unchanged against the database scripting CHAR(n), so status does not show the
   same rows as changed forever, and its sync record still names the side that moved.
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
from coop_sqlsc.compare import comparable, compare
from coop_sqlsc.data import DataColumn, render
from coop_sqlsc.objects import ObjectKey
from coop_sqlsc.sync import DATABASE, REPO, SyncRecord, digest

from .test_unread_objects import (
    COMPLETE,
    DATA,
    EXIT_INCOMPLETE,
    MATCH,
    Repo,
    data_file,
    repo,  # noqa: F401  (the faked database and git repo fixture)
    run,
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


# --- 1b: a file written with NCHAR(n) before CHAR(n) still compares as unchanged ----------
#
# v1.0.21 and earlier wrote NCHAR(n) in a varchar column too. The database now scripts
# CHAR(n) for the same rows, so the comparison treats the two as one token (CHAR(n) is
# read as NCHAR(n), which keeps every sync record hashed from an NCHAR file valid).

VARCHAR_COLUMNS = [
    DataColumn("Id", "int", "int", False, "num"),
    DataColumn("Body", "varchar", "varchar(8000)", False, "str"),
]
ROWS = [(1, "a\nb"), (2, "c\r\nd")]


def _data(rows=ROWS) -> str:
    """The script sqlsc writes now: CHAR(n) in the varchar column."""
    return render(NOTE, VARCHAR_COLUMNS, ["Id"], rows)


def _as_v1021(text: str) -> str:
    """The same script as v1.0.21 wrote it: NCHAR(n) in the varchar column."""
    old = text.replace("+ CHAR(", "+ NCHAR(")
    assert old != text and "+ CHAR(" not in old
    return old


def _same(a: str, b: str) -> bool:
    return comparable(NOTE, a) == comparable(NOTE, b)


def test_a_v1021_varchar_file_with_nchar_matches_the_database_scripting_char():
    db = _data()
    assert "CHAR(10)" in db and "NCHAR" not in db
    file = _as_v1021(db)
    assert _same(db, file)
    assert compare({NOTE: db}, {NOTE: file}) == []


def test_the_sync_hash_of_a_v1021_file_still_matches():
    file = _as_v1021(_data())
    recorded = digest(comparable(NOTE, file))
    # CHAR(n) is read as NCHAR(n), not the other way round: the NCHAR file's
    # comparable text keeps its rows as written, so a hash recorded before still holds.
    assert "NCHAR(10)" in comparable(NOTE, file)
    assert digest(comparable(NOTE, _data())) == recorded
    sync = SyncRecord(None)
    sync.hashes[NOTE] = recorded
    edited = _data([(1, "a\nb"), (2, "c\r\nX")])
    assert sync.origin(NOTE, comparable(NOTE, _data()), comparable(NOTE, _as_v1021(edited))) == REPO
    assert sync.origin(NOTE, comparable(NOTE, edited), comparable(NOTE, file)) == DATABASE


def test_a_real_difference_beside_char_n_is_still_a_change():
    assert not _same(_data([(1, "a\nb")]), _as_v1021(_data([(1, "a\nc")])))
    assert not _same(_data([(1, "a\nb")]), _data([(1, "b\nb")]))
    # A value v1.0.21 cut at 4,000 characters in the database, against the full file.
    full = "A" * 3000 + "\n" + "B" * 3000
    cut = full[:4000]
    assert not _same(_data([(1, cut)]), _as_v1021(_data([(1, full)])))


def test_char_n_inside_a_string_literal_counts_as_written():
    quoted = _data([(1, "CHAR(10)")])
    assert "'CHAR(10)'" in quoted
    assert not _same(quoted, _data([(1, "NCHAR(10)")]))
    assert not _same(_data([(1, "x CHAR(9) y")]), _data([(1, "x NCHAR(9) y")]))


def test_char_n_from_32_up_and_inside_a_longer_name_is_not_normalized():
    header, row = _data([(1, "a\nb")]), "(1, 'a' + CHAR(10) + 'b')"
    assert row in header

    def with_row(new: str) -> str:
        return header.replace(row, new)

    assert _same(with_row("(1, 'a' + CHAR(31) + 'b')"), with_row("(1, 'a' + NCHAR(31) + 'b')"))
    assert _same(with_row("(1, 'a' + CHAR(0) + 'b')"), with_row("(1, 'a' + NCHAR(0) + 'b')"))
    assert not _same(with_row("(1, 'a' + CHAR(40) + 'b')"), with_row("(1, 'a' + NCHAR(40) + 'b')"))
    assert not _same(with_row("(1, 'a' + CHAR(32) + 'b')"), with_row("(1, 'a' + NCHAR(32) + 'b')"))
    assert not _same(with_row("(1, 'a' + MYCHAR(9) + 'b')"), with_row("(1, 'a' + MYNCHAR(9) + 'b')"))
    assert "MYCHAR(9)" in comparable(NOTE, with_row("(1, 'a' + MYCHAR(9) + 'b')"))


def _script_rows(monkeypatch, text: str) -> None:
    """The database scripts dbo.T's static data as `text`."""
    monkeypatch.setattr(cli_mod.data_mod, "script_data", lambda conn, key, target: (text, 2))


def _tracked_data(rows=ROWS) -> str:
    return render(DATA, VARCHAR_COLUMNS, ["Id"], rows)


def _upgraded_from_v1021(repo: Repo, monkeypatch) -> None:  # noqa: F811
    """v1.0.21 scripted and committed the varchar rows with NCHAR(n), recording the
    sync hash from that text; the database now scripts the same rows with CHAR(n)."""
    _script_rows(monkeypatch, _as_v1021(_tracked_data()))
    result = run(repo, "--json", "commit", "-m", "Rows with line breaks")
    assert result.exit_code == 0, result.output
    assert "NCHAR(10)" in data_file(repo).read_text(encoding="utf-8")
    _script_rows(monkeypatch, _tracked_data())


def test_status_after_the_upgrade_is_a_match(repo, monkeypatch):  # noqa: F811
    _upgraded_from_v1021(repo, monkeypatch)
    code, text, status = strict_status(repo)
    assert status["changes"] == []
    assert code == 0 and MATCH in text and status["completeness"] == COMPLETE


def test_after_the_upgrade_a_real_change_names_the_side_that_moved(repo, monkeypatch):  # noqa: F811
    _upgraded_from_v1021(repo, monkeypatch)
    path = data_file(repo)
    path.write_text(_as_v1021(_tracked_data([(1, "a\nb"), (2, "c\r\nX")])), encoding="utf-8")
    code, _, status = strict_status(repo)
    assert code == 1
    assert [(c["object"], c["origin"]) for c in status["changes"]] == [("[dbo].[T]", REPO)]

    path.write_text(_as_v1021(_tracked_data()), encoding="utf-8")
    _script_rows(monkeypatch, _tracked_data([(1, "a\nb"), (2, "c\r\nX")]))
    code, _, status = strict_status(repo)
    assert code == 1
    assert [(c["object"], c["origin"]) for c in status["changes"]] == [("[dbo].[T]", DATABASE)]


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
    # Bytes, not write_text: on Windows write_text turns \n into \r\n and the exact text below would differ.
    (folder / f"{MIGRATION}.sql").write_bytes(CLEAN.encode("utf-8"))
    (folder / "002_upper.SQL").write_bytes(b"SELECT 2;\nGO\n")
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


# --- #111: diff shows no NCHAR(n) to CHAR(n) hunks on unchanged rows ------------------------


def test_the_diff_of_a_v1021_file_shows_only_the_row_that_changed():
    rows = [(1, "a\nb"), (2, "c\r\nd"), (3, "e\nf")]
    db = _data([(1, "a\nb"), (2, "c\r\nX"), (3, "e\nf")])
    file = _as_v1021(_data(rows))
    (change,) = compare({NOTE: db}, {NOTE: file})
    hunks = [line for line in change.unified_diff().splitlines() if line[:1] in "+-" and line[:3] not in ("---", "+++")]
    assert hunks == [
        "-             ,(2, 'c' + NCHAR(13) + NCHAR(10) + 'd')",
        "+             ,(2, 'c' + CHAR(13) + CHAR(10) + 'X')",
    ]
    # Display only: the change still carries the file's own text.
    assert change.file_text == file


def test_the_diff_keeps_rows_the_comparison_does_count_as_different():
    db = _data([(1, "a\nb"), (2, "x CHAR(9) y")])
    file = _data([(1, "a\nb"), (2, "x NCHAR(9) y")])
    (change,) = compare({NOTE: db}, {NOTE: file})
    diff = change.unified_diff()
    assert "-             ,(2, 'x NCHAR(9) y')" in diff and "+             ,(2, 'x CHAR(9) y')" in diff
