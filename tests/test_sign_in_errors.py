"""A sign-in problem is reported as what it is, not as free text to be read.

With `auth: entra` sqlsc takes a token from azure-identity without ever prompting. When
the cached Azure CLI sign-in has expired (Conditional Access sign-in frequency,
AADSTS70043), the failure used to be a `connect` error whose text ended "Run `az login`"
and whose real cause had been thrown away: azure-identity lists every credential it
tried, one tab-indented line each, and only the first line of that list was kept.

Now the error says which it is (`sign_in_required`, `azure_cli_unavailable`,
`database_access_denied`, or `connect` as before), carries the Entra code, the target
and what to do, and never shows anything that looks like a token.
"""

from __future__ import annotations

import json
import sys
import types

import pytest
from click.testing import CliRunner

from coop_sqlsc import cli as cli_mod
from coop_sqlsc import connect
from coop_sqlsc.config import Target

from . import entra_samples as samples

AZURE = Target("dev", "azure_sql", "example-server.database.windows.net", "Sales", "entra")


def one_line(text: str) -> str:
    """Console output with the line wrapping taken out."""
    return " ".join(text.split())


# --- reading azure-identity's failure text ---------------------------------------------------


def test_the_azure_cli_line_is_read_out_of_the_whole_credential_list():
    assert connect.azure_cli_part(samples.REAL_CLI_NOT_FOUND) == "Azure CLI not found on path"
    assert connect.azure_cli_part(samples.REAL_NOT_LOGGED_IN) == "Please run 'az login' to set up an account"
    cli = connect.azure_cli_part(samples.SYNTHETIC_AADSTS70043)
    assert cli.startswith("ERROR: AADSTS70043:") and cli.endswith(
        "az login --scope https://database.windows.net/.default"
    )
    assert "PowerShell" not in cli and "Broker" not in cli and "troubleshooting guidelines" not in cli
    # One credential's own message (not a list) is all there is to read.
    assert connect.azure_cli_part(samples.AZ_AADSTS70043) == samples.AZ_AADSTS70043
    # A list that ended before the Azure CLI has nothing from it.
    assert connect.azure_cli_part(samples.without_azure_cli("EnvironmentCredential: boom")) == ""


def test_an_expired_sign_in_frequency_window_asks_for_a_sign_in_and_keeps_the_code():
    assert connect.classify_token_failure(samples.SYNTHETIC_AADSTS70043) == ("sign_in_required", "AADSTS70043")
    error = connect.token_error(AZURE, Exception(samples.SYNTHETIC_AADSTS70043))
    assert (error.kind, error.code, error.action, error.target) == ("sign_in_required", "AADSTS70043", "sign_in", "dev")
    text = str(error)
    assert "AADSTS70043" in text and "sign in again" in text and "sign-in frequency" in text
    assert samples.TRACE_ID in text and samples.CORRELATION_ID in text, "support asks for these"


def test_the_reason_keeps_the_azure_cli_line_and_drops_the_other_credentials():
    """The line that names the cause starts with a tab and the credential's name, so the
    old first-line-plus-ERROR-lines rule threw it away (the 2026-12 handoff)."""
    reason = connect.token_reason(Exception(samples.SYNTHETIC_AADSTS70043))
    assert "AADSTS70043: The refresh token has expired or is invalid due to sign-in frequency" in reason
    assert samples.TRACE_ID in reason and samples.CORRELATION_ID in reason
    for noise in ("EnvironmentCredential", "ManagedIdentityCredential", "IMDS", "VisualStudioCode", "azd auth login"):
        assert noise not in reason
    assert "az login --scope" not in reason, "sqlsc's own message says what to run"
    assert len(reason) <= 600


@pytest.mark.parametrize("code", [code for code, (sign_in, _) in connect.ENTRA_CODES.items() if sign_in])
def test_every_code_that_a_sign_in_fixes_is_sign_in_required(code):
    error = connect.token_error(AZURE, Exception(samples.aggregated(samples.az_error(code))))
    assert (error.kind, error.code, error.action) == ("sign_in_required", code, "sign_in")
    assert code in str(error)


