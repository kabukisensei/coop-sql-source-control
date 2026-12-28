"""`sqlsc init --git-init` also makes the folder a Git repository, when it is not in one.

Setting up a new database used to take two tools: `git init`, then `sqlsc init`. With
`--git-init`, init runs `git init` itself once sqlsc.yml is written, and only when the
folder is not already inside a repository. It never commits, adds a remote or changes a
setting. Without the flag nothing is different.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import git_ops

NAMED = ["--kind", "azure_sql", "--server", "example-server.database.windows.net", "--database", "Sales"]


def run(root: Path, *args: str, as_json: bool = True):
    start = ["--json"] if as_json else []
    return CliRunner().invoke(cli_mod.main, [*start, "--config", str(root / "sqlsc.yml"), *args])


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_a_folder_that_is_not_a_repository_becomes_one(tmp_path):
    result = run(tmp_path, "init", *NAMED, "--git-init")
    assert result.exit_code == 0, result.output
    done = json.loads(result.stdout)
    assert done["ok"] is True and done["git_initialized"] is True
    assert (tmp_path / ".git").is_dir() and (tmp_path / "sqlsc.yml").is_file()
    assert Path(git(tmp_path, "rev-parse", "--show-toplevel")).resolve() == tmp_path.resolve()


def test_nothing_is_committed_staged_or_configured(tmp_path):
    assert run(tmp_path, "init", *NAMED, "--git-init").exit_code == 0
    no_commit = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=tmp_path, capture_output=True, check=False)
    assert no_commit.returncode != 0, "there is no commit"
    assert git(tmp_path, "diff", "--cached", "--name-only") == "", "nothing is staged"
    assert git(tmp_path, "remote") == "", "no remote"
    local = git(tmp_path, "config", "--local", "--list")
    assert "user." not in local and "remote." not in local and "branch." not in local


def test_the_text_output_says_what_was_done(tmp_path):
    result = run(tmp_path, "init", *NAMED, "--git-init", as_json=False)
    assert result.exit_code == 0, result.output
    said = " ".join(result.stdout.split())
    assert "a Git repository (`git init`; nothing is committed)" in said


def test_an_existing_repository_is_left_alone(tmp_path):
    git(tmp_path, "init")
    git(tmp_path, "config", "user.email", "ada@example.com")
    before = tree(tmp_path / ".git")
    result = run(tmp_path, "init", *NAMED, "--git-init")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["git_initialized"] is False
    assert tree(tmp_path / ".git") == before, "not re-initialized, nothing touched"
    plain = run(tmp_path, "init", *NAMED, "--git-init", "--force", as_json=False)
    assert plain.exit_code == 0, plain.output
    assert "is already inside a Git repository" in " ".join(plain.stdout.split())
    assert "so `git init` was not run" in " ".join(plain.stdout.split())


def test_a_folder_nested_inside_a_repository_gets_no_repository_of_its_own(tmp_path):
    git(tmp_path, "init")
    nested = tmp_path / "databases" / "sales"
    nested.mkdir(parents=True)
    before = tree(tmp_path / ".git")
    result = run(nested, "init", *NAMED, "--git-init")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["git_initialized"] is False
    assert not (nested / ".git").exists() and (nested / "sqlsc.yml").is_file()
    assert tree(tmp_path / ".git") == before
    assert Path(git(nested, "rev-parse", "--show-toplevel")).resolve() == tmp_path.resolve()


def test_git_missing_is_a_git_error_that_says_the_config_was_written(tmp_path, monkeypatch):
    empty = tmp_path / "no-programs"
    empty.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    result = run(repo, "init", *NAMED, "--git-init")
    assert result.exit_code == 2, result.output
    answer = json.loads(result.stdout)
    assert answer["ok"] is False and answer["error"]["kind"] == "git"
    message = answer["error"]["message"]
    assert f"{repo / 'sqlsc.yml'} was written" in message
    assert "`git init` was not run" in message and "git is not installed or not on PATH" in message
    assert "Install Git, then run `git init` in that folder." in message
    assert (repo / "sqlsc.yml").is_file() and not (repo / ".git").exists()
    plain = run(repo, "init", *NAMED, "--git-init", "--force", as_json=False)
    assert plain.exit_code == 2 and "was written, but `git init` was not run" in " ".join(plain.stderr.split())


def test_without_the_flag_nothing_changes(tmp_path, monkeypatch):
    def never(*args, **kwargs):
        raise AssertionError("git must not be asked anything without --git-init")

    monkeypatch.setattr(git_ops, "init_repo", never)
    result = run(tmp_path, "init", *NAMED)
    assert result.exit_code == 0, result.output
    done = json.loads(result.stdout)
    assert "git_initialized" not in done, "the document is the one it always was"
    assert not (tmp_path / ".git").exists()


def test_a_refused_sqlsc_yml_means_git_init_is_not_run(tmp_path):
    (tmp_path / "sqlsc.yml").write_text("folder: database\ntarget: dev\n", encoding="utf-8")
    result = run(tmp_path, "init", *NAMED, "--git-init")
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert error["kind"] == "config" and "already exists" in error["message"]
    assert not (tmp_path / ".git").exists()
    assert (tmp_path / "sqlsc.yml").read_text(encoding="utf-8") == "folder: database\ntarget: dev\n"


def test_a_target_that_cannot_be_written_means_git_init_is_not_run(tmp_path):
    result = run(tmp_path, "init", "--kind", "azure_sql", "--database", "Sales", "--git-init")
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["error"]["kind"] == "config"
    assert list(tmp_path.iterdir()) == []


def test_a_repository_git_cannot_read_is_not_nested_into(tmp_path):
    """A `.git` that git itself refuses (here a file that points nowhere) is still a sign that
    the folder belongs to a repository: a second one inside it would be worse than none."""
    (tmp_path / ".git").write_text("gitdir: /nowhere/at/all\n", encoding="utf-8")
    nested = tmp_path / "sales"
    nested.mkdir()
    result = run(nested, "init", *NAMED, "--git-init")
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert error["kind"] == "git" and "was written, but `git init` was not run" in error["message"]
    assert "could not read the repository at" in error["message"] and "Nothing else was changed." in error["message"]
    assert not (nested / ".git").exists() and (nested / "sqlsc.yml").is_file()


def test_init_repo_reports_what_it_did(tmp_path):
    created, where = git_ops.init_repo(tmp_path)
    assert (created, where) == (True, tmp_path)
    again, root = git_ops.init_repo(tmp_path)
    assert again is False and root.resolve() == tmp_path.resolve()


def test_a_stray_empty_git_folder_higher_up_is_not_a_repository(tmp_path):
    """Seen on a real machine: an empty `.git` folder in a parent. git says there is no
    repository, so there is none, and the folder gets its own."""
    (tmp_path / ".git").mkdir()
    nested = tmp_path / "sales"
    nested.mkdir()
    result = run(nested, "init", *NAMED, "--git-init")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["git_initialized"] is True
    assert (nested / ".git" / "HEAD").is_file() and list((tmp_path / ".git").iterdir()) == []
