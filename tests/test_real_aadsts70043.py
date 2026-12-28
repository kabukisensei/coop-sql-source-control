"""The real Azure CLI text for an expired sign-in (AADSTS70043) is read as what it is.

The first tests of the sign-in errors used a made-up `az` line. The real one, redacted by
the repo's owner, is shaped differently: one line, with `SubError: token_expired V2Error:
invalid_grant` in front of the code and `Status: Response_Status.Status_InteractionRequired`
at the end. It has to classify as `sign_in_required` with code `AADSTS70043`, on its own
and as the Azure CLI's entry in the list azure-identity raises.

`invalid_grant` and `Status_InteractionRequired` are also read as signs of a sign-in to
renew, but only as support: neither decides alone.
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
REASON = "The refresh token has expired or is invalid due to sign-in frequency checks by conditional access."
UNKNOWN = "AADSTS99999999"  # not in the table


def test_the_sample_is_the_real_shape():
    real = samples.REAL_AZ_AADSTS70043
    assert real.startswith("ERROR: SubError: token_expired V2Error: invalid_grant AADSTS70043: " + REASON)
    assert real.endswith("Status: Response_Status.Status_InteractionRequired, Error code: 3399614467, Tag: 558133256")
    assert real.count("[REDACTED]") == 4 and "\n" not in real
    assert "maximum allowed lifetime for this request is 86400" in real


@pytest.mark.parametrize("text", [samples.REAL_AZ_AADSTS70043, samples.REAL_AADSTS70043], ids=["bare", "wrapped"])
def test_the_real_text_is_sign_in_required_with_its_code(text):
    assert connect.classify_token_failure(text) == ("sign_in_required", "AADSTS70043")
    error = connect.token_error(AZURE, Exception(text))
    assert (error.kind, error.code, error.action, error.target) == ("sign_in_required", "AADSTS70043", "sign_in", "dev")
    said = str(error)
    assert said.startswith("Could not get an Entra ID token for 'dev': Azure needs you to sign in again (AADSTS70043:")
    assert "Run `sqlsc sign-in --target dev` and try again." in said
    assert "AADSTS70043: " + REASON in said, "what the Azure CLI said is kept"


def test_the_wrapped_text_is_read_from_the_azure_cli_entry_alone():
    assert connect.azure_cli_part(samples.REAL_AADSTS70043) == samples.REAL_AZ_AADSTS70043
    assert connect.azure_cli_part(samples.REAL_AZ_AADSTS70043) == samples.REAL_AZ_AADSTS70043
    assert connect.entra_code(samples.REAL_AZ_AADSTS70043) == "AADSTS70043"


@pytest.mark.parametrize("text", [samples.REAL_AZ_AADSTS70043, samples.REAL_AADSTS70043], ids=["bare", "wrapped"])
def test_the_reason_keeps_the_real_line_and_nothing_else(text):
    reason = connect.token_reason(Exception(text))
    assert "invalid_grant AADSTS70043: " + REASON in reason
    assert "Status_InteractionRequired" in reason and "Trace ID: [REDACTED]" in reason
    assert not reason.startswith("ERROR:") and "ERROR: " not in reason
    assert len(reason) <= 600
    for noise in ("EnvironmentCredential", "ManagedIdentityCredential", "IMDS", "azd auth login", "PowerShell"):
        assert noise not in reason


# --- invalid_grant and Status_InteractionRequired: support, never the only evidence ----------------

BROKER = "Status: Response_Status.Status_InteractionRequired, Error code: 3399614467, Tag: 558133256"


@pytest.mark.parametrize(
    "cli_message, expected",
    [
        # An Entra code the table does not know, backed by either sign.
        (f"ERROR: {UNKNOWN}: Something about the session. {BROKER}", ("sign_in_required", UNKNOWN)),
        (f"ERROR: V2Error: invalid_grant {UNKNOWN}: Something about the session.", ("sign_in_required", UNKNOWN)),
        # The two signs together, with no code at all.
        (
            f"ERROR: SubError: token_expired V2Error: invalid_grant The token is gone. {BROKER}",
            ("sign_in_required", ""),
        ),
        # One sign with nothing beside it decides nothing.
        ("ERROR: V2Error: invalid_grant The token is gone.", ("connect", "")),
        (f"ERROR: The token is gone. {BROKER}", ("connect", "")),
        (f"ERROR: {UNKNOWN}: Something about the session.", ("connect", UNKNOWN)),
        # A code the table knows decides, whatever else is said.
        (f"ERROR: V2Error: invalid_grant AADSTS53003: Blocked. {BROKER}", ("connect", "AADSTS53003")),
        (f"ERROR: V2Error: invalid_grant AADSTS50076: MFA. {BROKER}", ("sign_in_required", "AADSTS50076")),
    ],
)
def test_the_two_signs_count_only_together_with_something_else(cli_message, expected):
    assert connect.classify_token_failure(cli_message) == expected, "bare"
    assert connect.classify_token_failure(samples.aggregated(cli_message)) == expected, "wrapped"


def test_a_sign_in_another_credentials_line_is_not_the_azure_clis():
    """A service principal's `invalid_grant` is nothing a person can sign in to fix."""
    noisy = samples.aggregated(
        "Failed to invoke the Azure CLI",
        powershell=f"{UNKNOWN}: invalid_grant Status_InteractionRequired",
    )
    assert connect.classify_token_failure(noisy) == ("connect", UNKNOWN)