@pytest.mark.parametrize("code", [code for code, (sign_in, _) in connect.ENTRA_CODES.items() if not sign_in])
def test_a_code_that_a_sign_in_cannot_fix_stays_connect_and_says_what_it_means(code):
    error = connect.token_error(AZURE, Exception(samples.aggregated(samples.az_error(code))))
    assert (error.kind, error.code, error.action) == ("connect", code, "")
    text = str(error)
    assert connect.ENTRA_CODES[code][1] in text and code in text
    assert "Signing in again will not fix this" in text, "az's own `az login` advice must not send them in a loop"


def test_the_table_holds_the_documented_codes():
    fixes = {code for code, (sign_in, _) in connect.ENTRA_CODES.items() if sign_in}
    assert fixes == {
        "AADSTS70043",
        "AADSTS70044",
        "AADSTS70008",
        "AADSTS700082",
        "AADSTS50173",
        "AADSTS50076",
        "AADSTS50074",
        "AADSTS50072",
        "AADSTS700020",
    }
    assert set(connect.ENTRA_CODES) - fixes == {
        "AADSTS53000",
        "AADSTS53001",
        "AADSTS53002",
        "AADSTS53003",
        "AADSTS530032",
        "AADSTS53004",
        "AADSTS90002",
    }


def test_a_longer_code_is_not_read_as_the_shorter_one_it_starts_with():
    assert connect.entra_code("ERROR: AADSTS700082: expired") == "AADSTS700082"
    assert connect.classify_token_failure(samples.aggregated(samples.az_error("AADSTS530032"))) == (
        "connect",
        "AADSTS530032",
    )


def test_no_login_at_all_asks_for_a_sign_in_without_a_code():
    error = connect.token_error(AZURE, Exception(samples.REAL_NOT_LOGGED_IN))
    assert (error.kind, error.code, error.action) == ("sign_in_required", "", "sign_in")
    assert "Please run 'az login' to set up an account" in str(error)


def test_a_missing_azure_cli_is_its_own_kind():
    error = connect.token_error(AZURE, Exception(samples.REAL_CLI_NOT_FOUND))
    assert (error.kind, error.code, error.action, error.target) == ("azure_cli_unavailable", "", "", "dev")
    assert "Azure CLI" in str(error) and "was not found" in str(error)


@pytest.mark.parametrize(
    "cli_message",
    ["Azure CLI not found on path", "'az' is not recognized as an internal or external command", "FileNotFoundError"],
)
def test_each_way_the_azure_cli_says_it_is_missing(cli_message):
    assert connect.classify_token_failure(samples.aggregated(cli_message))[0] == "azure_cli_unavailable"


def test_another_credential_that_is_not_installed_is_not_a_missing_azure_cli():
    """PowerShell and the Azure Developer CLI are "not installed" and "could not be found"
    in nearly every real failure; only the Azure CLI's own line may say the CLI is missing."""
    noisy = samples.aggregated("Failed to invoke the Azure CLI", powershell="FileNotFoundError: pwsh not found on path")
    assert connect.classify_token_failure(noisy) == ("connect", "")
    assert connect.classify_token_failure(samples.REAL_NOT_LOGGED_IN)[0] == "sign_in_required"
    error = connect.token_error(AZURE, Exception(noisy))
    assert error.kind == "connect" and str(error).startswith(
        "Could not get an Entra ID token for 'dev'. Run `az login`"
    )


def test_an_unknown_code_is_carried_but_decides_nothing():
    text = samples.without_azure_cli(
        "EnvironmentCredential: Authentication failed: AADSTS7000215: Invalid client secret."
    )
    assert connect.classify_token_failure(text) == ("connect", "AADSTS7000215")
    error = connect.token_error(AZURE, Exception(text))
    assert (error.kind, error.code) == ("connect", "AADSTS7000215")
    assert "AADSTS7000215: Invalid client secret" in str(error), "the reason is kept when the Azure CLI gave none"


def test_a_code_from_another_credential_counts_when_the_azure_cli_gave_none():
    text = samples.without_azure_cli("SharedTokenCacheCredential: AADSTS50076: MFA is required.")
    assert connect.classify_token_failure(text) == ("sign_in_required", "AADSTS50076")


