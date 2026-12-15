"""`sqlsc sign-in`: the one command that puts a sign-in prompt in front of a person.

It runs `az login` for the target's tenant and the Azure SQL audience, and then proves
the sign-in by taking a token the way every other command does. `az login` exiting 0 is
not proof (a cached account is enough for that), and neither is anything it prints.

Nothing here runs az, reaches Azure or opens a database: az is a faked subprocess and the
credential a faked class. The token the fake hands out is a sentinel, and every test that
gets one checks it shows up nowhere.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import connect, fabric_api
from coop_sqlsc.config import ConfigError, Target

from . import entra_samples as samples

FAKE_AZ = os.path.join(os.sep, "opt", "fake-azure-cli", "az")
FAKE_TENANT = "00000000-0000-0000-0000-0000000000ff"
EXPIRES = 4102444800  # 2100-01-01T00:00:00Z
ACCOUNT_JSON = b'[{"user": {"name": "nobody@example.invalid"}, "tenantId": "fake", "accessToken": "eyJ.STDOUT.TOKEN"}]'
BROWSER_NOTE = "A web browser has been opened for nobody@example.invalid. Please continue the login there.\n"


class FakeAz:
    """Stands in for subprocess.Popen: one faked `az` run, with what it was started with."""

    def __init__(self, exit_code: int = 0, stderr: str = "", raises: BaseException | None = None):
        self.exit_code, self.stderr, self.raises = exit_code, stderr, raises
        self.runs: list[tuple[list[str], dict]] = []
        self.killed = False
        self.pid = 424242
        self.returncode: int | None = None

    def __call__(self, args, **options):
        self.runs.append((list(args), options))
        return self

    def communicate(self, timeout=None):
        if self.raises is not None and not self.killed:
            raise self.raises
        self.returncode = self.exit_code
        return ACCOUNT_JSON, (BROWSER_NOTE + self.stderr).encode("utf-8")

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True


class Credential:
    """Stands in for DefaultAzureCredential; `fails_with` makes token acquisition fail."""

    fails_with: str | None = None
    asked: list[dict] = []

    def __init__(self, **kwargs):
        assert kwargs.get("exclude_interactive_browser_credential") is True
        self.kwargs = kwargs

    def get_token(self, *scopes, **kwargs):
        assert scopes == (connect.TOKEN_SCOPE,), "the token request keeps its own, single-slash scope"
        type(self).asked.append({**self.kwargs, **kwargs})
        if type(self).fails_with is not None:
            raise RuntimeError(type(self).fails_with)

        class Token:
            token = samples.SENTINEL_TOKEN
            expires_on = EXPIRES

        return Token()


class Stale:
    """A token cached earlier in the run: sign-in must not accept it as proof."""

    token = "eyJ.STALE.TOKEN"
    expires_on = EXPIRES


@pytest.fixture
def az(monkeypatch):
    """A machine with the Azure CLI installed and a credential that works; returns the fake az."""
    fake = FakeAz()
    killed: list[tuple] = []
    real_run = subprocess.run

    def run_or_record(args, **options):
        # Only taskkill is sqlsc's; libraries run programs of their own (platform checks).
        if "taskkill" in str(args[0]).lower():
            killed.append(("run", list(args)))
            return None
        return real_run(args, **options)

    monkeypatch.setattr("azure.identity.DefaultAzureCredential", Credential)
    monkeypatch.setattr(Credential, "fails_with", None)
    monkeypatch.setattr(Credential, "asked", [])
    monkeypatch.setattr(connect, "find_az", lambda *a, **k: None if k.get("only_skipped") else FAKE_AZ)
    monkeypatch.setattr(connect, "_tokens", {})
    monkeypatch.setattr(connect.os, "killpg", lambda pid, sig: killed.append(("killpg", pid, sig)), raising=False)
    monkeypatch.setattr(connect.subprocess, "run", run_or_record)
    monkeypatch.setattr(connect.subprocess, "Popen", fake)
    fake.tree_kills = killed
    return fake


def write_config(root: Path, *, auth: str = "entra", kind: str = "azure_sql", tenant: str = "", user: str = "") -> Path:
    lines = [
        "folder: database",
        "target: dev",
        "targets:",
        "  dev:",
        f"    kind: {kind}",
        "    server: example-server.database.windows.net",
        "    database: Sales",
        f"    auth: {auth}",
    ]
    lines += [f"    tenant_id: {tenant}"] if tenant else []
    lines += [f"    user: {user}"] if user else []
    path = root / "sqlsc.yml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (root / "database").mkdir(exist_ok=True)
    return path


def run(root: Path, *args: str):
    return CliRunner().invoke(cli_mod.main, ["--config", str(root / "sqlsc.yml"), *args])


def snapshot(root: Path) -> dict[str, tuple[int, bytes]]:
    """Every file and folder under root, with its content and modification time."""
    found = {}
    for path in sorted(root.rglob("*")):
        found[path.relative_to(root).as_posix()] = (
            path.stat().st_mtime_ns,
            path.read_bytes() if path.is_file() else b"<folder>",
        )
    return found


def nothing_secret_in(result, root: Path) -> None:
    """Neither the token the credential handed out, nor anything az printed about the account."""
    shown = [result.output, result.stdout, result.stderr, repr(result.exception), str(result.exception)]
    shown += [path.read_text(encoding="utf-8", errors="replace") for path in root.rglob("*") if path.is_file()]
    for text in shown:
        for secret in (samples.SENTINEL_TOKEN, "SENTINEL", "eyJ", "STDOUT.TOKEN", "nobody@example.invalid"):
            assert secret not in text


# --- success ---------------------------------------------------------------------------------


def test_sign_in_runs_az_login_for_azure_sql_then_proves_it_with_a_token(tmp_path, az):
    write_config(tmp_path, tenant=FAKE_TENANT)
    connect._tokens[FAKE_TENANT] = Stale()
    before = snapshot(tmp_path)

    result = run(tmp_path, "--json", "sign-in", "--target", "dev")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "ok": True,
        "target": "dev",
        "tenant_id": FAKE_TENANT,
        "verified": True,
        "expires_on": "2100-01-01T00:00:00Z",
    }
    ((args, options),) = az.runs
    assert args == [
        FAKE_AZ,
        "login",
        "--scope",
        "https://database.windows.net//.default",
        "--allow-no-subscriptions",
        "--tenant",
        FAKE_TENANT,
    ]
    assert options["stdin"] == subprocess.DEVNULL, "az must never wait on sqlsc's input"
    assert options["stdout"] == subprocess.PIPE and options["stderr"] == subprocess.PIPE
    assert Path(options["cwd"]).resolve() != tmp_path.resolve(), "az does not run in the work repo"
    if os.name == "nt":
        assert options["creationflags"] == subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        assert options["start_new_session"] is True
    # The cached token was thrown away and a new one really asked for, for this tenant.
    (asked,) = Credential.asked
    assert asked["tenant_id"] == FAKE_TENANT and asked["additionally_allowed_tenants"] == [FAKE_TENANT]
    assert connect._tokens[FAKE_TENANT].token == samples.SENTINEL_TOKEN
    nothing_secret_in(result, tmp_path)
    assert snapshot(tmp_path) == before, "sign-in writes nothing"
    assert az.tree_kills == []


def test_the_scopes_are_two_constants_and_only_the_prompt_has_the_double_slash():
    assert connect.SIGN_IN_SCOPE == "https://database.windows.net//.default"
    assert connect.TOKEN_SCOPE == "https://database.windows.net/.default"
    assert connect.az_login_args("az", "")[1:] == [
        "login",
        "--scope",
        connect.SIGN_IN_SCOPE,
        "--allow-no-subscriptions",
    ]


def test_json_may_follow_the_command_and_the_target_defaults_to_sqlsc_yml(tmp_path, az):
    write_config(tmp_path)
    result = run(tmp_path, "sign-in", "--json")
    assert result.exit_code == 0, result.output
    answer = json.loads(result.stdout)
    assert answer == {
        "ok": True,
        "target": "dev",
        "tenant_id": None,
        "verified": True,
        "expires_on": "2100-01-01T00:00:00Z",
    }
    ((args, _),) = az.runs
    assert "--tenant" not in args
    nothing_secret_in(result, tmp_path)


def test_without_json_success_is_one_line(tmp_path, az):
    write_config(tmp_path, tenant=FAKE_TENANT)
    result = run(tmp_path, "sign-in", "--target", "dev")
    assert result.exit_code == 0, result.output
    said = " ".join(result.stdout.split())
    assert said == (
        f"✓ Signed in to Azure for 'dev' (tenant {FAKE_TENANT}); a token for Azure SQL was acquired, "
        "good until 2100-01-01 00:00 UTC."
    )
    nothing_secret_in(result, tmp_path)


# --- failures --------------------------------------------------------------------------------


def error_of(result) -> dict:
    assert result.exit_code == 2, result.output
    answer = json.loads(result.stdout)
    assert answer["ok"] is False
    return answer["error"]


def test_az_login_exiting_0_is_not_enough_without_a_token(tmp_path, az, monkeypatch):
    write_config(tmp_path)
    monkeypatch.setattr(Credential, "fails_with", samples.SYNTHETIC_AADSTS70043)
    before = snapshot(tmp_path)
    result = run(tmp_path, "--json", "sign-in", "--target", "dev")
    error = error_of(result)
    assert (error["kind"], error["code"], error["target"], error["action"]) == (
        "sign_in_required",
        "AADSTS70043",
        "dev",
        "sign_in",
    )
    assert "`az login` finished, but a token for Azure SQL still could not be acquired" in error["message"]
    assert "not complete" in error["message"] and "verified" not in result.stdout
    assert len(az.runs) == 1 and Credential.asked, "the token really was asked for"
    assert snapshot(tmp_path) == before
    nothing_secret_in(result, tmp_path)


def test_a_cached_token_is_never_taken_as_proof(tmp_path, az, monkeypatch):
    write_config(tmp_path)
    connect._tokens[""] = Stale()
    monkeypatch.setattr(Credential, "fails_with", samples.REAL_NOT_LOGGED_IN)
    error = error_of(run(tmp_path, "--json", "sign-in"))
    assert error["kind"] == "sign_in_required"


def test_a_missing_azure_cli_is_said_so_and_nothing_is_run(tmp_path, az, monkeypatch):
    write_config(tmp_path)
    monkeypatch.setattr(connect, "find_az", lambda *a, **k: None)
    before = snapshot(tmp_path)
    result = run(tmp_path, "--json", "sign-in", "--target", "dev")
    error = error_of(result)
    assert list(error) == ["kind", "message", "target"]
    assert (error["kind"], error["target"]) == ("azure_cli_unavailable", "dev")
    assert "Azure CLI" in error["message"] and "Install it" in error["message"]
    assert az.runs == [] and Credential.asked == []
    assert snapshot(tmp_path) == before


def test_an_azure_cli_that_cannot_be_started_is_unavailable_too(tmp_path, az):
    write_config(tmp_path)
    az.raises = PermissionError(13, "Permission denied")
    error = error_of(run(tmp_path, "--json", "sign-in"))
    assert error["kind"] == "azure_cli_unavailable" and Credential.asked == []


def test_a_failed_az_login_reports_only_its_error_lines(tmp_path, az):
    write_config(tmp_path)
    az.exit_code = 1
    az.stderr = (
        "WARNING: signed in before as nobody@example.invalid\n"
        f"ERROR: AADSTS50076: Due to a configuration change you must use multi-factor authentication. "
        f"Trace ID: {samples.TRACE_ID} Correlation ID: {samples.CORRELATION_ID} token {samples.SENTINEL_TOKEN}\n"
        "Interactive authentication is needed. Please run:\naz login --scope https://database.windows.net//.default\n"
    )
    before = snapshot(tmp_path)
    result = run(tmp_path, "--json", "sign-in", "--target", "dev")
    error = error_of(result)
    assert (error["kind"], error["code"], error["action"]) == ("sign_in_required", "AADSTS50076", "sign_in")
    assert "AADSTS50076" in error["message"] and samples.TRACE_ID in error["message"]
    assert Credential.asked == [], "a failed az login is not followed by a token request that could mask it"
    assert snapshot(tmp_path) == before
    nothing_secret_in(result, tmp_path)


def test_a_sign_in_that_policy_blocks_does_not_ask_for_another_sign_in(tmp_path, az):
    write_config(tmp_path)
    az.exit_code = 1
    az.stderr = "ERROR: AADSTS53003: Access has been blocked by Conditional Access policies.\n"
    error = error_of(run(tmp_path, "--json", "sign-in"))
    assert (error["kind"], error["code"]) == ("connect", "AADSTS53003") and "action" not in error
    assert "Signing in again will not fix this" in error["message"]


@pytest.mark.parametrize(
    "stderr",
    [
        "ERROR: User cancelled the Accounts Control Operation.. Status: Response_Status.Status_UserCanceled\n",
        "ERROR: Authentication failed: access_denied: the user canceled the request.\n",
    ],
)
def test_a_prompt_the_user_closed_is_cancelled_not_failed(tmp_path, az, stderr):
    write_config(tmp_path)
    az.exit_code = 1
    az.stderr = stderr
    before = snapshot(tmp_path)
    result = run(tmp_path, "--json", "sign-in", "--target", "dev")
    error = error_of(result)
    assert (error["kind"], error["target"]) == ("sign_in_cancelled", "dev")
    assert "code" not in error and "action" not in error
    assert "cancelled. Nothing was changed." in error["message"]
    assert Credential.asked == [] and snapshot(tmp_path) == before


def kill_was_requested(az: FakeAz) -> None:
    assert az.killed, "the az process itself"
    if os.name == "nt":
        ((how, args),) = az.tree_kills
        assert (
            how == "run" and args[1:] == ["/T", "/F", "/PID", str(az.pid)] and args[0].lower().endswith("taskkill.exe")
        )
    else:
        assert az.tree_kills == [("killpg", az.pid, signal.SIGKILL)]


def test_a_sign_in_nobody_finishes_times_out_and_az_is_killed_with_its_tree(tmp_path, az):
    write_config(tmp_path)
    az.raises = subprocess.TimeoutExpired(cmd="az", timeout=7)
    before = snapshot(tmp_path)
    result = run(tmp_path, "--json", "sign-in", "--target", "dev", "--timeout", "7")
    error = error_of(result)
    assert (error["kind"], error["code"], error["target"]) == ("sign_in_cancelled", "timeout", "dev")
    assert "7 seconds" in error["message"] and "Nothing was changed" in error["message"]
    kill_was_requested(az)
    assert Credential.asked == [] and snapshot(tmp_path) == before
    assert all(args[1] == "login" for args, _ in az.runs), "no logout, no account clear: the cache is left as it was"


def test_ctrl_c_or_sigterm_cancels_and_az_is_killed_with_its_tree(tmp_path, az):
    write_config(tmp_path)
    az.raises = KeyboardInterrupt()
    before = snapshot(tmp_path)
    result = run(tmp_path, "--json", "sign-in", "--target", "dev")
    error = error_of(result)
    assert error["kind"] == "sign_in_cancelled" and "code" not in error
    kill_was_requested(az)
    assert Credential.asked == [] and snapshot(tmp_path) == before


def test_sigterm_while_az_runs_is_handled_like_ctrl_c():
    before = signal.getsignal(signal.SIGTERM)
    with connect._stop_on_terminate():
        handler = signal.getsignal(signal.SIGTERM)
        assert handler is not before
        with pytest.raises(KeyboardInterrupt):
            handler(signal.SIGTERM, None)
    assert signal.getsignal(signal.SIGTERM) is before, "and it is put back afterwards"


def test_the_timeout_is_the_one_asked_for_and_300_by_default(tmp_path, az, monkeypatch):
    write_config(tmp_path)
    seen = []
    monkeypatch.setattr(connect, "run_az", lambda args, timeout: seen.append(timeout) or (0, ""))
    assert run(tmp_path, "--json", "sign-in").exit_code == 0
    assert run(tmp_path, "--json", "sign-in", "--timeout", "45").exit_code == 0
    assert seen == [300, 45]


def test_killing_the_tree_on_each_platform(monkeypatch):
    calls: list = []
    monkeypatch.setattr(connect.os, "killpg", lambda pid, sig: calls.append(("killpg", pid)), raising=False)
    monkeypatch.setattr(connect.subprocess, "run", lambda args, **k: calls.append(list(args)))
    monkeypatch.setenv("SystemRoot", r"C:\Windows")

    process = FakeAz()
    connect.kill_tree(process, windows=False)
    assert calls == [("killpg", process.pid)] and process.killed

    calls.clear()
    process = FakeAz()
    connect.kill_tree(process, windows=True)
    ((taskkill, *rest),) = calls
    assert rest == ["/T", "/F", "/PID", str(process.pid)]
    assert taskkill.startswith(r"C:\Windows") and taskkill.endswith("taskkill.exe"), "by full path, never by name"

    calls.clear()
    finished = FakeAz()
    finished.returncode = 0
    connect.kill_tree(finished, windows=False)
    assert calls == [] and not finished.killed, "a process that already ended is left alone"


posix_only = pytest.mark.skipif(os.name == "nt", reason="a real process group; Windows uses taskkill instead")


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    try:  # killed but not collected yet by whoever inherited it
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        return False


@posix_only
def test_a_real_program_that_times_out_is_killed_with_the_program_it_started(tmp_path):
    """Not az: a shell script that starts a child and waits, as az.cmd starts python."""
    import time

    pid_file = tmp_path / "child.pid"
    script = tmp_path / "waits.sh"
    script.write_text('sleep 60 &\necho $! > "$1"\nwait\n', encoding="utf-8")
    with pytest.raises(subprocess.TimeoutExpired):
        connect.run_az(["/bin/sh", str(script), str(pid_file)], 2)
    child = int(pid_file.read_text().strip())
    deadline = time.monotonic() + 10
    while not _gone(child) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert _gone(child), "the grandchild must not outlive a cancelled sign-in"


@posix_only
def test_a_real_program_gets_no_input_and_only_its_stderr_and_exit_code_come_back():
    code, stderr = connect.run_az(
        ["/bin/sh", "-c", 'read line; echo "account: nobody"; echo "ERROR: nope [$line]" >&2; exit 3'], 30
    )
    assert (code, stderr) == (3, "ERROR: nope []\n")


# --- what it refuses --------------------------------------------------------------------------


@pytest.mark.parametrize("auth, kind, user", [("sql", "sql_server", "sa"), ("windows", "sql_server", "")])
def test_a_target_that_does_not_sign_in_to_azure_is_refused(tmp_path, az, auth, kind, user):
    write_config(tmp_path, auth=auth, kind=kind, user=user)
    before = snapshot(tmp_path)
    result = run(tmp_path, "--json", "sign-in", "--target", "dev")
    error = error_of(result)
    assert list(error) == ["kind", "message"] and error["kind"] == "config"
    assert f"`auth: {auth}`" in error["message"] and "auth: entra" in error["message"]
    assert az.runs == [] and Credential.asked == [] and snapshot(tmp_path) == before


def test_an_unknown_target_is_a_config_error(tmp_path, az):
    write_config(tmp_path)
    error = error_of(run(tmp_path, "--json", "sign-in", "--target", "nowhere"))
    assert error["kind"] == "config" and az.runs == []


@pytest.mark.parametrize("tenant", ["x & calc.exe", '"quoted"', "a|b", "%PATH%", "-flag"])
def test_a_tenant_id_that_is_not_one_never_reaches_the_command_line(tenant):
    target = Target("dev", "azure_sql", "example-server.database.windows.net", "Sales", "entra", tenant_id=tenant)
    with pytest.raises(ConfigError, match="not a tenant id"):
        connect.sign_in(target)


def test_an_interactive_target_and_a_domain_tenant_are_accepted(tmp_path, az):
    write_config(tmp_path, auth="entra-interactive", tenant="example.onmicrosoft.com", user="ada@example.com")
    result = run(tmp_path, "--json", "sign-in")
    assert result.exit_code == 0, result.output
    ((args, _),) = az.runs
    assert args[-2:] == ["--tenant", "example.onmicrosoft.com"]


def test_a_fabric_target_named_by_ids_signs_in_without_asking_the_fabric_api(tmp_path, az, monkeypatch):
    """Looking the server up needs the very token that is missing; sign-in must not need it."""

    def no_lookup(*args, **kwargs):
        raise AssertionError("sign-in must not call the Fabric API")

    monkeypatch.setattr(fabric_api, "lookup_server", no_lookup)
    (tmp_path / "sqlsc.yml").write_text(
        "folder: database\ntarget: gold\ntargets:\n  gold:\n    kind: fabric_warehouse\n    database: WH_Gold\n"
        f"    workspace_id: 00000000-0000-0000-0000-000000000001\n    item_id: 00000000-0000-0000-0000-000000000002\n"
        f"    tenant_id: {FAKE_TENANT}\n",
        encoding="utf-8",
    )
    result = run(tmp_path, "--json", "sign-in")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["target"] == "gold"


# --- finding az -------------------------------------------------------------------------------


def plant(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("planted\n", encoding="utf-8")
    return path


def test_az_is_never_taken_from_the_working_folder(tmp_path, monkeypatch):
    repo, installed = tmp_path / "repo", tmp_path / "Azure CLI" / "wbin"
    for name in ("az.cmd", "az.exe", "az.bat", "az"):
        plant(repo, name)
        plant(repo / "tools", name)
    real = plant(installed, "az.cmd")
    plant(installed, "az")
    monkeypatch.chdir(repo)
    # The current folder by name, as ".", as an empty entry, and a folder inside it: all skipped.
    path = os.pathsep.join([str(repo), ".", "", "tools", str(repo / "tools"), str(installed)])
    assert connect.find_az(path, windows=True) == str(real)
    assert connect.find_az(path, windows=False) == str(installed / "az")
    without = os.pathsep.join([str(repo), ".", "", "tools", str(repo / "tools")])
    assert connect.find_az(without, windows=True) is None
    assert connect.find_az(without, windows=False) is None
    assert connect.find_az(without, windows=True, only_skipped=True) == str(repo / "az.cmd")


def test_az_is_not_taken_from_the_repo_when_run_from_somewhere_else(tmp_path, monkeypatch):
    repo, elsewhere, installed = tmp_path / "repo", tmp_path / "elsewhere", tmp_path / "cli"
    plant(repo / "bin", "az")
    plant(installed, "az")
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    path = os.pathsep.join([str(repo / "bin"), str(installed)])
    assert connect.find_az(path, windows=False) == str(repo / "bin" / "az"), "nothing says that folder is a repo"
    assert connect.find_az(path, skip=[str(repo)], windows=False) == str(installed / "az")


def test_az_names_are_tried_in_order_and_path_folders_in_order(tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    plant(first, "az")
    plant(second, "az.cmd")
    plant(second, "az.exe")
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    path = os.pathsep.join([str(tmp_path / "missing"), str(first), str(second)])
    assert connect.find_az(path, windows=True) == str(first / "az"), "the first folder that has one wins"
    assert connect.find_az(os.pathsep.join([str(second), str(first)]), windows=True) == str(second / "az.cmd")
    assert connect.find_az("", windows=True) is None
    (first / "az").unlink()
    (first / "az").mkdir()
    assert connect.find_az(str(first), windows=False) is None, "a folder called az is not the program"


def test_the_command_passes_the_repo_folder_to_the_lookup(tmp_path, monkeypatch):
    """sqlsc can be run from anywhere with --config; the repo's own folders are still off limits."""
    write_config(tmp_path)
    seen: dict = {}

    def sign_in(target, *, timeout, work_folders):
        seen.update(target=target.name, timeout=timeout, work_folders=list(work_folders))
        return float(EXPIRES)

    monkeypatch.setattr(connect, "sign_in", sign_in)
    assert run(tmp_path, "--json", "sign-in").exit_code == 0
    assert seen == {"target": "dev", "timeout": 300, "work_folders": [str(tmp_path.resolve())]}


def test_a_repo_shipped_az_makes_sign_in_say_where_it_is_not_run_it(tmp_path, monkeypatch):
    write_config(tmp_path)
    plant(tmp_path / "tools", "az")
    plant(tmp_path / "tools", "az.cmd")
    monkeypatch.setenv("PATH", str(tmp_path / "tools"))
    ran: list = []
    monkeypatch.setattr(connect.subprocess, "Popen", lambda *a, **k: ran.append(a))
    result = run(tmp_path, "--json", "sign-in")
    error = error_of(result)
    assert error["kind"] == "azure_cli_unavailable" and ran == []
    assert "inside the working folder" in error["message"]


# --- the advice a failed Refresh gives ----------------------------------------------------------


def test_a_sign_in_required_error_names_the_command_that_fixes_it():
    target = Target("dev", "azure_sql", "example-server.database.windows.net", "Sales", "entra")
    needed = connect.token_error(target, Exception(samples.SYNTHETIC_AADSTS70043))
    assert "Run `sqlsc sign-in --target dev` and try again." in str(needed)
    missing = connect.token_error(target, Exception(samples.REAL_CLI_NOT_FOUND))
    assert "Install it" in str(missing) and "Then run `sqlsc sign-in --target dev`" in str(missing)
