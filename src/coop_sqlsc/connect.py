"""Opening a connection to a target over ODBC Driver 18.

Entra ID targets (Azure SQL, Fabric, Synapse) get an access token for the
`https://database.windows.net/` audience from azure-identity, which tries the
same sign-ins coop does: `az login`, environment service principal, managed
identity. The token goes to the driver as SQL_COPT_SS_ACCESS_TOKEN, so no
password is ever in the connection string.

sqlsc never asks for a sign-in on its own: every command runs unattended. When
a target cannot be opened, the ConnectError says which of these it was, so a
caller (the SSMS add-in, an agent) can act on it instead of reading text:

    sign_in_required        Azure wants a fresh interactive sign-in
    azure_cli_unavailable   the Azure CLI, which holds the sign-in, is not installed
    database_access_denied  signed in, but the account cannot open the database
    connect                 everything else (the kind it has always been)

The one place a person is asked to sign in is `sqlsc sign-in` (sign_in below): it
runs `az login` for the target's tenant and the Azure SQL audience, then takes a
token the way every other command does, and only that token counts as success.

The token itself never leaves this module except to the driver: it is not
printed, logged, returned to a caller or written to a file, and every message
is passed through scrub_secrets on its way out.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import struct
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from .config import ConfigError, Target, password_for

SQL_COPT_SS_ACCESS_TOKEN = 1256
TOKEN_SCOPE = "https://database.windows.net/.default"
# What `az login --scope` is given: the resource id `https://database.windows.net/` plus
# `/.default`, hence the two slashes (the shape of Microsoft's own example,
# `az login --scope https://management.core.windows.net//.default`). It is the spelling
# that worked in the session this was written from; the single-slash form is untested
# for the prompt. Either way sign_in only succeeds once a token is really acquired.
SIGN_IN_SCOPE = "https://database.windows.net//.default"
_DRIVER_RE = re.compile(r"^ODBC Driver (\d+) for SQL Server$")


SIGN_IN_REQUIRED = "sign_in_required"
SIGN_IN_CANCELLED = "sign_in_cancelled"  # only from `sqlsc sign-in`: closed, interrupted or timed out
AZURE_CLI_UNAVAILABLE = "azure_cli_unavailable"
DATABASE_ACCESS_DENIED = "database_access_denied"

# The Entra error codes sqlsc knows what to do about, from "Microsoft Entra authentication
# and authorization error codes" (Microsoft Learn, identity-platform/reference-error-codes).
# True: a fresh interactive sign-in is what fixes it, so the error is `sign_in_required`.
# False: signing in again does not help; the error stays `connect` and carries the code.
# A code that is not here is still carried in the error; adding one is one line.
ENTRA_CODES: dict[str, tuple[bool, str]] = {
    "AADSTS70043": (True, "the sign-in has expired under a Conditional Access sign-in frequency rule"),
    "AADSTS70044": (True, "the session has expired under a Conditional Access sign-in frequency rule"),
    "AADSTS70008": (True, "the saved sign-in has expired from inactivity"),
    "AADSTS700082": (True, "the saved sign-in has expired from inactivity"),
    "AADSTS50173": (True, "the saved sign-in was revoked, so a fresh one is needed"),
    "AADSTS50076": (True, "multi-factor authentication is required"),
    "AADSTS50074": (True, "a multi-factor authentication challenge has to be answered"),
    "AADSTS50072": (True, "multi-factor authentication has to be set up interactively"),
    "AADSTS700020": (True, "an interactive sign-in is required"),
    "AADSTS53000": (False, "this device does not meet the organization's Conditional Access compliance rules"),
    "AADSTS53001": (False, "Conditional Access requires a domain-joined device, and this one is not"),
    "AADSTS53002": (False, "Conditional Access does not approve the application used to sign in"),
    "AADSTS53003": (False, "access is blocked by a Conditional Access policy"),
    "AADSTS530032": (False, "access is blocked by a tenant security policy"),
    "AADSTS53004": (False, "multi-factor authentication registration has to be completed first"),
    "AADSTS90002": (False, "the tenant was not found; check `tenant_id`"),
}
_ENTRA_CODE_RE = re.compile(r"AADSTS(\d+)")


class ConnectError(Exception):
    """The target could not be reached; the message says what to check.

    `kind` is the error kind commands report: "connect", or one of the more exact kinds
    above where that is certain. `code` is the Entra error code (AADSTS70043) when the
    failure named one, `action` what fixes it ("sign_in") and `target` the target's name.
    Each is "" when not known. The message never holds a token (see scrub_secrets)."""

    def __init__(self, message: str, *, kind: str = "connect", code: str = "", action: str = "", target: str = ""):
        super().__init__(scrub_secrets(message))
        self.kind = kind
        self.code = code
        self.action = action
        self.target = target


def pick_driver(drivers: list[str]) -> str | None:
    versions = sorted((int(m.group(1)), d) for d in drivers if (m := _DRIVER_RE.match(d)) and int(m.group(1)) >= 18)
    return versions[-1][1] if versions else None


def connection_string(target: Target, driver: str) -> str:
    parts = [
        f"Driver={{{driver}}}",
        f"Server={_server(target)}",
        f"Database={{{target.database}}}",
        "Encrypt=yes",
        f"TrustServerCertificate={'yes' if target.trust_server_certificate else 'no'}",
        f"Connection Timeout={60 if target.kind == 'azure_sql' else 20}",
        "APP=coop-sql-source-control",
    ]
    if target.auth == "sql":
        parts.append(f"UID={{{target.user}}}")
    elif target.auth == "windows":
        parts.append("Trusted_Connection=yes")
    elif target.auth == "entra-interactive":
        parts.append("Authentication=ActiveDirectoryInteractive")
        if target.user:
            parts.append(f"UID={{{target.user}}}")
    return ";".join(parts) + ";"


def _server(target: Target) -> str:
    server = target.server
    if target.kind != "sql_server" and "," not in server and not server.lower().startswith("tcp:"):
        server = f"tcp:{server},1433"
    return server


def open_connection(target: Target) -> Any:
    try:
        import pyodbc
    except ImportError as exc:  # pragma: no cover - depends on the machine
        raise ConnectError(
            "pyodbc could not load. Install the ODBC Driver 18 for SQL Server "
            "(winget install --id Microsoft.msodbcsql.18 -e) and reinstall this tool.",
            target=target.name,
        ) from exc

    # Each run is one short process, so pooling buys nothing; and with it on, the
    # ODBC driver manager loads comsvcs.dll to ask COM+ for the caller's transaction
    # context, an RPC that can hang every connect on the machine when COM+ is stuck.
    # pyodbc reads this once, when it creates its ODBC environment on the first
    # call, so it must be set before pyodbc.drivers().
    pyodbc.pooling = False
    driver = pick_driver(list(pyodbc.drivers()))
    if driver is None:
        raise ConnectError(
            "ODBC Driver 18 for SQL Server is not installed. On Windows: winget install --id Microsoft.msodbcsql.18 -e",
            target=target.name,
        )
    conn_str = connection_string(target, driver)
    attrs: dict[int, Any] = {}
    if target.auth == "sql":
        conn_str += f"PWD={{{_escape(password_for(target))}}};"
    elif target.auth == "entra":
        attrs[SQL_COPT_SS_ACCESS_TOKEN] = pack_token(entra_token(target))

    def attempt() -> Any:
        return pyodbc.connect(conn_str, attrs_before=attrs or None, autocommit=True)

    # Two tries sharing the deadline: a stalled login (seen against Fabric, on and off,
    # from any caller) is usually followed by a normal one, so a retry hides most stalls.
    deadline = connect_deadline()
    first = deadline // 2
    try:
        try:
            conn = connect_within(attempt, first)
        except ConnectTimeout:
            conn = connect_within(attempt, deadline - first)
    except ConnectTimeout as exc:
        exc.seconds = deadline
        raise ConnectError(
            f"Could not connect to {target.label} '{target.name}' ({target.server}): it took the connection but "
            f"did not finish signing in, twice, within {exc.seconds} seconds. Try again; if it keeps happening, check "
            "that the database is running (a paused Fabric capacity or serverless database can take minutes "
            "to wake), or raise SQLSC_CONNECT_TIMEOUT.",
            target=target.name,
        ) from exc
    except pyodbc.Error as exc:
        raise driver_error(target, exc) from exc
    return conn


class ConnectTimeout(Exception):
    def __init__(self, seconds: int) -> None:
        super().__init__(f"no answer within {seconds}s")
        self.seconds = seconds


DEFAULT_CONNECT_DEADLINE = 90


def connect_deadline() -> int:
    """Seconds a connect may take in all, from SQLSC_CONNECT_TIMEOUT (default 90). The
    driver's own login timeout does not cover every stall: a Fabric endpoint has been
    seen to accept the TCP connection and never answer the login, for good."""
    raw = os.environ.get("SQLSC_CONNECT_TIMEOUT", "").strip()
    try:
        return max(5, int(raw)) if raw else DEFAULT_CONNECT_DEADLINE
    except ValueError:
        return DEFAULT_CONNECT_DEADLINE


def connect_within(connect: Callable[[], Any], seconds: int) -> Any:
    """Runs connect() on a daemon thread and gives up after `seconds`. A connect stuck
    in the driver cannot be interrupted, but a daemon thread does not keep the process
    from exiting, so sqlsc still reports the failure and ends."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["conn"] = connect()
        except BaseException as exc:  # handed back to the caller's thread
            box["error"] = exc

    worker = threading.Thread(target=run, name="sqlsc-connect", daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        raise ConnectTimeout(seconds)
    if "error" in box:
        raise box["error"]
    return box["conn"]


_tokens: dict[str, Any] = {}


def entra_token(target: Target) -> str:
    """A token for Azure SQL / Fabric, kept for the rest of this run: getting one through
    `az` takes seconds, and one command often opens two connections (the database and
    its lock table)."""
    cached = _tokens.get(target.tenant_id)
    if cached is not None and cached.expires_on - time.time() > 300:
        return cached.token
    try:
        from azure.identity import DefaultAzureCredential
    except ImportError as exc:  # pragma: no cover
        raise ConnectError("azure-identity is missing; reinstall this tool.", target=target.name) from exc
    quiet_azure_identity()
    kwargs: dict[str, Any] = {"exclude_interactive_browser_credential": True}
    if target.tenant_id:
        kwargs["additionally_allowed_tenants"] = [target.tenant_id]
    try:
        credential = DefaultAzureCredential(**kwargs)
        token = credential.get_token(TOKEN_SCOPE, tenant_id=target.tenant_id or None)
    except Exception as exc:  # azure-identity raises several unrelated types
        raise token_error(target, exc) from exc
    _tokens[target.tenant_id] = token
    return token.token


def token_error(target: Target, exc: Exception) -> ConnectError:
    """The ConnectError for a token that could not be had: its kind and Entra code from
    what the Azure CLI said (see classify_token_failure), and a message that says what to do."""
    kind, code = classify_token_failure(str(exc))
    sign_in, meaning = ENTRA_CODES.get(code, (False, ""))
    start = f"Could not get an Entra ID token for '{target.name}'"
    details = f"Details: {token_reason(exc)}"
    again = "Run `az login` (add --tenant <id> for another tenant) and try again."
    sign_in_command = f"`sqlsc sign-in --target {target.name}`"
    if kind == SIGN_IN_REQUIRED:
        why = f" ({code}: {meaning})" if meaning else (f" ({code})" if code else "")
        message = f"{start}: Azure needs you to sign in again{why}. Run {sign_in_command} and try again. {details}"
        return ConnectError(message, kind=kind, code=code, action="sign_in", target=target.name)
    if kind == AZURE_CLI_UNAVAILABLE:
        message = f"{start}: {INSTALL_AZURE_CLI} Then run {sign_in_command} and try again. {details}"
        return ConnectError(message, kind=kind, target=target.name)
    if meaning and not sign_in:
        message = f"{start}: {meaning} ({code}). Signing in again will not fix this. {details}"
        return ConnectError(message, code=code, target=target.name)
    return ConnectError(f"{start}. {again} {details}", code=code, target=target.name)


INSTALL_AZURE_CLI = (
    "the Azure CLI (`az`), which holds the sign-in, was not found on this machine. Install it "
    "(on Windows: winget install --id Microsoft.AzureCLI -e) and open a new terminal."
)


def classify_token_failure(text: str) -> tuple[str, str]:
    """(error kind, Entra code or "") for an azure-identity failure's text.

    DefaultAzureCredential's message lists every credential it tried, one line each, and
    all but one of them is noise on a developer's machine (no managed identity, no VS Code
    sign-in). What the Azure CLI said decides: its Entra code first, then whether it is
    installed at all, then whether it asks for a login. A code from another credential
    counts only when the Azure CLI gave none. Anything not certain stays `connect`.

    Two things the Azure CLI says are signs of a sign-in that has to be renewed without
    being proof of it: `invalid_grant` (what OAuth answers for a refresh token it no
    longer takes) and `Status_InteractionRequired` (the Windows account broker's status).
    Neither decides alone. Two signs together do, where a sign is one of those two or an
    Entra code the table does not know: an unknown code that comes with either of them
    is a sign-in to renew, and so are the two of them together."""
    cli = azure_cli_part(text)
    code = entra_code(cli)
    if not code and _CLI_MISSING_RE.search(cli):
        return AZURE_CLI_UNAVAILABLE, ""
    code = code or entra_code(text)
    if code in ENTRA_CODES:
        return (SIGN_IN_REQUIRED if ENTRA_CODES[code][0] else "connect"), code
    if _ASKS_FOR_LOGIN_RE.search(cli):
        return SIGN_IN_REQUIRED, code
    signs = (bool(entra_code(cli)), bool(_INVALID_GRANT_RE.search(cli)), bool(_INTERACTION_STATUS_RE.search(cli)))
    if sum(signs) >= 2:
        return SIGN_IN_REQUIRED, code
    return "connect", code


_CREDENTIAL_LINE_RE = re.compile(r"^\s*([A-Za-z]+Credential):\s?(.*)$")
_LIST_EDGE_RE = re.compile(
    r"^(DefaultAzureCredential failed to retrieve|Attempted credentials:|To mitigate this issue)"
)
_CLI_MISSING_RE = re.compile(r"Azure CLI not found on path|'az' is not recognized|FileNotFoundError", re.IGNORECASE)
# What asks for a login in so many words. The broker's `Status_InteractionRequired` is left
# out of this on purpose: it is a supporting sign (see classify_token_failure), not proof.
_ASKS_FOR_LOGIN_RE = re.compile(
    r"az login|(?<!Status_)interaction[_ ]?required|interactive authentication is needed", re.IGNORECASE
)
_INVALID_GRANT_RE = re.compile(r"\binvalid_grant\b")
_INTERACTION_STATUS_RE = re.compile(r"Status_InteractionRequired")


def entra_code(text: str) -> str:
    """The first Entra error code in the text ("AADSTS70043"), or ""."""
    found = _ENTRA_CODE_RE.search(text)
    return found.group(0) if found else ""


def credential_parts(text: str) -> dict[str, str] | None:
    """What each credential said, by name, from DefaultAzureCredential's failure text
    (`<tab>AzureCliCredential: <message>`, the message running on over the following
    lines); None when the text is not such a list (one credential's own message)."""
    parts: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        started = _CREDENTIAL_LINE_RE.match(line)
        if started:
            current = parts.setdefault(started.group(1), [])
            current.append(started.group(2))
        elif _LIST_EDGE_RE.match(line.strip()):
            current = None
        elif current is not None:
            current.append(line)
    if not parts:
        return None
    return {name: "\n".join(lines).strip() for name, lines in parts.items()}


def azure_cli_part(text: str) -> str:
    """What the Azure CLI said: AzureCliCredential's entry in DefaultAzureCredential's
    list ("" when the list has none), or the whole text when it is not such a list."""
    parts = credential_parts(text)
    return text if parts is None else parts.get("AzureCliCredential", "")


def quiet_azure_identity() -> None:
    """azure-identity logs every failed credential, with tracebacks, as WARNING on stderr;
    sqlsc reports the failure itself (see token_reason)."""
    import logging

    logging.getLogger("azure.identity").setLevel(logging.ERROR)


REASON_LIMIT = 600
_AZ_NOISE_RE = re.compile(
    r"The command failed with an unexpected error|Interactive authentication is needed"
    r"|To re-authenticate, please run|az (?:login|logout)\b"
)


def token_reason(exc: Exception) -> str:
    """The useful part of an azure-identity failure: DefaultAzureCredential's message lists
    every credential it tried, with tracebacks, which buries the one reason that matters
    (usually the Azure CLI's ERROR line: no login, expired login, unknown tenant). Kept: the
    first line and what the Azure CLI said, with its Entra code and the trace and correlation
    ids support asks for. When the Azure CLI gave no code, a credential that did is kept too."""
    text = str(exc)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return type(exc).__name__
    parts = credential_parts(text)
    if parts is None:
        return sanitize(_az_lines(text), REASON_LIMIT)
    head = _clean(lines[0])
    cli = _clean(_az_lines(parts.get("AzureCliCredential", "")))
    said = f"Azure CLI: {cli}" if cli else ""
    if not entra_code(cli):
        other = next((f"{name}: {part}" for name, part in parts.items() if entra_code(part)), "")
        said = " ".join(filter(None, [said, _clean(_az_lines(other))]))
    if not said:
        return _cap(head, REASON_LIMIT)
    whole = f"{head} {said}"
    # The first line says nothing a reader can act on; it goes first when room is short.
    return whole if len(whole) <= REASON_LIMIT else _cap(said, REASON_LIMIT)


def _az_lines(text: str) -> str:
    """az's stderr without its `ERROR:` prefixes, the line that only announces a traceback,
    and its own advice to run `az login ...` (sqlsc's message says what to run)."""
    kept = []
    for line in text.splitlines():
        bare = line.strip()
        shown = bare[len("ERROR:") :].strip() if bare.startswith("ERROR:") else line
        if shown.strip() and not _AZ_NOISE_RE.match(shown.strip()):
            kept.append(shown)
    return "\n".join(kept)


_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_SECRET_FIELD_RE = re.compile(
    r"""\b((?:access|refresh|id)[_-]?token|client[_-]?secret)(["']?\s*[:=]\s*["']?)([^\s"',;&}]+)""", re.IGNORECASE
)
_QUOTED_PATH_RE = re.compile(r"""(["'])(?:[A-Za-z]:[\\/]|\\\\|/)[^"'\n]*\1""")
_WINDOWS_PATH_RE = re.compile(r"""(?:\b[A-Za-z]:\\|\\\\)[^\s"'<>|]+""")
_POSIX_PATH_RE = re.compile(r"(?<![\w:/.\]-])~?/(?:[\w.@+~-]+/)+[\w.@+~-]*")
_SUPPORT_ID_RE = re.compile(r"\b(?:Trace|Correlation) ID:\s*[0-9A-Fa-f-]{8,}")
REMOVED = "[removed]"


def scrub_secrets(text: str) -> str:
    """The text without anything that looks like a credential: a JWT (three dot-separated
    base64url parts starting `eyJ`), `Bearer <token>`, and the value after access_token,
    refresh_token, id_token or client_secret. Every message sqlsc reports goes through this."""
    text = _JWT_RE.sub(REMOVED, text)
    text = _BEARER_RE.sub(f"Bearer {REMOVED}", text)
    return _SECRET_FIELD_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REMOVED}", text)


