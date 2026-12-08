"""Regression tests for the 2026-12-01 review: SQ-1, SQ-2 and SQ-4.

SQ-1: a static-data value split on a control character is one T-SQL expression.
     Pieces are non-max strings, and `+` truncates those at 4,000 / 8,000
     characters before the CAST in the SELECT.
SQ-2: a .sql file is UTF-16 when it has a byte order mark, otherwise strict
     UTF-8. Anything else is a per-file "not UTF-8/UTF-16" error, from the
     working tree and from git. A replacement character must not be deployed.
SQ-4: the sync record is replaced whole. A failed save leaves the previous file.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import git_ops
from coop_sqlsc import migrations as mig
from coop_sqlsc.data import DataColumn, render
from coop_sqlsc.layout import delete_object, read_folder, use_layout, write_object
from coop_sqlsc.objects import ObjectKey, normalize
from coop_sqlsc.sync import SyncRecord, digest

from .test_units import fake_db  # noqa: F401  (the faked database fixture)

NOTE = ObjectKey("data", "dbo", "Note")
VIEW = ObjectKey("view", "dbo", "v")
TABLE = ObjectKey("table", "dbo", "Customer")
TRIGGER = ObjectKey("trigger", "dbo", "trCustomer")
TABLE_TEXT = "CREATE TABLE [dbo].[Customer]\n(\n      [Id] int NOT NULL\n);\nGO\n"
TRIGGER_TEXT = "CREATE TRIGGER [dbo].[trCustomer] ON [dbo].[Customer] AFTER INSERT AS\nSELECT 1;\nGO\n"
VIEW_TEXT = "CREATE VIEW dbo.v AS SELECT 'café';\nGO\n"


def _data(sql_type: str, base: str, kind: str, value: str) -> str:
    columns = [
        DataColumn("Id", "int", "int", False, "num"),
        DataColumn("Body", base, sql_type, False, kind),
    ]
    return render(NOTE, columns, ["Id"], [(1, value)])


def _values_line(text: str) -> str:
    return next(line for line in text.splitlines() if line.strip().startswith("(1,"))


# --- SQ-1 static data literals --------------------------------------------------------------


def test_a_long_max_value_with_a_line_break_is_one_nvarchar_max_expression():
    body = "A" * 3000 + "\r\n" + "B" * 3000
    line = _values_line(_data("nvarchar(max)", "nvarchar", "nstr", body))
    assert line.strip() == (
        "(1, CAST(N'' AS nvarchar(max)) + N'" + "A" * 3000 + "' + NCHAR(13) + NCHAR(10) + N'" + "B" * 3000 + "')"
    )


def test_a_long_varchar_value_with_a_control_character_is_one_varchar_max_expression():
    body = "A" * 4000 + "\t" + "B" * 4000
    line = _values_line(_data("varchar(max)", "varchar", "str", body))
    assert "CAST('' AS varchar(max)) + '" + "A" * 4000 + "' + CHAR(9) + '" + "B" * 4000 + "'" in line


def test_a_short_line_break_in_a_max_or_lob_column_still_starts_as_max():
    # Under 4,000 characters, so the chain would not truncate, but the column is max:
    # the pieces are still non-max and the script names the type up front.
    short = _values_line(_data("nvarchar(max)", "nvarchar", "nstr", "a\r\nb"))
    assert "CAST(N'' AS nvarchar(max)) + N'a' + NCHAR(13) + NCHAR(10) + N'b'" in short
    lob = _values_line(_data("ntext", "ntext", "nstr", "a\nb"))
    assert "CAST(N'' AS nvarchar(max)) + N'a' + NCHAR(10) + N'b'" in lob
    text = _values_line(_data("text", "text", "str", "a\nb"))
    assert "CAST('' AS varchar(max)) + 'a' + CHAR(10) + 'b'" in text


def test_a_value_over_the_non_max_limit_starts_as_max_even_when_the_column_is_not():
    body = "A" * 2000 + "\n" + "B" * 2000  # 4,001 nvarchar characters
    line = _values_line(_data("nvarchar(4000)", "nvarchar", "nstr", body))
    assert "CAST(N'' AS nvarchar(max))" in line
    wide = "C" * 4000 + "\n" + "D" * 4000  # 8,001 varchar characters
    varchar = _values_line(_data("varchar(8000)", "varchar", "str", wide))
    assert "CAST('' AS varchar(max))" in varchar


def test_short_and_single_piece_literals_stay_as_they_were():
    short = _data("nvarchar(50)", "nvarchar", "nstr", "it's\r\nok  ")
    assert "(1, N'it''s' + NCHAR(13) + NCHAR(10) + N'ok  ')" in short
    assert "CAST(N'' AS nvarchar(max))" not in short
    assert "CAST('' AS varchar(max))" not in short
    # 6,001 characters, one piece: a long literal is already (max), and nothing is joined.
    one = _data("nvarchar(max)", "nvarchar", "nstr", "A" * 6001)
    assert f"(1, N'{'A' * 6001}')" in one
    assert "CAST(N'' AS nvarchar(max))" not in one
    # Under the varchar limit, and not a max column: the chain fits in 8,000 as long
    # as the line break is CHAR(10). NCHAR(10) would make it nvarchar, cut at 4,000.
    fits = _data("varchar(100)", "varchar", "str", "A" * 3000 + "\n" + "B" * 3000)
    assert "(1, '" + "A" * 3000 + "' + CHAR(10) + '" + "B" * 3000 + "')" in fits
    assert "CAST('' AS varchar(max))" not in fits
    exact = _data("nvarchar(4000)", "nvarchar", "nstr", "A" * 1999 + "\r\n" + "B" * 1999)
    assert "CAST(N'' AS nvarchar(max))" not in exact


# --- SQ-2 reading .sql bytes ----------------------------------------------------------------


def _utf16(text: str) -> bytes:
    return text.encode("utf-16")  # byte order mark, little endian on this platform


def test_read_folder_reads_utf16_with_a_byte_order_mark(tmp_path):
    use_layout("type")
    path = tmp_path / "Views" / "dbo.v.sql"
    path.parent.mkdir(parents=True)
    path.write_bytes(_utf16(VIEW_TEXT))
    objects, unknown = read_folder(tmp_path)
    assert unknown == []
    assert objects == {VIEW: normalize(VIEW_TEXT)}
    assert "café" in objects[VIEW]
    # Big endian is the other mark SSMS can write.
    path.write_bytes(b"\xfe\xff" + VIEW_TEXT.encode("utf-16-be"))
    assert read_folder(tmp_path)[0][VIEW] == normalize(VIEW_TEXT)


def test_read_folder_still_reads_utf8_with_or_without_a_mark(tmp_path):
    use_layout("type")
    path = tmp_path / "Views" / "dbo.v.sql"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xef\xbb\xbf" + VIEW_TEXT.encode("utf-8"))
    assert read_folder(tmp_path)[0] == {VIEW: normalize(VIEW_TEXT)}
    path.write_bytes(VIEW_TEXT.encode("utf-8"))
    assert read_folder(tmp_path)[0] == {VIEW: normalize(VIEW_TEXT)}


def test_read_folder_reports_every_file_that_is_not_utf8_or_utf16(tmp_path):
    use_layout("type")
    views = tmp_path / "Views"
    views.mkdir()
    raw = VIEW_TEXT.encode("cp1252")
    (views / "dbo.v.sql").write_bytes(raw)
    (views / "dbo.w.sql").write_bytes(raw)
    (views / "dbo.ok.sql").write_bytes(VIEW_TEXT.encode("utf-8"))
    with pytest.raises(Exception, match="not UTF-8/UTF-16") as caught:
        read_folder(tmp_path)
    message = str(caught.value)
    assert "Views/dbo.v.sql" in message and "Views/dbo.w.sql" in message
    assert "\ufffd" not in message


def test_a_utf16_table_can_be_rewritten_and_a_trigger_taken_out_of_it(tmp_path):
    use_layout("type")
    path = tmp_path / "Tables" / "dbo.Customer.sql"
    path.parent.mkdir(parents=True)
    path.write_bytes(_utf16(TABLE_TEXT))
    wider = TABLE_TEXT.replace("[Id] int NOT NULL", "[Id] int NOT NULL\n     ,[Name] nvarchar(50) NULL")
    write_object(tmp_path, TABLE, wider)
    assert "nvarchar(50)" in path.read_text(encoding="utf-8")
    assert not path.read_bytes().startswith(b"\xff\xfe")

    use_layout("schema")
    shared = tmp_path / "dbo" / "Tables" / "Customer.sql"
    shared.parent.mkdir(parents=True)
    shared.write_bytes(_utf16(TABLE_TEXT + TRIGGER_TEXT))
    objects, unknown = read_folder(tmp_path)
    assert unknown == [] and set(objects) == {TABLE, TRIGGER}
    write_object(tmp_path, TABLE, wider)
    assert "nvarchar(50)" in shared.read_text(encoding="utf-8")
    delete_object(tmp_path, TRIGGER)
    left, _ = read_folder(tmp_path)
    assert set(left) == {TABLE}
    assert "trCustomer" not in shared.read_text(encoding="utf-8")


def test_a_utf16_migration_is_read_and_a_cp1252_one_is_an_error(tmp_path):
    folder = tmp_path / mig.FOLDER
    folder.mkdir()
    good = folder / "20261201120000_note.sql"
    good.write_bytes(_utf16("-- sqlsc: after\nSELECT 'café';\nGO\n"))
    (found,) = mig.read_folder(tmp_path)
    assert found.when == mig.AFTER and "café" in found.text
    (folder / "20261201120001_bad.sql").write_bytes("SELECT 'café';\n".encode("cp1252"))
    with pytest.raises(Exception, match="not UTF-8/UTF-16") as caught:
        mig.read_folder(tmp_path)
    assert "Migrations/20261201120001_bad.sql" in str(caught.value)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _repo(root: Path) -> None:
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "Dev")
    _git(root, "config", "commit.gpgsign", "false")
    _git(root, "config", "core.autocrlf", "false")


def test_read_tree_and_head_text_read_utf16_and_refuse_cp1252(tmp_path):
    _repo(tmp_path)
    folder = tmp_path / "database" / "Views"
    folder.mkdir(parents=True)
    view = folder / "dbo.v.sql"
    view.write_bytes(_utf16(VIEW_TEXT))
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "utf-16 view")
    files = git_ops.read_tree(tmp_path, "HEAD", tmp_path / "database")
    assert files == {"Views/dbo.v.sql": VIEW_TEXT}
    assert "café" in files["Views/dbo.v.sql"]
    assert git_ops.head_text(tmp_path, "database/Views/dbo.v.sql") == VIEW_TEXT
    (folder / "dbo.bad.sql").write_bytes(VIEW_TEXT.encode("cp1252"))
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "cp1252 view")
    with pytest.raises(Exception, match="not UTF-8/UTF-16") as caught:
        git_ops.read_tree(tmp_path, "HEAD", tmp_path / "database")
    assert "dbo.bad.sql" in str(caught.value)
    assert "\ufffd" not in str(caught.value)
    with pytest.raises(Exception, match="not UTF-8/UTF-16") as at_head:
        git_ops.head_text(tmp_path, "database/Views/dbo.bad.sql")
    assert "dbo.bad.sql" in str(at_head.value)


def _init(root: Path) -> None:
    result = CliRunner().invoke(
        cli_mod.main,
        [
            "--config",
            str(root / "sqlsc.yml"),
            "init",
            "--layout",
            "type",
            "--kind",
            "sql_server",
            "--server",
            "example.invalid",
            "--database",
            "Audit",
        ],
    )
    assert result.exit_code == 0, result.output


def test_status_json_reports_a_file_that_is_not_utf8(tmp_path):
    _init(tmp_path)
    path = tmp_path / "database" / "Views" / "dbo.v.sql"
    path.parent.mkdir(parents=True)
    path.write_bytes(VIEW_TEXT.encode("cp1252"))
    result = CliRunner().invoke(cli_mod.main, ["--config", str(tmp_path / "sqlsc.yml"), "--json", "status"])
    assert result.exit_code == 2, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["error"]["kind"] == "encoding"
    assert "Views/dbo.v.sql" in payload["error"]["message"]
    assert "not UTF-8/UTF-16" in payload["error"]["message"]
    assert "\ufffd" not in payload["error"]["message"]


def test_deploy_json_reads_a_utf16_commit_and_refuses_a_cp1252_one(tmp_path, fake_db):  # noqa: F811
    _repo(tmp_path)
    folder = tmp_path / "database" / "Views"
    folder.mkdir(parents=True)
    (folder / "dbo.v.sql").write_bytes(_utf16(VIEW_TEXT))
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "utf-16 view")
    utf16 = _git(tmp_path, "rev-parse", "HEAD")
    _init(tmp_path)
    deploy = CliRunner().invoke(
        cli_mod.main,
        ["--config", str(tmp_path / "sqlsc.yml"), "--json", "deploy", "--ref", utf16, "--dry-run"],
    )
    assert deploy.exit_code == 0, deploy.output
    planned = json.loads(deploy.output)
    assert planned["ok"] is True
    assert planned["steps"][0]["statements"] == ["CREATE VIEW dbo.v AS SELECT 'café';"]
    assert "café" in planned["script"] and "\ufffd" not in planned["script"]

    (folder / "dbo.v.sql").write_bytes(VIEW_TEXT.encode("cp1252"))
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "cp1252 view")
    refused = CliRunner().invoke(
        cli_mod.main, ["--config", str(tmp_path / "sqlsc.yml"), "--json", "deploy", "--dry-run"]
    )
    assert refused.exit_code == 2, refused.output
    payload = json.loads(refused.output)
    assert payload["ok"] is False and payload["error"]["kind"] == "encoding"
    assert "not UTF-8/UTF-16" in payload["error"]["message"]
    assert "dbo.v.sql" in payload["error"]["message"]


# --- SQ-4 sync record ---------------------------------------------------------------------------


def test_a_failed_sync_save_leaves_the_previous_record(tmp_path, monkeypatch):
    view = ObjectKey("view", "dbo", "v1")
    first = "CREATE VIEW dbo.v1 AS SELECT 1;\nGO\n"
    sync = SyncRecord.load(tmp_path, "dev")
    sync.record(view, first)
    sync.save()
    original = sync.path.read_bytes()
    assert sync.dirty is False

    sync.record(view, "CREATE VIEW dbo.v1 AS SELECT 2;\nGO\n")
    assert sync.dirty is True

    def fail_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="disk full"):
        sync.save()
    assert sync.path.read_bytes() == original
    assert SyncRecord.load(tmp_path, "dev").hashes == {view: digest(first)}
    assert sync.dirty is True
    assert list(sync.path.parent.glob(".*.tmp")) == []