def test_cli_invalid_grant_cannot_borrow_an_unknown_code_from_powershell():
    text = samples.aggregated("ERROR: invalid_grant", powershell=f"{UNKNOWN}: Request refused.")
    assert connect.classify_token_failure(text) == ("connect", UNKNOWN)


def test_cli_invalid_grant_with_the_real_expired_sign_in_keeps_its_code():
    assert connect.classify_token_failure(samples.REAL_AADSTS70043) == ("sign_in_required", "AADSTS70043")


def test_cli_invalid_grant_with_its_own_unknown_code_requires_sign_in():
    text = samples.aggregated(f"ERROR: invalid_grant {UNKNOWN}: Request refused.")
    assert connect.classify_token_failure(text) == ("sign_in_required", UNKNOWN)


@pytest.mark.parametrize(
    "cli_message",
    [
        "ERROR: interaction_required: the session needs a prompt",
        "ERROR: Interactive authentication is needed. Please run:\naz login",
        "Please run 'az login' to set up an account",
    ],
)
def test_what_asks_for_a_login_in_so_many_words_still_decides_alone(cli_message):
    assert connect.classify_token_failure(samples.aggregated(cli_message)) == ("sign_in_required", "")


def test_an_unknown_code_with_support_is_reported_with_that_code():
    text = samples.aggregated(f"ERROR: V2Error: invalid_grant {UNKNOWN}: Something about the session. {BROKER}")
    error = connect.token_error(AZURE, Exception(text))
    assert (error.kind, error.code, error.action) == ("sign_in_required", UNKNOWN, "sign_in")
    assert f"Azure needs you to sign in again ({UNKNOWN})." in str(error)


# --- through the command line -------------------------------------------------------------------


class DriverError(Exception):
    """Stands in for pyodbc.Error."""


def test_status_reports_the_real_failure_as_sign_in_required(tmp_path, monkeypatch):
    (tmp_path / "sqlsc.yml").write_text(
        "folder: database\ntarget: dev\ntargets:\n  dev:\n    kind: azure_sql\n"
        "    server: example-server.database.windows.net\n    database: Sales\n    auth: entra\n",
        encoding="utf-8",
    )
    module = types.ModuleType("pyodbc")
    module.Error = DriverError
    module.pooling = True
    module.drivers = lambda: ["ODBC Driver 18 for SQL Server"]
    monkeypatch.setitem(sys.modules, "pyodbc", module)

    class Credential:
        def __init__(self, **kwargs):
            pass

        def get_token(self, *scopes, **kwargs):
            raise RuntimeError(samples.REAL_AADSTS70043)

    monkeypatch.setattr("azure.identity.DefaultAzureCredential", Credential)
    monkeypatch.setattr(connect, "_tokens", {})
    result = CliRunner().invoke(cli_mod.main, ["--json", "--config", str(tmp_path / "sqlsc.yml"), "status"])
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert list(error) == ["kind", "message", "code", "target", "action"]
    assert (error["kind"], error["code"], error["target"], error["action"]) == (
        "sign_in_required",
        "AADSTS70043",
        "dev",
        "sign_in",
    )
    assert REASON in error["message"] and "[REDACTED]" in error["message"]