def sanitize(text: str, limit: int = REASON_LIMIT) -> str:
    """azure-identity's or az's failure text as one line that is safe and short enough to
    show: no credentials (scrub_secrets), no Python tracebacks, no file paths (they name
    the user's profile folder), at most `limit` characters. The Entra error code and
    reason are kept, and Microsoft's trace and correlation ids survive the cut."""
    return _cap(_clean(text), limit)


def _clean(text: str) -> str:
    kept: list[str] = []
    in_traceback = False
    for line in text.splitlines():
        if line.strip().startswith("Traceback (most recent call last)"):
            in_traceback = True
            continue
        if in_traceback:
            if line[:1] in (" ", "\t") and not _CREDENTIAL_LINE_RE.match(line):
                continue  # a frame, or the source line under it
            in_traceback = False
        if line.strip():
            kept.append(line.strip())
    one_line = scrub_secrets(" ".join(kept))
    one_line = _QUOTED_PATH_RE.sub('"[path]"', one_line)
    one_line = _WINDOWS_PATH_RE.sub("[path]", one_line)
    return _POSIX_PATH_RE.sub("[path]", one_line)


def _cap(one_line: str, limit: int) -> str:
    if len(one_line) <= limit:
        return one_line
    ids = " ".join(m.group(0) for m in _SUPPORT_ID_RE.finditer(one_line) if m.end() > limit - 3)
    tail = f" {ids}" if ids else ""
    return one_line[: max(0, limit - 3 - len(tail))].rstrip() + "..." + tail


