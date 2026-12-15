"""Local edits must preserve every byte outside the reviewed fragment."""

import hashlib
import json
import os
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner

from coop_sqlsc import cli, config, config_edit

ADD = ("targets", "add", "extra", "--kind", "azure_sql", "--server", "<server>", "--database", "<database>")
LOCK = ("locks", "set-target", "extra")
OLD = b"targets:\n  dev: {kind: sql_server, server: '<old>', database: '<old-db>'}\n"
NEW = b"  extra:\n    kind: azure_sql\n    server: <server>\n    database: <database>\n    auth: entra\n"
TOKEN = "eyJ.SENTINEL.TOKEN"


@pytest.fixture
def path(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("A local edit must never look up a server or connect.")

    monkeypatch.setattr(cli, "open_connection", unexpected)
    monkeypatch.setattr(config, "_fill_fabric_server", unexpected)
    path = tmp_path / "sqlsc.yml"
    path.write_bytes(OLD)
    return path


def run(path, *args, error=False, text=False):
    def snapshot():
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in path.parent.iterdir() if p.is_file()}

    before = snapshot()
    result = CliRunner().invoke(cli.main, ["--config", str(path), *args, *([] if text else ["--json"])])
    assert result.exit_code == (2 if error else 0), (result.output, result.exception)
    if error or "--write" not in args:
        assert snapshot() == before
    assert TOKEN not in result.output
    if text:
        return result.output
    doc = json.loads(result.stdout)
    assert doc["ok"] is not error
    if error:
        assert doc["error"]["kind"] == "config" and doc["error"]["message"]
    if error or "--write" not in args:
        assert doc["written"] is False
    return doc


@pytest.mark.parametrize(
    "header", [b"targets:\n", b"targets: # empty", b"targets:\r\n# keep\r\n", OLD + OLD[9:].replace(b"dev", b"other")]
)
def test_proposal_equals_the_only_inserted_bytes(path, header):
    path.write_bytes(header)
    eol = b"\r\n" if b"\r\n" in header else b"\n"
    expected = (b"" if b"\n" in header else eol) + NEW.replace(b"\n", eol)
    preview = run(path, *ADD)
    assert preview["line"] == 2 and preview["proposal"].encode() == expected
    assert run(path, *ADD, "--write")["written"]
    lines = header.splitlines(keepends=True)
    assert path.read_bytes() == lines[0] + expected + b"".join(lines[1:])
    assert config.load(config_path=path).targets["extra"]["auth"] == "entra"


def test_bom_comments_crlf_odd_spacing_and_no_final_newline(path):
    prefix = b"\xef\xbb\xbf# \xc3\xa9\r\ntarget: 'dev'   # keep\r\n\r\ntargets  :   # keep\r\n"
    middle = b"    # untouched\r\n    dev: {kind: sql_server, server: '<old>', database: 'true'}\r\nlocks: # keep\r\n"
    suffix = b"   repo: 'scope'   # last"
    path.write_bytes(prefix + middle + suffix)
    old = config.load(config_path=path).targets
    addition = b"".join(b"  " + line + b"\r\n" for line in NEW.splitlines())
    preview = run(path, *ADD)
    assert preview["line"] == 5 and preview["proposal"].encode() == addition
    run(path, *ADD, "--write")
    assert path.read_bytes() == prefix + addition + middle + suffix
    assert config.load(config_path=path).targets["dev"] == old["dev"]
    checkout = run(path, *LOCK)
    assert checkout["proposal"] == "   target: extra\r\n" and checkout["line"] == 13
    run(path, *LOCK, "--write")
    assert path.read_bytes() == prefix + addition + middle + b"   target: extra\r\n" + suffix
    assert config.load(config_path=path).lock_target == "extra"


@pytest.mark.parametrize("write", [(), ("--write",)])
@pytest.mark.parametrize(
    "source",
    [
        b"targets: {dev: {kind: sql_server}}\n",
        b"targets: {}\n",
        b"folder: scripts\n",
        OLD + b"locks: {repo: example}\n",
        OLD + b"targets:\n",
        OLD.replace(b"dev:", b"dev: &base"),
    ],
)
def test_manual_edit_has_reason_and_copyable_yaml(path, source, write):
    path.write_bytes(source)
    doc = run(path, *ADD, *write, error=True)
    assert NEW.decode() in doc["proposal"]
    output = run(path, *ADD, *write, text=True, error=True)
    assert doc["error"]["message"] in output and doc["proposal"] in output


@pytest.mark.parametrize(
    "source", [b"targets: [\n", b"\xff", b"targets: [eyJ.SENTINEL.TOKEN", b"layout: invalid\n" + OLD]
)
def test_invalid_input_never_prints_file_contents(path, source):
    path.write_bytes(source)
    for text in (False, True):
        run(path, *ADD, "--write", text=text, error=True)


@pytest.mark.parametrize(
    "args",
    [
        (*ADD, "--auth", "sql"),
        (*ADD, "--auth", "entra-interactive"),
        (*ADD, "--auth", "unknown"),
        (*ADD, "--user", TOKEN),
        (*ADD[:-1], "Bearer fake"),
        (*ADD[:-1], "a\nb"),
        (*ADD[:2], "", *ADD[3:]),
        (*ADD[:2], "dev", *ADD[3:]),
        (*ADD[:4], "unknown", *ADD[5:]),
        LOCK,
    ],
)
def test_refuses_invalid_edits(path, args):
    run(path, *args, "--write", error=True)