def test_an_az_traceback_is_dropped_and_the_cause_kept():
    reason = connect.token_reason(Exception(samples.aggregated(samples.AZ_TRACEBACK)))
    assert "AADSTS700082: The refresh token has expired due to inactivity." in reason
    assert samples.TRACE_ID in reason
    for gone in ("Traceback", "cli.py", "someone", "invocation.execute", "The command failed"):
        assert gone not in reason
    assert connect.classify_token_failure(samples.aggregated(samples.AZ_TRACEBACK)) == (
        "sign_in_required",
        "AADSTS700082",
    )


# --- nothing that looks like a credential leaves sqlsc ------------------------------------------


def test_a_token_in_the_failure_text_never_reaches_the_message():
    leaky = samples.aggregated(
        f"ERROR: AADSTS70043: expired. Authorization: Bearer {samples.FAKE_JWT} "
        f'{{"access_token": "{samples.FAKE_JWT}", "refresh_token": "0.AAAA-fake-refresh"}} '
        f"token {samples.SENTINEL_TOKEN}"
    )
    error = connect.token_error(AZURE, Exception(leaky))
    text = str(error)
    assert error.code == "AADSTS70043" and "AADSTS70043" in text
    for secret in (samples.FAKE_JWT, samples.SENTINEL_TOKEN, "0.AAAA-fake-refresh", "eyJ"):
        assert secret not in text
    assert "[removed]" in text


def test_scrubbing_leaves_ordinary_text_alone():
    plain = (
        "Could not connect to Azure SQL Database 'dev' (example-server.database.windows.net): see the driver "
        "message. Driver said: invalid_token is not a field; set password_env: SQLSC_PASSWORD; "
        "https://database.windows.net//.default"
    )
    assert connect.scrub_secrets(plain) == plain


def test_sanitize_takes_out_paths_and_keeps_links():
    text = connect.sanitize(
        'failed reading "C:\\Users\\someone\\.azure\\msal_token_cache.bin" and /home/someone/.azure/cache.json; '
        "see https://aka.ms/azsdk/python/identity/defaultazurecredential/troubleshoot"
    )
    assert "someone" not in text and ".azure" not in text
    assert "https://aka.ms/azsdk/python/identity/defaultazurecredential/troubleshoot" in text


def test_a_long_reason_is_cut_but_keeps_the_ids():
    long = samples.aggregated(
        f"ERROR: AADSTS70043: {'x' * 900} Trace ID: {samples.TRACE_ID} Correlation ID: {samples.CORRELATION_ID}"
    )
    reason = connect.token_reason(Exception(long))
    assert len(reason) <= 600
    assert reason.startswith("Azure CLI: AADSTS70043:")
    assert samples.TRACE_ID in reason and samples.CORRELATION_ID in reason


def test_a_connect_error_cannot_hold_a_token_however_it_is_built():
    error = connect.ConnectError(f"driver said Bearer {samples.FAKE_JWT}")
    assert samples.FAKE_JWT not in str(error) and error.kind == "connect"
    assert (error.code, error.action, error.target) == ("", "", "")


# --- the driver refusing a login that already had its token ---------------------------------------


class DriverError(Exception):
    """Stands in for pyodbc.Error."""


@pytest.mark.parametrize("said", [samples.DRIVER_LOGIN_FAILED, samples.DRIVER_CANNOT_OPEN])
def test_a_refused_login_with_a_token_in_hand_is_access_denied(said):
    error = connect.driver_error(AZURE, DriverError(said))
    assert (error.kind, error.code, error.action, error.target) == ("database_access_denied", "", "", "dev")
    assert "signing in again will not help" in str(error) and said in str(error)


@pytest.mark.parametrize("said", [samples.DRIVER_FIREWALL, samples.DRIVER_UNAVAILABLE])
def test_a_firewall_or_an_unavailable_database_stays_connect(said):
    error = connect.driver_error(AZURE, DriverError(said))
    assert error.kind == "connect" and error.target == "dev"
    assert str(error) == connect._explain(AZURE, DriverError(said)), "the message is the one it has always been"