# --- sqlsc sign-in ---------------------------------------------------------------------------

ENTRA_AUTH = ("entra", "entra-interactive")
DEFAULT_SIGN_IN_TIMEOUT = 300
_TENANT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")
_AZ_NAMES_WINDOWS = ("az.cmd", "az.exe", "az.bat", "az")
_AZ_NAMES = ("az",)
# How az (MSAL, or the Windows account broker) words a prompt the user closed or declined.
_CANCELLED_RE = re.compile(
    r"user\s*cancel+ed|cancel+ed by (?:the )?user|Status_UserCanceled|user_cancel|authentication_cancel+ed"
    r"|operation was cancel+ed|access_denied.*cancel|error_subcode.*cancel",
    re.IGNORECASE | re.DOTALL,
)


def sign_in(target: Target, *, timeout: int = DEFAULT_SIGN_IN_TIMEOUT, work_folders: Iterable[str] = ()) -> float:
    """Signs in to Azure for this target and proves it worked; returns when the token expires
    (seconds since the epoch). Raises ConnectError (sign_in_required, sign_in_cancelled,
    azure_cli_unavailable, or connect for a sign-in a policy blocks) or ConfigError.

    `az login` runs for the target's tenant and the Azure SQL audience. Its exit code proves
    nothing (a cached account is enough for it to exit 0), so the token cache of this run
    is emptied and a token is taken exactly the way open_connection takes one. Only that
    counts. Nothing is written by sqlsc, no database is opened, and the token goes nowhere:
    not returned, not printed, not logged. `az logout` and `az account clear` are never run."""
    if target.auth not in ENTRA_AUTH:
        raise ConfigError(
            f"Target '{target.name}' uses `auth: {target.auth}`, which does not sign in to Azure, so "
            f"`sqlsc sign-in` has nothing to do for it. It is for targets with `auth: entra`."
        )
    if target.tenant_id and not _TENANT_RE.fullmatch(target.tenant_id):
        raise ConfigError(
            f"Target '{target.name}' has tenant_id '{target.tenant_id}', which is not a tenant id or domain name."
        )
    az = find_az(skip=work_folders)
    if az is None:
        inside = find_az(skip=work_folders, only_skipped=True)
        found = (
            f" (There is one at {inside}, inside the working folder, and sqlsc never runs a program from "
            "there. Run sqlsc from the repo's own folder if that is the installed Azure CLI.)"
            if inside
            else ""
        )
        raise ConnectError(
            f"Could not sign in for '{target.name}': {INSTALL_AZURE_CLI}{found}",
            kind=AZURE_CLI_UNAVAILABLE,
            target=target.name,
        )
    try:
        exit_code, stderr = run_az(az_login_args(az, target.tenant_id), timeout)
    except subprocess.TimeoutExpired as exc:
        raise ConnectError(
            f"Sign-in for '{target.name}' was not completed within {timeout} seconds, so it was stopped. "
            "Nothing was changed. Run it again when you can finish the prompt (--timeout allows longer).",
            kind=SIGN_IN_CANCELLED,
            code="timeout",
            target=target.name,
        ) from exc
    except KeyboardInterrupt as exc:
        raise ConnectError(
            f"Sign-in for '{target.name}' was cancelled. Nothing was changed.",
            kind=SIGN_IN_CANCELLED,
            target=target.name,
        ) from exc
    except OSError as exc:
        raise ConnectError(
            f"Could not sign in for '{target.name}': the Azure CLI at {az} could not be started ({exc}).",
            kind=AZURE_CLI_UNAVAILABLE,
            target=target.name,
        ) from exc
    if exit_code != 0:
        raise az_login_error(target, stderr)
    _tokens.clear()  # a token cached earlier in this run would prove nothing about this sign-in
    try:
        entra_token(target)
    except ConnectError as exc:
        blocked = exc.code in ENTRA_CODES and not ENTRA_CODES[exc.code][0]
        raise ConnectError(
            f"`az login` finished, but a token for Azure SQL still could not be acquired for '{target.name}', "
            f"so the sign-in is not complete. {exc}",
            kind="connect" if blocked else SIGN_IN_REQUIRED,
            code=exc.code,
            action="" if blocked else "sign_in",
            target=target.name,
        ) from exc
    return float(_tokens[target.tenant_id].expires_on)


