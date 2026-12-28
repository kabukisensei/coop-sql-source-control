"""Every sample of an Entra sign-in failure the tests read, in one place.

What sqlsc has to classify is the text of the exception azure-identity raises from
`DefaultAzureCredential(...).get_token(...)`: one line per credential it tried, shaped
`<tab><CredentialName>: <that credential's message>`, between a first line and a
troubleshooting link. Only the AzureCliCredential entry matters on a developer's
machine; the rest is noise that must not be mistaken for the cause.

Where each sample comes from:

- REAL_CLI_NOT_FOUND and REAL_NOT_LOGGED_IN are the exact text azure-identity 1.27.1
  raised offline on a Linux machine, with `az` off PATH and with `az` installed but not
  logged in. Nothing in them names a person, a tenant or a machine.
- REAL_AZ_AADSTS70043 is what the Azure CLI really printed when the sign-in had expired
  under a Conditional Access sign-in frequency rule, with every timestamp and id replaced
  by `[REDACTED]` by the repo's owner. It is one line, it puts `SubError:` and
  `V2Error: invalid_grant` in front of the code, and it ends with the Windows account
  broker's `Status_InteractionRequired`. REAL_AADSTS70043 is that line as the
  AzureCliCredential entry of the list azure-identity builds.
- SYNTHETIC_AADSTS70043 is NOT a real capture, and is kept as a second shape: the code
  straight after `ERROR:`, ids that are not redacted (so the tests can check they survive)
  and az's own `az login --scope` advice on the lines after. The list around it is what
  azure-identity 1.27.1 really builds (its az subprocess was faked to fail); the az text
  is written from the documented wording, with made-up ids.
- The other AADSTS samples are built the same way from the synthetic az line.
"""

from __future__ import annotations

_BEFORE_CLI = (
    "DefaultAzureCredential failed to retrieve a token from the included credentials.\n"
    "Attempted credentials:\n"
    "\tEnvironmentCredential: EnvironmentCredential authentication unavailable. Environment variables are not "
    "fully configured.\n"
    "Visit https://aka.ms/azsdk/python/identity/environmentcredential/troubleshoot to troubleshoot this issue.\n"
    "\tWorkloadIdentityCredential: WorkloadIdentityCredential authentication unavailable. The workload options "
    "are not fully configured. See the troubleshooting guide for more information: "
    "https://aka.ms/azsdk/python/identity/workloadidentitycredential/troubleshoot. Missing required arguments: "
    "'tenant_id', 'client_id', 'token_file_path'.\n"
    "\tManagedIdentityCredential: ManagedIdentityCredential authentication unavailable, no response from the "
    "IMDS endpoint.\n"
    "\tSharedTokenCacheCredential: SharedTokenCacheCredential authentication unavailable. No accounts were found "
    "in the cache.\n"
    "\tVisualStudioCodeCredential: VisualStudioCodeCredential requires the 'azure-identity-broker' package to be "
    "installed. You must also ensure you have the Azure Resources extension installed and have signed in to "
    "Azure via Visual Studio Code.\n"
)
_DEVELOPER_CLI = (
    "\tAzureDeveloperCliCredential: Azure Developer CLI could not be found. Please visit "
    "https://aka.ms/azure-dev for installation instructions and then,once installed, authenticate to your Azure "
    "account using 'azd auth login'.\n"
)
_AFTER_CLI = (
    "\tBrokerCredential: InteractiveBrowserBrokerCredential unavailable. The 'azure-identity-broker' package is "
    "required to use brokered authentication.\n"
    "To mitigate this issue, please refer to the troubleshooting guidelines here at "
    "https://aka.ms/azsdk/python/identity/defaultazurecredential/troubleshoot."
)

# Real: `az` is not on PATH (and neither is PowerShell).
REAL_CLI_NOT_FOUND = (
    _BEFORE_CLI
    + "\tAzureCliCredential: Azure CLI not found on path\n"
    + "\tAzurePowerShellCredential: PowerShell is not installed\n"
    + _DEVELOPER_CLI
    + _AFTER_CLI
)

# Real: `az` is installed and nobody has run `az login`.
REAL_NOT_LOGGED_IN = (
    _BEFORE_CLI
    + "\tAzureCliCredential: Please run 'az login' to set up an account\n"
    + "\tAzurePowerShellCredential: Az.Account module >= 2.2.0 is not installed\n"
    + _DEVELOPER_CLI
    + _AFTER_CLI
)

TRACE_ID = "00000000-0000-0000-0000-00000000aaaa"
CORRELATION_ID = "00000000-0000-0000-0000-00000000bbbb"
_IDS = f"Trace ID: {TRACE_ID} Correlation ID: {CORRELATION_ID} Timestamp: 2026-01-02 00:00:00Z"
_AZ_ADVICE = (
    "Interactive authentication is needed. Please run:\naz login --scope https://database.windows.net/.default\n"
)

# SYNTHETIC: what az is expected to print for an expired sign-in frequency window.
AZ_AADSTS70043 = (
    "ERROR: AADSTS70043: The refresh token has expired or is invalid due to sign-in frequency checks by "
    "conditional access. The token was issued on 2026-01-01T00:00:00.0000000Z and the maximum allowed lifetime "
    f"for this request is 43200. {_IDS}\n" + _AZ_ADVICE
)