@pytest.mark.parametrize(
    ("kind", "options", "auth"),
    [
        ("sql_server", [], "windows"),
        ("sql_server", ["--user", "<user>"], "sql"),
        ("azure_sql", ["--auth", "entra-interactive", "--user", "<user>"], "entra-interactive"),
        ("fabric_lakehouse", [], "entra"),
    ],
)
def test_same_defaults_and_quoted_values(path, kind, options, auth):
    args = (*ADD[:2], "true", "--kind", kind, "--server", "<server>", "--database", "a: #b", *options)
    run(path, *args, "--trust-server-certificate", "--write")
    target = config.load(config_path=path).target("true", lookup=False)
    assert target.database == "a: #b" and target.auth == auth and target.trust_server_certificate
    if kind == "fabric_lakehouse":
        assert "table" in run(path, *LOCK[:2], "true", "--write", error=True)["error"]["message"]


def test_checkout_preview_then_each_confirmed_command(path):
    preview = run(path, *ADD, "--preview-locks")
    assert preview["checkout"]["proposal"] == "locks:\n  target: extra\n"
    assert preview["checkout"]["line"] == 1
    run(path, *ADD, "--preview-locks", "--write", error=True)
    run(path, *ADD, "--write", "--if-unchanged", preview["revision"])
    assert run(path, *LOCK)["proposal"] == preview["checkout"]["proposal"]
    run(path, *LOCK, "--write", "--if-unchanged", preview["checkout"]["revision"])
    expected = b"locks:\n  target: extra\ntargets:\n" + NEW + OLD[9:]
    assert path.read_bytes() == expected
    assert run(path, *LOCK, "--write")["written"] is False
    assert "extra" in run(path, *LOCK[:2], "dev", "--write", error=True)["error"]["message"]
    assert path.read_bytes() == expected


def test_stale_preview_or_concurrent_change(path):
    preview = run(path, *ADD)
    path.write_bytes(OLD + b"# edited\n")
    run(path, *ADD, "--write", "--if-unchanged", preview["revision"], error=True)
    original = path.read_bytes
    with patch.object(type(path), "read_bytes", side_effect=[original(), original(), OLD, original()]):
        assert "changed" in run(path, *ADD, "--write", error=True)["error"]["message"]
    assert path.read_bytes() == OLD + b"# edited\n"


@pytest.mark.parametrize("args", [ADD, (*LOCK[:2], "dev")])
def test_equivalence_guard_rejects_valid_but_wrong_yaml(path, monkeypatch, args):
    insert = config_edit._insert
    monkeypatch.setattr(config_edit, "_insert", lambda *a: insert(*a) + b"folder: wrong\n")
    answer = run(path, *args, "--write", error=True)
    assert "exactly" in answer["error"]["message"] and answer["proposal"]


def test_reload_failure_aborts_before_replace(path, monkeypatch):
    load = config.load

    def reject_candidate(**kwargs):
        if kwargs["config_path"] != path:
            raise config.ConfigError("Refused staged configuration.")
        return load(**kwargs)

    monkeypatch.setattr(config, "load", reject_candidate)
    assert "staged" in run(path, *ADD, "--write", error=True)["error"]["message"]


def test_replace_failure_cleans_up_and_preserves_original(path, monkeypatch):
    def refuse(source, dest):
        assert source.parent == path.parent and dest == path
        assert yaml.safe_load(source.read_bytes())["targets"]["extra"]["server"] == "<server>"
        raise PermissionError

    monkeypatch.setattr(os, "replace", refuse)
    run(path, *ADD, "--write", error=True)


@pytest.mark.parametrize("source", [b"targets: []\n", OLD + b"locks: invalid\n"])
def test_non_mapping_sections_get_a_manual_example(path, source):
    path.write_bytes(source)
    doc = run(path, *ADD, "--write", error=True)
    assert yaml.safe_load(doc["proposal"])["targets"]["extra"]["kind"] == "azure_sql"


def test_read_error_is_a_config_refusal(path, monkeypatch):
    read = type(path).read_bytes
    attempts = iter([False, True, False])

    def unreadable(file):
        if next(attempts):
            raise PermissionError(TOKEN)
        return read(file)

    monkeypatch.setattr(type(path), "read_bytes", unreadable)
    assert "Cannot read" in run(path, *ADD, "--write", error=True)["error"]["message"]


def test_existing_empty_locks_block_and_mixed_endings(path):
    path.write_bytes(OLD + b"locks: # team\r\n# preserve\n")
    args = (*LOCK[:2], "dev")
    assert run(path, *args)["proposal"] == "  target: dev\r\n"
    run(path, *args, "--write")
    assert path.read_bytes() == OLD + b"locks: # team\r\n  target: dev\r\n# preserve\n"


def test_checkout_refuses_flow_style_and_a_set_host(path):
    path.write_bytes(OLD + b"locks: {repo: example}\n")
    args = (*LOCK[:2], "dev", "--write")
    doc = run(path, *args, error=True)
    assert "target: dev" in doc["proposal"] and "flow" in doc["error"]["message"]
    path.write_bytes(OLD + b"locks:\n  target: eyJ.SENTINEL.TOKEN\n")
    for text in (True, False):
        run(path, *args, error=True, text=text)