def az_login_args(az: str, tenant_id: str) -> list[str]:
    args = [az, "login", "--scope", SIGN_IN_SCOPE, "--allow-no-subscriptions"]
    if tenant_id:
        args += ["--tenant", tenant_id]
    return args


def az_login_error(target: Target, stderr: str) -> ConnectError:
    """The ConnectError for an `az login` that exited non-zero, from the `ERROR:` lines of
    its stderr alone: the rest (and all of stdout) can name the account."""
    errors = "\n".join(line.strip() for line in stderr.splitlines() if line.strip().startswith("ERROR:"))
    said = sanitize(_az_lines(errors), REASON_LIMIT)
    details = f" Azure CLI: {said}" if said else ""
    if _CANCELLED_RE.search(errors):
        return ConnectError(
            f"Sign-in for '{target.name}' was cancelled. Nothing was changed.{details}",
            kind=SIGN_IN_CANCELLED,
            target=target.name,
        )
    code = entra_code(errors)
    sign_in_fixes, meaning = ENTRA_CODES.get(code, (True, ""))
    if not sign_in_fixes:
        return ConnectError(
            f"Could not sign in for '{target.name}': {meaning} ({code}). Signing in again will not fix this.{details}",
            code=code,
            target=target.name,
        )
    why = f" ({code}: {meaning})" if meaning else ""
    return ConnectError(
        f"Sign-in for '{target.name}' did not succeed{why}; `az login` reported a failure.{details}",
        kind=SIGN_IN_REQUIRED,
        code=code,
        action="sign_in",
        target=target.name,
    )


