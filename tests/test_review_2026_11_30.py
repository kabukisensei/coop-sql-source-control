"""Regression tests for the 2026-11-30 review: a bare `GO` on a CRLF line (#103).

A migration committed with Windows line endings reaches `deploy` as Git stores it
(`git_ops.read_tree` decodes the blob as is), while the working-tree read folds
CRLF to LF. The separator must cut the file the same way either way, so a deploy
never sends a batch with `GO` still inside it (ODBC answers with a syntax error).
Offline: a real Git repo, a fake connection; no SQL runs anywhere.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import git_ops
from coop_sqlsc import migrations as mig
from coop_sqlsc.catalog import CatalogResult
from coop_sqlsc.objects import batch_pieces, batches

from .test_review_fixes import Recorder

CRLF = b"-- sqlsc: after\r\nSELECT 1;\r\nGO\r\nSELECT 2;\r\nGO\r\n"
LF = CRLF.replace(b"\r\n", b"\n")


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def run(root: Path, *args: str):
    return CliRunner().invoke(cli_mod.main, ["--config", str(root / "sqlsc.yml"), *args])


# --- the splitter -------------------------------------------------------------------------------


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_bare_and_commented_go_lines_split_alike_on_either_line_ending(eol):
    script = eol.join(["SELECT 1;", "GO", "SELECT 2;", "go -- deploy", "SELECT 3;", "GO 2", "SELECT 4;", "GO;", ""])
    assert batches(script) == ["SELECT 1;", "SELECT 2;", "SELECT 3;", "SELECT 4;"]
    # The pieces give the text back unchanged, carriage returns included.
    assert "".join(piece for _, piece in batch_pieces(script)) == script


def test_a_go_inside_a_crlf_literal_or_comment_is_kept():
    script = "SELECT 'x\r\nGO\r\ny';\r\nGO\r\n/* a\r\nGO\r\nb */ SELECT 2;\r\n-- GO\r\nGO\r\n"
    assert batches(script) == ["SELECT 'x\r\nGO\r\ny';", "/* a\r\nGO\r\nb */ SELECT 2;\r\n-- GO"]


# --- a committed CRLF migration through deploy ------------------------------------------------


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A Git repo with a CRLF migration committed BEFORE sqlsc init, linked to a fake, empty database."""
    return _committed_before_init(tmp_path, monkeypatch, {"20261130120000_crlf.sql": CRLF, "20261130120001_lf.sql": LF})