# REAL (redacted): see the module docstring. Not one character of it is made up.
REAL_AZ_AADSTS70043 = (
    "ERROR: SubError: token_expired V2Error: invalid_grant AADSTS70043: The refresh token has expired or "
    "is invalid due to sign-in frequency checks by conditional access. The token was issued on "
    "[REDACTED] and the maximum allowed lifetime for this request is 86400. Trace ID: [REDACTED] "
    "Correlation ID: [REDACTED] Timestamp: [REDACTED]. Status: "
    "Response_Status.Status_InteractionRequired, Error code: 3399614467, Tag: 558133256"
)


def az_error(code: str, text: str = "The request was refused.") -> str:
    """SYNTHETIC az stderr for any Entra code, in the same shape as AZ_AADSTS70043."""
    return f"ERROR: {code}: {text} {_IDS}\n" + _AZ_ADVICE


def aggregated(cli_message: str, *, powershell: str = "Az.Account module >= 2.2.0 is not installed") -> str:
    """DefaultAzureCredential's failure text with this as what AzureCliCredential said."""
    return (
        _BEFORE_CLI
        + f"\tAzureCliCredential: {cli_message}\n"
        + f"\tAzurePowerShellCredential: {powershell}\n"
        + _DEVELOPER_CLI
        + _AFTER_CLI
    )


def without_azure_cli(first_credential: str) -> str:
    """The list when a credential ahead of the Azure CLI failed outright, which ends it there."""
    return (
        "DefaultAzureCredential failed to retrieve a token from the included credentials.\n"
        "Attempted credentials:\n"
        f"\t{first_credential}\n"
        "To mitigate this issue, please refer to the troubleshooting guidelines here at "
        "https://aka.ms/azsdk/python/identity/defaultazurecredential/troubleshoot."
    )


SYNTHETIC_AADSTS70043 = aggregated(AZ_AADSTS70043)
REAL_AADSTS70043 = aggregated(REAL_AZ_AADSTS70043)

# az crashed and dumped a traceback, as it does for some token failures. SYNTHETIC.
AZ_TRACEBACK = (
    "ERROR: The command failed with an unexpected error. Here is the traceback:\n"
    f"ERROR: AADSTS700082: The refresh token has expired due to inactivity. {_IDS}\n"
    "Traceback (most recent call last):\n"
    '  File "C:\\Users\\someone\\azure-cli\\knack\\cli.py", line 233, in invoke\n'
    "    cmd_result = self.invocation.execute(args)\n"
    '  File "/home/someone/.azure/cliextensions/x.py", line 1, in f\n'
    "    raise error\n"
    "msal.exceptions.MsalError: refresh failed\n"
    "To check existing issues, please visit: https://github.com/Azure/azure-cli/issues\n"
)

# Obviously fake credentials, for the tests that prove none of them is ever shown.
FAKE_JWT = "eyJhbGciOiJGQUtFIn0.eyJzdWIiOiJub2JvZHkifQ.ZmFrZS1zaWduYXR1cmU"
SENTINEL_TOKEN = "eyJ.SENTINEL.TOKEN"

# Driver messages. The text is what ODBC Driver 18 prints; names and addresses are made up.
_DRIVER = "[Microsoft][ODBC Driver 18 for SQL Server][SQL Server]"
DRIVER_LOGIN_FAILED = (
    f"[28000] {_DRIVER}Login failed for user '<token-identified principal>'. (18456) (SQLDriverConnect)"
)
DRIVER_CANNOT_OPEN = (
    f'[42000] {_DRIVER}Cannot open database "Sales" requested by the login. The login failed. (4060) (SQLDriverConnect)'
)
DRIVER_FIREWALL = (
    f"[42000] {_DRIVER}Cannot open server 'example-server' requested by the login. Client with IP address "
    "'203.0.113.7' is not allowed to access the server. To enable access, use the Azure Management Portal or run "
    "sp_set_firewall_rule on the master database to create a firewall rule for this IP address or address range. "
    "It may take up to five minutes for this change to take effect. (40615) (SQLDriverConnect)"
)
DRIVER_UNAVAILABLE = (
    f"[HY000] {_DRIVER}Database 'Sales' on server 'example-server' is not currently available. Please retry the "
    "connection later. If the problem persists, contact customer support, and provide them the session tracing "
    "ID of '00000000-0000-0000-0000-00000000cccc'. (40613) (SQLDriverConnect)"
)
DRIVER_SQL_LOGIN_FAILED = f"[28000] {_DRIVER}Login failed for user 'app_reader'. (18456) (SQLDriverConnect)"

# The ODBC driver's own sign-in (`auth: entra-interactive`) not happening. The sentence is the
# one a teammate's Refresh showed under the SSMS add-in; the SQLSTATE and the driver prefix
# around it are put together from the driver's usual shape, not captured.
DRIVER_INTERACTIVE_FAILED = (
    "[FA004] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Failed to authenticate the user '' in Entra ID "
    "(Authentication option is 'ActiveDirectoryInteractive').\r\nError code 0x534; state 11 (0) (SQLDriverConnect)"
)