def find_az(
    path: str | None = None,
    *,
    skip: Iterable[str] = (),
    windows: bool | None = None,
    only_skipped: bool = False,
) -> str | None:
    """Where the Azure CLI is, or None: the first of az.cmd, az.exe, az.bat, az (just `az`
    off Windows) that is a file in a PATH folder, taking the folders in order.

    A work repo's copy must never run in place of the real program, and on Windows
    shutil.which looks in the current folder before PATH, so this walks PATH itself and
    leaves out an entry that is empty, relative, or inside the current folder or any
    folder in `skip` (the repo). `only_skipped` turns that around, to explain a miss."""
    windows = os.name == "nt" if windows is None else windows
    names = _AZ_NAMES_WINDOWS if windows else _AZ_NAMES
    work = [_real(folder) for folder in (os.getcwd(), *skip)]
    for entry in (os.environ.get("PATH", "") if path is None else path).split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry):
            continue
        if any(_inside(_real(entry), folder) for folder in work) != only_skipped:
            continue
        for name in names:
            candidate = os.path.join(entry, name)
            if os.path.isfile(candidate):
                return candidate
    return None


def _real(folder: str) -> str:
    return os.path.normcase(os.path.realpath(folder))


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def run_az(args: list[str], timeout: int) -> tuple[int, str]:
    """Runs az to the end and returns (exit code, stderr). stdout is read and dropped: it
    lists the signed-in account. az gets no stdin, and a session (a process group on
    Windows) of its own, so that a timeout, Ctrl-C or SIGTERM here ends az and whatever it
    started before the exception goes on (TimeoutExpired, KeyboardInterrupt)."""
    options: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "cwd": _safe_folder(),
        "env": {**os.environ, "AZURE_CORE_NO_COLOR": "true"},
    }
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    with _stop_on_terminate():
        process = subprocess.Popen(args, **options)
        try:
            _, stderr = process.communicate(timeout=timeout)
        except BaseException:
            kill_tree(process)
            raise
    return process.returncode, (stderr or b"").decode("utf-8", errors="replace")