@pytest.mark.parametrize(
    "auth, user", [("sql", "app_reader"), ("windows", ""), ("entra-interactive", "ada@example.com")]
)
def test_a_refused_login_without_sqlscs_own_token_stays_connect(auth, user):
    target = Target("dev", "azure_sql", "example-server.database.windows.net", "Sales", auth, user=user)
    error = connect.driver_error(target, DriverError(samples.DRIVER_SQL_LOGIN_FAILED))
    assert error.kind == "connect"
    assert "the server rejected the sign-in" in str(error)


# --- through the command line ------------------------------------------------------------------


class FakeToken:
    token = samples.SENTINEL_TOKEN
    expires_on = 4102444800  # 2100-01-01


def fake_credential(monkeypatch, *, fails_with: str | None = None) -> None:
    """Replaces DefaultAzureCredential: it raises this text, or hands out the sentinel token."""

    class Credential:
        def __init__(self, **kwargs):
            assert kwargs.get("exclude_interactive_browser_credential") is True, "background sign-in never prompts"

        def get_token(self, *scopes, **kwargs):
            assert scopes == (connect.TOKEN_SCOPE,)
            if fails_with is not None:
                raise RuntimeError(fails_with)
            return FakeToken()

    monkeypatch.setattr("azure.identity.DefaultAzureCredential", Credential)
    monkeypatch.setattr(connect, "_tokens", {})


def fake_driver(monkeypatch, *, says: str | None = None) -> None:
    """Replaces pyodbc with a driver that refuses every connect with this message."""
    module = types.ModuleType("pyodbc")
    module.Error = DriverError
    module.pooling = True
    module.drivers = lambda: ["ODBC Driver 18 for SQL Server"]

    def refuse(*args, **kwargs):
        raise DriverError("08001", says or "no driver message")

    module.connect = refuse
    monkeypatch.setitem(sys.modules, "pyodbc", module)