def _committed_before_init(tmp_path: Path, monkeypatch, scripts: dict[str, bytes]):
    conn = Recorder()
    monkeypatch.setattr(cli_mod, "open_connection", lambda target: conn)
    monkeypatch.setattr(cli_mod, "read_database", lambda c, t: CatalogResult({}, []))
    monkeypatch.setattr(cli_mod, "_peek_locks", lambda s, u: ({}, "dev@example.com", None))
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "dev@example.com")
    git(tmp_path, "config", "user.name", "Dev")
    git(tmp_path, "config", "core.autocrlf", "false")
    folder = tmp_path / "database" / mig.FOLDER
    folder.mkdir(parents=True)
    for name, body in scripts.items():
        (folder / name).write_bytes(body)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "migrations from before sqlsc")
    shown = subprocess.run(
        ["git", "show", f"HEAD:database/{mig.FOLDER}/{next(iter(scripts))}"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )
    assert b"\r\n" in shown.stdout
    init = ["init", "--layout", "type", "--kind", "sql_server", "--server", "example.invalid", "--database", "Audit"]
    result = run(tmp_path, *init)
    assert result.exit_code == 0, result.output
    # init writes `*.sql text` to .gitattributes: committing the migrations again would
    # normalize them, but the historical commit keeps its CRLF blobs for good.
    git(tmp_path, "add", ".gitattributes", ".gitignore", "sqlsc.yml", "database/.editorconfig")
    git(tmp_path, "commit", "-qm", "sqlsc init")
    before_init = git(tmp_path, "rev-parse", "HEAD~1")
    return tmp_path, conn, before_init


def _migration_statements(payload: dict) -> dict[str, list[str]]:
    return {step["object"]: step["statements"] for step in payload["steps"] if step["action"] == "migrate"}


def test_read_tree_keeps_the_blob_as_stored_and_the_migration_still_splits(repo):
    root, _, before_init = repo
    files = git_ops.read_tree(root, before_init, root / "database")
    assert files[f"{mig.FOLDER}/20261130120000_crlf.sql"] == CRLF.decode()
    crlf, lf = mig.from_files(files)
    assert (crlf.when, lf.when) == (mig.AFTER, mig.AFTER)
    assert mig.statements(crlf) == ["SELECT 1;", "SELECT 2;"] == mig.statements(lf)


def test_deploy_plans_a_committed_crlf_migration_like_get_latest(repo):
    root, conn, before_init = repo
    deploy = run(root, "--json", "deploy", "--ref", before_init, "--dry-run")
    assert deploy.exit_code == 0, deploy.output
    latest = run(root, "--json", "get-latest", "--dry-run")
    assert latest.exit_code == 0, latest.output
    planned = _migration_statements(json.loads(deploy.output))
    from_latest = _migration_statements(json.loads(latest.output))
    # The exact keys: an empty plan on both sides must not pass.
    assert (
        set(planned)
        == set(from_latest)
        == {f"{mig.FOLDER}/20261130120000_crlf.sql", f"{mig.FOLDER}/20261130120001_lf.sql"}
    )
    for key, statements in planned.items():
        # The same batches; only the record row differs: deploy notes the commit it ran, get-latest none.
        assert statements[:-1] == from_latest[key][:-1]
        assert statements[-1].endswith(f"'{before_init}')"), statements[-1]
        assert from_latest[key][-1].endswith(", NULL)"), from_latest[key][-1]
        assert "SELECT 1;" in statements and "SELECT 2;" in statements
        assert not any("GO" in s for s in statements), statements
    assert not any("SELECT 1;" in sql or "INSERT" in sql.upper() for sql in conn.ran)  # a dry run applies nothing


# --- a multi-line CRLF migration (the fix round after #104) -----------------------------------

MULTILINE = (
    b"-- sqlsc: after\r\n"
    b"UPDATE dbo.T\r\n"
    b"SET X = 1 -- why\r\n"
    b"WHERE Y = 2;\r\n"
    b"GO\r\n"
    b"/* two\r\nlines */\r\n"
    b"SELECT 3;\r\n"
    b"GO\r\n"
)


def test_a_multiline_crlf_migration_from_git_plans_and_writes_like_get_latest(tmp_path, monkeypatch):
    root, _, before_init = _committed_before_init(tmp_path, monkeypatch, {"20261130120002_multi.sql": MULTILINE})
    out = root / "release.sql"
    deploy = run(root, "--json", "deploy", "--ref", before_init, "--dry-run", "--output", str(out))
    assert deploy.exit_code == 0, deploy.output
    latest = run(root, "--json", "get-latest", "--dry-run")
    assert latest.exit_code == 0, latest.output
    planned = _migration_statements(json.loads(deploy.output))
    from_latest = _migration_statements(json.loads(latest.output))
    key = f"{mig.FOLDER}/20261130120002_multi.sql"
    assert set(planned) == set(from_latest) == {key}
    assert planned[key][:-1] == from_latest[key][:-1]
    assert "UPDATE dbo.T\nSET X = 1 -- why\nWHERE Y = 2;" in planned[key]
    assert "/* two\nlines */\r\nSELECT 3;" not in planned[key]
    assert "/* two\nlines */\nSELECT 3;" in planned[key]
    # The release script carries no carriage return of the migration's own: written
    # on Windows it would otherwise come out as CR CR LF.
    assert b"\r" not in out.read_bytes()


def test_migration_line_endings_fold_outside_literals_only():
    text = "-- sqlsc: after\r\nSELECT 'a\r\nb', [c\rd]\r\nFROM T;\r\nGO\rSELECT 2;\rGO\r"
    assert mig.statements(mig.parse("20261130120003_x", text)) == ["SELECT 'a\r\nb', [c\rd]\nFROM T;", "SELECT 2;"]


def test_the_release_script_file_keeps_lf_on_windows(tmp_path, monkeypatch):
    """--output is written with LF line endings, so a CR LF inside a migration's
    literal is not turned into CR CR LF by Windows' newline translation. Linux does not
    translate, so the Windows text-mode write is stood in for here: LF becomes CR LF
    unless the caller asks for `newline="\\n"`."""
    real = Path.write_text

    def windows_write_text(self, data, encoding=None, errors=None, newline=None):
        if newline is None:
            data = data.replace("\n", "\r\n")
        return real(self, data, encoding=encoding, errors=errors, newline=newline)

    literal = b"-- sqlsc: after\r\nINSERT dbo.T VALUES ('a\r\nb');\r\nGO\r\n"
    root, _, before_init = _committed_before_init(tmp_path, monkeypatch, {"20261130120004_lit.sql": literal})
    monkeypatch.setattr(Path, "write_text", windows_write_text)
    out = root / "release.sql"
    deploy = run(root, "deploy", "--ref", before_init, "--dry-run", "--output", str(out))
    assert deploy.exit_code == 0, deploy.output
    written = out.read_bytes()
    assert b"VALUES ('a\r\nb');\n" in written
    assert b"\r\r\n" not in written