def kill_tree(process: Any, *, windows: bool | None = None) -> None:
    """Ends az and everything it started: on Windows az.cmd is cmd.exe running python.exe,
    and killing only the first would leave a sign-in prompt behind with nobody to answer to."""
    windows = os.name == "nt" if windows is None else windows
    if process.poll() is not None:
        return
    try:
        if windows:
            subprocess.run(
                [_taskkill(), "/T", "/F", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        else:
            # start_new_session made az the leader of its own group, so its pid names the group.
            os.killpg(process.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
        process.communicate(timeout=10)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass


def _taskkill() -> str:
    return os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "taskkill.exe")


def _safe_folder() -> str | None:
    """Where az runs: never the work repo, where a batch file would find a planted program first."""
    for folder in (os.environ.get("SystemRoot", "") if os.name == "nt" else "/", os.path.expanduser("~")):
        if folder and os.path.isdir(folder):
            return folder
    return None


@contextlib.contextmanager
def _stop_on_terminate() -> Iterator[None]:
    """SIGTERM (and Ctrl-Break on Windows) is a KeyboardInterrupt while az runs, so that
    being stopped from outside cleans up the same way Ctrl-C does."""

    def stop(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    previous: dict[int, Any] = {}
    for name in ("SIGTERM", "SIGBREAK"):
        number = getattr(signal, name, None)
        if number is None:
            continue
        try:
            previous[number] = signal.signal(number, stop)
        except (ValueError, OSError):  # not the main thread: the default handling stays
            pass
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def pack_token(token: str) -> bytes:
    encoded = token.encode("utf-16-le")
    return struct.pack("<I", len(encoded)) + encoded


def _escape(value: str) -> str:
    return value.replace("}", "}}")


_ACCESS_DENIED_RE = re.compile(r"Login failed for user|Cannot open database|\b(?:18456|4060)\b")
_NOT_ACCESS_RE = re.compile(r"\b(?:40615|40613)\b")  # the server's firewall; the database is unavailable


def driver_error(target: Target, exc: Exception) -> ConnectError:
    """The ConnectError for a connect the driver refused. With `auth: entra` the token was
    already in hand, so a refused login or database is about access, not about signing in:
    `database_access_denied`, which a caller must not answer with another sign-in."""
    text = scrub_secrets(str(exc))
    if target.auth == "entra" and _ACCESS_DENIED_RE.search(text) and not _NOT_ACCESS_RE.search(text):
        return ConnectError(
            f"Could not connect to {target.label} '{target.name}' ({target.server}): you are signed in to Azure, "
            f"but this account cannot open the database '{target.database}' (it has no access, or the database "
            f"name is wrong). Ask the database's owner for access; signing in again will not help. "
            f"Driver said: {text}",
            kind=DATABASE_ACCESS_DENIED,
            target=target.name,
        )
    message = _explain(target, exc)
    if target.auth == "entra-interactive" and _NO_PROMPT_RE.search(text):
        message = f"{message} {NEEDS_A_PERSON}"
    return ConnectError(message, target=target.name)


# How ODBC Driver 18 words an `ActiveDirectoryInteractive` login that did not happen: SQLSTATE
# FA004, "Failed to authenticate the user '...' in Entra ID (Authentication option is
# 'ActiveDirectoryInteractive')", Windows error 0x534. The usual reason is that nobody could
# answer the driver's sign-in prompt, because sqlsc was started by a program with no window.
# (An empty `UID` is not the reason: for this method the driver takes it only as a hint.)
_NO_PROMPT_RE = re.compile(r"\bFA004\b|Failed to authenticate the user|\b0x534\b", re.IGNORECASE)
NEEDS_A_PERSON = (
    "`auth: entra-interactive` needs a person at a sign-in prompt; when sqlsc runs in the background "
    "(for example under the SSMS add-in), use `auth: entra` and `sqlsc sign-in`."
)


def _explain(target: Target, exc: Exception) -> str:
    text = str(exc)
    if "Login failed" in text or "18456" in text:
        hint = "the server rejected the sign-in; check the user, password or Entra account"
    elif "certificate" in text.lower():
        hint = (
            "the server's certificate is not trusted; for a local dev server set "
            f"`trust_server_certificate: true` under targets.{target.name}"
        )
    elif "timeout" in text.lower() or "TCP Provider" in text:
        hint = "the server did not answer; check the server name, firewall and VPN"
    elif "Cannot open database" in text or "4060" in text:
        hint = f"the database '{target.database}' does not exist or you cannot open it"
    else:
        hint = "see the driver message"
    return f"Could not connect to {target.label} '{target.name}' ({target.server}): {hint}. Driver said: {text}"


__all__ = ["ConnectError", "ConfigError", "open_connection", "connection_string", "pick_driver", "pack_token"]