def write_config(root, *, auth: str = "entra", kind: str = "azure_sql", user: str = "") -> None:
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
    if user:
        lines.append(f"    user: {user}")
    (root / "sqlsc.yml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(root, *args: str):
    return CliRunner().invoke(cli_mod.main, ["--config", str(root / "sqlsc.yml"), *args])


def error_of(result) -> dict:
    assert result.exit_code == 2, result.output
    answer = json.loads(result.stdout)
    assert answer["ok"] is False and list(answer) == ["ok", "error"]
    return answer["error"]


def test_status_reports_sign_in_required_with_code_target_and_action(tmp_path, monkeypatch):
    write_config(tmp_path)
    fake_driver(monkeypatch)
    fake_credential(monkeypatch, fails_with=samples.SYNTHETIC_AADSTS70043)
    error = error_of(run(tmp_path, "--json", "status"))
    assert list(error) == ["kind", "message", "code", "target", "action"]
    assert (error["kind"], error["code"], error["target"], error["action"]) == (
        "sign_in_required",
        "AADSTS70043",
        "dev",
        "sign_in",
    )
    assert "AADSTS70043" in error["message"] and samples.TRACE_ID in error["message"]


def test_status_reports_a_missing_azure_cli(tmp_path, monkeypatch):
    write_config(tmp_path)
    fake_driver(monkeypatch)
    fake_credential(monkeypatch, fails_with=samples.REAL_CLI_NOT_FOUND)
    error = error_of(run(tmp_path, "--json", "status"))
    assert list(error) == ["kind", "message", "target"], "no code and no action when there is none to give"
    assert (error["kind"], error["target"]) == ("azure_cli_unavailable", "dev")


def test_status_reports_access_denied_once_the_token_was_had(tmp_path, monkeypatch):
    write_config(tmp_path)
    fake_driver(monkeypatch, says=samples.DRIVER_LOGIN_FAILED)
    fake_credential(monkeypatch)
    result = run(tmp_path, "--json", "status")
    error = error_of(result)
    assert list(error) == ["kind", "message", "target"]
    assert (error["kind"], error["target"]) == ("database_access_denied", "dev")
    assert "action" not in error, "nothing here may send the user to sign in again"
    assert samples.SENTINEL_TOKEN not in result.output


def test_a_firewall_error_is_still_connect(tmp_path, monkeypatch):
    write_config(tmp_path)
    fake_driver(monkeypatch, says=samples.DRIVER_FIREWALL)
    fake_credential(monkeypatch)
    error = error_of(run(tmp_path, "--json", "status"))
    assert error["kind"] == "connect" and error["target"] == "dev"
    assert "40615" in error["message"] and "code" not in error and "action" not in error


def test_a_blocked_sign_in_is_connect_with_its_code(tmp_path, monkeypatch):
    write_config(tmp_path)
    fake_driver(monkeypatch)
    fake_credential(monkeypatch, fails_with=samples.aggregated(samples.az_error("AADSTS53003")))
    error = error_of(run(tmp_path, "--json", "status"))
    assert list(error) == ["kind", "message", "code", "target"]
    assert (error["kind"], error["code"]) == ("connect", "AADSTS53003")
    assert "blocked by a Conditional Access policy" in error["message"]


def test_a_missing_password_is_the_connect_error_it_always_was(tmp_path, monkeypatch):
    write_config(tmp_path, auth="sql", kind="sql_server", user="sa")
    fake_driver(monkeypatch)
    monkeypatch.delenv("SQLSC_PASSWORD", raising=False)
    error = error_of(run(tmp_path, "--json", "history"))
    assert list(error) == ["kind", "message"]
    assert error["kind"] == "connect" and "SQLSC_PASSWORD" in error["message"]
    assert error_of(run(tmp_path, "--json", "status"))["kind"] == "config", "status has always called this config"


def test_a_config_error_has_only_kind_and_message(tmp_path):
    (tmp_path / "sqlsc.yml").write_text("folder: database\ntarget: nowhere\n", encoding="utf-8")
    error = error_of(run(tmp_path, "--json", "status"))
    assert list(error) == ["kind", "message"] and error["kind"] == "config"


def test_a_token_in_the_failure_never_reaches_the_json_or_the_console(tmp_path, monkeypatch):
    write_config(tmp_path)
    fake_driver(monkeypatch)
    leaky = samples.aggregated(f"ERROR: AADSTS70043: expired. Bearer {samples.FAKE_JWT} and {samples.SENTINEL_TOKEN}")
    fake_credential(monkeypatch, fails_with=leaky)
    for args in (("--json", "status"), ("status",)):
        result = run(tmp_path, *args)
        assert result.exit_code == 2
        for secret in (samples.FAKE_JWT, samples.SENTINEL_TOKEN, "eyJ"):
            assert secret not in result.output and secret not in result.stderr
        assert "AADSTS70043" in result.output


def test_without_json_the_error_is_a_sentence_a_person_can_read(tmp_path, monkeypatch):
    write_config(tmp_path)
    fake_driver(monkeypatch)
    fake_credential(monkeypatch, fails_with=samples.SYNTHETIC_AADSTS70043)
    result = run(tmp_path, "status")
    assert result.exit_code == 2 and result.stdout.strip() == ""
    said = one_line(result.stderr)
    assert said.startswith(
        "✗ Could not get an Entra ID token for 'dev': Azure needs you to sign in again (AADSTS70043:"
    )
    assert "{" not in said and "sign_in_required" not in said, "kinds are for programs; people get the sentence"


def test_every_command_that_connects_reports_the_same_kind(tmp_path, monkeypatch):
    """The kind comes from the connection, so no command can fall back to plain `connect`."""
    write_config(tmp_path)
    fake_driver(monkeypatch)
    fake_credential(monkeypatch, fails_with=samples.SYNTHETIC_AADSTS70043)
    commands = [
        ("status",),
        ("diff",),
        ("script",),
        ("get-latest", "--dry-run"),
        ("checkout", "dbo.NotInTheRepo"),
        ("locks",),
        ("guard", "status"),
        ("history",),
        ("dependencies",),
        ("data", "add", "dbo.Status"),
    ]
    for command in commands:
        result = run(tmp_path, "--json", *command)
        assert result.stdout.strip(), (command, result.output, result.exception)
        error = error_of(result)
        assert (error["kind"], error.get("code"), error.get("target")) == (
            "sign_in_required",
            "AADSTS70043",
            "dev",
        ), command
