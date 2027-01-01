"""Object checkout and check-in: a small shared lock table.

The table lives in a database the whole team can reach, `sqlsc.ObjectLock`:
by default the database being worked on (the shared-dev-database setup), or
the target `locks.target` names in sqlsc.yml (one small Azure SQL database
for teams where everyone has their own dev database, or for a Lakehouse,
which cannot hold the table).

Rows are scoped by repo, so one lock database can serve many repos. A lock
records who holds it (their git e-mail, or `--as`) and the database login
that took it, which the optional edit guard compares against.

SchemaName, ObjectName and LockedBy are nvarchar on SQL Server, Azure SQL and a
Fabric SQL database. A varchar column there is stored in the database collation's
code page, so under a Latin1 collation a name such as 売上 is saved as ??, the
lock cannot be released, and the edit guard never matches. A Fabric Warehouse has
no nvarchar columns; its varchar is UTF-8, which has those characters. See
name_column_type(). The other columns are varchar and datetime2, which every
target accepts.

ensure() creates a missing table with those types. When the table is already
there it converts any of those columns that should be nvarchar and are still
varchar, once, inside a transaction. A name already stored as ?? cannot be
recovered. Without ALTER permission the table is left unchanged and a warning is
recorded.
"""

from __future__ import annotations

import getpass
import re
import subprocess
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Target
from .objects import ObjectKey

SCHEMA = "sqlsc"
TABLE = "sqlsc.ObjectLock"

# Identifiers and the person who holds the lock. Lengths match the varchar columns
# this table used to have (sysname is nvarchar(128); LockedBy was varchar(256)).
NAME_COLUMNS: tuple[tuple[str, int], ...] = (
    ("SchemaName", 128),
    ("ObjectName", 128),
    ("LockedBy", 256),
)
_NAME_COLUMN_LENGTH = dict(NAME_COLUMNS)

# Shown once per ensure() when this login cannot change the table. Lock commands
# keep working; only the nvarchar conversion is skipped.
NVARCHAR_PERMISSION_WARNING = (
    "Could not convert sqlsc.ObjectLock's name columns from varchar to nvarchar because "
    "ALTER permission was denied. The table was left unchanged. Non-ASCII names can be "
    "stored as '?' and then cannot be released, and the edit guard will not match them. "
    "Ask someone with ALTER rights to run `sqlsc checkout` once. ASCII names still work."
)
# Also shown when this login cannot tell whether there is a trigger to update.
TRIGGER_PERMISSION_WARNING = (
    "Could not read or update the sqlsc_guard trigger with this login's permissions. If the edit "
    "guard is installed it may still use varchar, and then shows '?' for the non-ASCII characters in "
    "the name of whoever holds a checkout. To update it, ask someone allowed to create a database "
    "trigger to run `sqlsc guard install`."
)


def name_column_type(*, transactional: bool) -> str:
    """The type of the lock table's name columns, and of the edit guard's @owner variable.

    The one place that decides it. `transactional` is what a LockStore is told about its
    target: true for TRANSACTIONAL_KINDS (SQL Server, Azure SQL, Fabric SQL database),
    false for a Fabric Warehouse, the only other kind that can hold the table. A Warehouse
    refuses nvarchar columns; its collations are UTF-8, so varchar has every character
    (there the length counts bytes, not characters).
    """
    return "nvarchar" if transactional else "varchar"


CREATE_SCHEMA = "IF SCHEMA_ID(N'sqlsc') IS NULL EXEC (N'CREATE SCHEMA sqlsc')"


def create_table_sql(*, transactional: bool) -> str:
    name_type = name_column_type(transactional=transactional)
    return f"""
IF OBJECT_ID(N'sqlsc.ObjectLock') IS NULL
CREATE TABLE sqlsc.ObjectLock
(
      Repo varchar(400) NOT NULL
     ,ObjectType varchar(20) NOT NULL
     ,SchemaName {name_type}(128) NOT NULL
     ,ObjectName {name_type}(128) NOT NULL
     ,LockedBy {name_type}(256) NOT NULL
     ,LoginName varchar(256) NOT NULL
     ,LockedAt datetime2(0) NOT NULL
     ,Note varchar(400) NULL
)
"""


CREATE_TABLE = create_table_sql(transactional=True)
GATE_EXISTS = "SELECT CASE WHEN OBJECT_ID(N'sqlsc.LockGate') IS NULL THEN 0 ELSE 1 END"
KEY_COUNT = (
    "SELECT COUNT(*) FROM sqlsc.ObjectLock WHERE Repo = ? AND ObjectType = ? AND SchemaName = ? AND ObjectName = ?"
)
GATE_READ = "SELECT TurnNumber FROM sqlsc.LockGate"
GATE_UPDATE = "UPDATE sqlsc.LockGate SET TurnNumber = 1 - TurnNumber"
TABLE_EXISTS = "SELECT CASE WHEN OBJECT_ID(N'sqlsc.ObjectLock') IS NULL THEN 0 ELSE 1 END"
LIST = (
    "SELECT Repo, ObjectType, SchemaName, ObjectName, LockedBy, LoginName, LockedAt, Note "
    "FROM sqlsc.ObjectLock WHERE (? IS NULL OR Repo = ?) ORDER BY SchemaName, ObjectName"
)


class LockError(Exception):
    """The lock table cannot be reached or created; the message says what to do."""


@dataclass(frozen=True)
class Lock:
    repo: str
    key: ObjectKey
    locked_by: str
    login: str
    locked_at: datetime
    note: str | None

    def to_json(self) -> dict[str, Any]:
        return {
            "object": self.key.display,
            "type": self.key.type,
            "schema": self.key.schema,
            "name": self.key.name,
            "locked_by": self.locked_by,
            "locked_at": self.locked_at.replace(tzinfo=timezone.utc).isoformat(),
            "note": self.note,
            "repo": self.repo,
        }


def unique_checkouts(rows: Sequence[Lock]) -> dict[ObjectKey, Lock]:
    """One repo only. Never pick a winner by row order, even for identical owners."""
    held: dict[ObjectKey, Lock] = {}
    for lock in rows:
        if lock.key in held:
            raise LockError(
                f"Duplicate checkouts for {lock.key.display}. Reconcile sqlsc.ObjectLock before continuing."
            )
        held[lock.key] = lock
    return held


class LockStore:
    def __init__(self, conn: Any, *, transactional: bool) -> None:
        self.conn = conn
        self.transactional = transactional
        self.warnings: list[str] = []

    # --- reading -----------------------------------------------------------------------

    def exists(self) -> bool:
        return bool(self.conn.cursor().execute(TABLE_EXISTS).fetchone()[0])

    def list(self, repo: str | None = None) -> list[Lock]:
        if not self.exists():
            return []
        rows = self.conn.cursor().execute(LIST, repo, repo).fetchall()
        return [
            Lock(r[0], ObjectKey(r[1], "" if r[1] == "schema" else r[2], r[3]), r[4], r[5], r[6], r[7]) for r in rows
        ]

    def login(self) -> str:
        return self.conn.cursor().execute("SELECT SUSER_SNAME()").fetchone()[0] or ""

    # --- writing -----------------------------------------------------------------------

    def ensure(self) -> bool:
        """Creates the schema and table when missing. Returns True when it created them.

        A Fabric Warehouse table is right as it was created, and is left alone.
        Elsewhere an existing table is upgraded in place: SchemaName, ObjectName and LockedBy
        that are still varchar become nvarchar of the same length and nullability,
        inside one transaction, and the edit guard is rewritten when its @owner
        variable is still varchar. A second call does nothing. Characters already
        stored as '?' are not recoverable. Without ALTER permission the table is
        left as it is and `warnings` says so, as it does when the guard could not be
        read or rewritten.
        """
        if not self.exists():
            self._create()
            return True
        if name_column_type(transactional=self.transactional) == "nvarchar":
            self._migrate_name_columns()
        return False

    def _create(self) -> None:
        cur = self.conn.cursor()
        try:
            cur.execute(CREATE_SCHEMA)
            cur.execute(create_table_sql(transactional=self.transactional))
        except Exception as exc:  # pyodbc.Error
            raise LockError(
                f"Could not create the lock table sqlsc.ObjectLock: {exc}. Ask someone with CREATE TABLE "
                "rights to run `sqlsc checkout` once, or point `locks: target:` in sqlsc.yml at another database."
            ) from exc

    def _migrate_name_columns(self) -> None:
        try:
            statements, guard = self._name_migration_statements()
        except Exception as exc:  # pyodbc.Error, or LockError for an index we cannot rebuild
            if is_permission_error(exc):
                self.warnings.append(NVARCHAR_PERMISSION_WARNING)
                return
            raise
        trigger = [statement for statement in statements if _is_trigger_batch(statement)]
        table = [statement for statement in statements if statement not in trigger]
        # The table change is one transaction. A permission failure rolls it back and
        # leaves the trigger alone, so lock commands keep the behavior they have today.
        if table:
            try:
                self._execute_table_migration(table)
            except Exception as exc:
                if is_permission_error(exc):
                    self.warnings.append(NVARCHAR_PERMISSION_WARNING)
                    return
                raise
        # A guard this login cannot see looks like no guard. Only the run that converts the
        # columns can leave an old one behind, so later runs do not repeat a guess.
        if guard.unreadable and (table or guard.installed):
            self.warnings.append(TRIGGER_PERMISSION_WARNING)
        for statement in trigger:
            try:
                self.conn.cursor().execute(statement)
            except Exception as exc:
                if is_permission_error(exc):
                    self.warnings.append(TRIGGER_PERMISSION_WARNING)
                    return
                raise

    def _name_migration_statements(self) -> tuple[tuple[str, ...], GuardTrigger]:
        cur = self.conn.cursor()
        columns = [column_from_catalog(*row) for row in cur.execute(LOCK_COLUMNS_SQL).fetchall()]
        indexes = indexes_from_catalog(cur.execute(LOCK_INDEXES_SQL).fetchall())
        defaults = defaults_from_catalog(cur.execute(LOCK_DEFAULTS_SQL).fetchall())
        checks = checks_from_catalog(cur.execute(LOCK_CHECKS_SQL).fetchall())
        foreign_keys = foreign_keys_from_catalog(cur.execute(LOCK_FOREIGN_KEYS_SQL).fetchall())
        foreign_keys += inbound_foreign_keys_from_catalog(cur.execute(LOCK_INBOUND_FOREIGN_KEYS_SQL).fetchall())
        statistics = statistics_from_catalog(cur.execute(LOCK_STATISTICS_SQL).fetchall())
        guard = GuardTrigger(*cur.execute(LOCK_TRIGGER_SQL).fetchone())
        statements = migration_statements(
            columns,
            indexes=indexes,
            defaults=defaults,
            checks=checks,
            foreign_keys=foreign_keys,
            statistics=statistics,
            trigger_definition=guard.definition,
        )
        return statements, guard

    def _execute_table_migration(self, statements: Sequence[str]) -> None:
        """Drops, alters and recreates in one transaction; a failure rolls it back.

        The guard trigger is not included: CREATE TRIGGER has to be the first
        statement of its own batch, so the caller runs it after this commits.
        """
        self._begin()
        try:
            cur = self.conn.cursor()
            for statement in statements:
                cur.execute(statement)
            self._commit()
        except Exception:
            try:
                self._rollback()
            except Exception:
                pass
            raise

    def acquire(
        self, keys: list[ObjectKey], *, repo: str, who: str, note: str | None
    ) -> tuple[list[ObjectKey], list[Lock]]:
        """Locks every key that is free or already ours. Returns (locked, held by someone else)."""
        login = self.login()
        now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
        granted: list[ObjectKey] = []
        conflicts: list[Lock] = []
        with self._write_transaction():
            held = {lock.key: lock for lock in self._locked_for_update(repo)}
            cur = self.conn.cursor()
            for key in dict.fromkeys(keys):
                current = held.get(key)
                if current is not None and not owns(current.locked_by, who):
                    conflicts.append(current)
                    continue
                self._check_key_count(repo, key, expected=int(current is not None))
                if current is None:
                    cur.execute(
                        "INSERT INTO sqlsc.ObjectLock (Repo, ObjectType, SchemaName, ObjectName, LockedBy, LoginName,"
                        " LockedAt, Note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        repo,
                        key.type,
                        key.schema,
                        key.name,
                        who,
                        login,
                        now,
                        note,
                    )
                granted.append(key)
        return granted, conflicts

    def release(
        self, keys: list[ObjectKey] | None, *, repo: str, who: str, force: bool = False
    ) -> tuple[list[ObjectKey], list[Lock]]:
        """Releases our locks on keys (all of ours when keys is None). Others' locks need force."""
        released: list[ObjectKey] = []
        refused: list[Lock] = []
        if not self.exists():
            return released, refused
        with self._write_transaction():
            cur = self.conn.cursor()
            for lock in self._locked_for_update(repo):
                if keys is not None and lock.key not in keys:
                    continue
                mine = owns(lock.locked_by, who)
                if keys is None and not mine:
                    continue
                if not mine and not force:
                    refused.append(lock)
                    continue
                self._check_key_count(repo, lock.key, expected=1)
                cur.execute(
                    "DELETE FROM sqlsc.ObjectLock WHERE Repo = ? AND ObjectType = ? AND SchemaName = ? "
                    "AND ObjectName = ?",
                    repo,
                    lock.key.type,
                    lock.key.schema,
                    lock.key.name,
                )
                released.append(lock.key)
        return released, refused

    def _check_key_count(self, repo: str, key: ObjectKey, *, expected: int) -> None:
        # A case-insensitive Warehouse may match more rows than Python (Foo/foo).
        # Use the DELETE predicate before inserting a new spelling or deleting.
        if not self.transactional:
            count = self.conn.cursor().execute(KEY_COUNT, repo, key.type, key.schema, key.name).fetchone()[0]
            if count != expected:
                raise LockError(f"Ambiguous Warehouse checkout for {key.display}. Check spelling and `sqlsc locks`.")

    def _ensure_gate(self) -> None:
        # Bootstrap outside the checkout transaction. A racing creator can fail
        # and retry, but must never continue with an empty gate.
        cur = self.conn.cursor()
        if not cur.execute(GATE_EXISTS).fetchone()[0]:
            cur.execute("CREATE TABLE sqlsc.LockGate (TurnNumber int NOT NULL)")
            cur.execute("INSERT INTO sqlsc.LockGate (TurnNumber) VALUES (0)")

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        # Both paths use transactions. Warehouse snapshots don't protect gaps:
        # make even two first inserts update the same existing row so only one
        # overlapping snapshot can commit. Never choose a winner by client time.
        if not self.transactional:
            self._ensure_gate()
        self._begin()
        try:
            if not self.transactional:
                cur = self.conn.cursor()
                rows = cur.execute(GATE_READ).fetchall()
                if len(rows) != 1 or rows[0][0] not in (0, 1):
                    raise LockError("Expected one row (0 or 1) in sqlsc.LockGate. Check its setup and retry.")
                cur.execute(GATE_UPDATE)
            yield
            self._commit()
        except Exception as exc:
            # The driver may already have aborted the transaction. A secondary
            # rollback failure must not hide the original conflict; the session
            # closes this connection rather than reusing an uncertain transaction.
            with suppress(Exception):
                self._rollback()
            if not self.transactional and re.search(r"\((24556|24706)\)", str(exc)):
                raise LockError(
                    "Concurrent Warehouse lock change. Check `sqlsc locks` and retry only the lock operation."
                ) from exc
            raise

    def _locked_for_update(self, repo: str) -> list[Lock]:
        # On SQL Server the hints hold the rows (and the gaps) until commit, so two
        # people checking out the same object at once cannot both win.
        hint = " WITH (UPDLOCK, HOLDLOCK)" if self.transactional else ""
        rows = (
            self.conn.cursor()
            .execute(
                "SELECT Repo, ObjectType, SchemaName, ObjectName, LockedBy, LoginName, LockedAt, Note "
                f"FROM sqlsc.ObjectLock{hint} WHERE Repo = ?",
                repo,
            )
            .fetchall()
        )
        held = [
            Lock(r[0], ObjectKey(r[1], "" if r[1] == "schema" else r[2], r[3]), r[4], r[5], r[6], r[7]) for r in rows
        ]

        if not self.transactional:
            unique_checkouts(held)
        return held

    def _begin(self) -> None:
        self.conn.autocommit = False

    def _commit(self) -> None:
        self.conn.commit()
        self.conn.autocommit = True

    def _rollback(self) -> None:
        self.conn.rollback()
        self.conn.autocommit = True


# --- which database holds the locks, and what a name refers to -------------------------------

# Kinds that run the lock table's read-and-insert in one locked transaction, and
# that can carry the database-level edit guard trigger. They also have nvarchar columns:
# a new kind here, or a new kind that holds tables, needs a look at name_column_type().
TRANSACTIONAL_KINDS = ("sql_server", "azure_sql", "fabric_sql_database")
GUARD_KINDS = TRANSACTIONAL_KINDS


def check_lock_target(target: Target, *, configured: bool) -> None:
    if target.caps["tables"]:
        return
    where = f"The locks target '{target.name}'" if configured else f"'{target.name}' is a {target.label} and"
    raise LockError(
        f"{where} cannot hold the lock table. Add `locks: target: <name>` to sqlsc.yml naming an Azure SQL, "
        "SQL Server or Fabric Warehouse target the whole team can reach."
    )


_LOOKUP_TYPES = {
    "U": "table",
    "V": "view",
    "P": "procedure",
    "FN": "function",
    "IF": "function",
    "TF": "function",
    "TR": "trigger",
}
LOOKUP_OBJECT = (
    "SELECT RTRIM(o.type), SCHEMA_NAME(o.schema_id), o.name FROM sys.objects AS o WHERE o.object_id = OBJECT_ID(?)"
)
LOOKUP_SCHEMA = "SELECT name FROM sys.schemas WHERE name = ?"
LOOKUP_ANY_SCHEMA = (
    "SELECT RTRIM(o.type), SCHEMA_NAME(o.schema_id), o.name FROM sys.objects AS o "
    "WHERE o.name = ? AND o.is_ms_shipped = 0 AND o.type IN ('U', 'V', 'P', 'FN', 'IF', 'TF', 'TR')"
)


def lookup(conn: Any, name: str) -> ObjectKey | None:
    """What a user's name (`dbo.Foo`, `[dbo].[Foo]`, `Foo`, `sales`) means in a live database."""
    row = conn.cursor().execute(LOOKUP_OBJECT, name).fetchone()
    if row is not None and row[0] in _LOOKUP_TYPES:
        return ObjectKey(_LOOKUP_TYPES[row[0]], row[1], row[2])
    bare = name.replace("[", "").replace("]", "").strip()
    if "." not in bare:
        # A bare name means that object in any schema, as everywhere else in sqlsc, when only one has it.
        found = conn.cursor().execute(LOOKUP_ANY_SCHEMA, bare).fetchall()
        if len(found) == 1 and found[0][0] in _LOOKUP_TYPES:
            return ObjectKey(_LOOKUP_TYPES[found[0][0]], found[0][1], found[0][2])
        row = conn.cursor().execute(LOOKUP_SCHEMA, bare).fetchone()
        if row is not None:
            return ObjectKey("schema", "", row[0])
    return None


def key_from_name(object_type: str, name: str) -> ObjectKey:
    """A key for an object that does not exist yet (`checkout --type view sales.vNew`)."""
    bare = name.replace("[", "").replace("]", "").strip()
    if object_type == "schema":
        return ObjectKey("schema", "", bare)
    schema, _, rest = bare.rpartition(".")
    return ObjectKey(object_type, schema or "dbo", rest)


# --- who and which repo -------------------------------------------------------------------


def owns(holder: str, who: str) -> bool:
    """Whether a checkout held by `holder` is `who`'s to check in or release.

    An agent working for someone checks out as `<agent>:<their name>` (coop-agent runs
    `--as coop-agent:ada@example.com`), so its checkouts belong to that person too: they
    review the agent's change and check it in. It does not work the other way round: the
    agent's own name has a colon, so it never takes over the person's checkouts.
    """
    h, w = holder.strip().lower(), who.strip().lower()
    return h == w or (":" not in w and h.endswith(":" + w))


def on_behalf(holder: str, who: str) -> bool:
    """An agent's checkout taken for `who`, as opposed to `who`'s own."""
    return owns(holder, who) and holder.strip().lower() != who.strip().lower()


def current_user(root: Path, override: str | None = None) -> str:
    if override:
        return override.strip()
    for setting in ("user.email", "user.name"):
        value = _git_config(root, setting)
        if value:
            return value
    return getpass.getuser()


def repo_id(root: Path, configured: str | None = None) -> str:
    """The name locks are scoped by: sqlsc.yml's locks.repo, else the origin URL, else the folder."""
    if configured:
        return configured.strip()
    url = _git_config(root, "remote.origin.url")
    if url:
        return normalize_remote(url)
    return root.resolve().name


def normalize_remote(url: str) -> str:
    """One name for every way a clone can spell its origin, so checkouts made from one
    clone are seen from the others:

    - git@github.com:org/repo.git, ssh://git@github.com:22/org/repo and
      https://user@github.com/org/repo -> github.com/org/repo;
    - Azure DevOps over SSH (git@ssh.dev.azure.com:v3/org/project/repo) and the old
      org.visualstudio.com addresses -> dev.azure.com/org/project/_git/repo, the HTTPS name;
    - a folder (C:\\dev\\remote.git, C:/dev/remote, file:///c:/dev/remote) -> c:/dev/remote.
    """
    text = url.strip()
    if re.match(r"^file://", text, re.IGNORECASE):
        text = re.sub(r"^file://", "", text, flags=re.IGNORECASE)
        text = re.sub(r"^/(?=[A-Za-z]:)", "", text)
        return _folder_remote(text)
    if re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith(("/", "\\", ".")):
        return _folder_remote(text)
    scheme = re.match(r"^([a-z+]+)://", text, re.IGNORECASE)
    text = text[scheme.end() :] if scheme else text
    text = re.sub(r"^[^@/]+@", "", text)  # user or token
    if scheme:
        text = re.sub(r"^([^/:]+):\d+(?=/|$)", r"\1", text)  # a port
    elif re.match(r"^[^/]+:[^/]", text):  # scp form host:path
        text = text.replace(":", "/", 1)
    text = re.sub(r"\.git/?$", "", text.rstrip("/")).rstrip("/").lower()
    return _azure_devops(text)


def _folder_remote(path: str) -> str:
    text = path.replace("\\", "/")
    text = re.sub(r"(?<!^)/{2,}", "/", text)
    text = re.sub(r"\.git/?$", "", text.rstrip("/")).rstrip("/")
    return text.lower()


def _azure_devops(text: str) -> str:
    if m := re.match(r"^(?:ssh\.dev\.azure\.com|vs-ssh\.visualstudio\.com)/v3/([^/]+)/([^/]+)/([^/]+)$", text):
        return f"dev.azure.com/{m[1]}/{m[2]}/_git/{m[3]}"
    if m := re.match(r"^([^/.]+)\.visualstudio\.com/(?:defaultcollection/)?(.+)$", text):
        return f"dev.azure.com/{m[1]}/{m[2]}"
    if m := re.match(r"^dev\.azure\.com/([^/]+)/(?:defaultcollection/)?(.+)$", text):
        return f"dev.azure.com/{m[1]}/{m[2]}"
    return text


def _git_config(root: Path, key: str) -> str:
    try:
        done = subprocess.run(["git", "config", "--get", key], cwd=root, capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


# --- the edit guard -------------------------------------------------------------------------

GUARD_NAME = "sqlsc_guard"
# RENAME is sp_rename's event: it raises no ALTER_* event, and a rename would leave the
# lock row naming an object that no longer exists (#117). For an object its ObjectName is
# the old name, so the lookup below finds the checkout as for an ALTER. For a column,
# index or statistics rename ObjectName is that column, index or statistics and
# TargetObjectName is its table, so those read the table, as CREATE_INDEX does: renaming a
# column changes the table, and a column that shares a checked-out object's name is not
# that object. `guard install` is CREATE OR ALTER, so running it again brings an
# installed guard up to these events.
GUARD_EVENTS = (
    "ALTER_TABLE, DROP_TABLE, ALTER_VIEW, DROP_VIEW, ALTER_PROCEDURE, DROP_PROCEDURE, "
    "ALTER_FUNCTION, DROP_FUNCTION, ALTER_TRIGGER, DROP_TRIGGER, CREATE_INDEX, ALTER_INDEX, DROP_INDEX, RENAME"
)
GUARD_SQL = f"""CREATE OR ALTER TRIGGER {GUARD_NAME} ON DATABASE
FOR {GUARD_EVENTS}
AS
BEGIN
    SET NOCOUNT ON;
    IF OBJECT_ID(N'sqlsc.ObjectLock') IS NULL RETURN;
    DECLARE @event xml = EVENTDATA();
    DECLARE @type nvarchar(128) = @event.value('(/EVENT_INSTANCE/ObjectType)[1]', N'nvarchar(128)');
    DECLARE @schema nvarchar(128) = @event.value('(/EVENT_INSTANCE/SchemaName)[1]', N'nvarchar(128)');
    DECLARE @name nvarchar(128) = CASE WHEN @type IN (N'INDEX', N'COLUMN', N'STATISTICS')
        THEN @event.value('(/EVENT_INSTANCE/TargetObjectName)[1]', N'nvarchar(128)')
        ELSE @event.value('(/EVENT_INSTANCE/ObjectName)[1]', N'nvarchar(128)') END;
    DECLARE @owner {name_column_type(transactional=True)}(256), @since datetime2(0);
    SELECT TOP (1) @owner = LockedBy, @since = LockedAt
    FROM sqlsc.ObjectLock
    WHERE SchemaName = @schema AND ObjectName = @name AND LoginName <> ORIGINAL_LOGIN();
    IF @owner IS NOT NULL
    BEGIN
        DECLARE @message nvarchar(2048) = CONCAT(N'[', @schema, N'].[', @name, N'] is checked out by ', @owner,
            N' since ', CONVERT(nvarchar(20), @since, 120), N' UTC. Ask them to check it in first (sqlsc locks).');
        ROLLBACK;
        THROW 50001, @message, 1;
    END
END"""
GUARD_EXISTS = f"SELECT COUNT(*) FROM sys.triggers WHERE parent_class = 0 AND name = N'{GUARD_NAME}'"
GUARD_DROP = f"DROP TRIGGER IF EXISTS {GUARD_NAME} ON DATABASE"

# --- upgrading an existing varchar lock table -----------------------------------------------

_LOCK_TABLE = "[sqlsc].[ObjectLock]"
_OWNER_VARCHAR = re.compile(r"@owner\s+varchar\b", re.IGNORECASE)
_PERMISSION_NUMBERS = ("(229)", "(262)", "(300)", "(1088)", "(2104)", "(3701)", "(4902)", "(15151)")

LOCK_COLUMNS_SQL = """
SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.is_nullable
FROM sys.columns AS c
WHERE c.object_id = OBJECT_ID(N'sqlsc.ObjectLock')
ORDER BY c.column_id
"""
# Key columns before included columns, so the recreate list keeps key order.
LOCK_INDEXES_SQL = """
SELECT i.name, i.is_primary_key, i.is_unique, i.is_unique_constraint, i.type_desc, i.filter_definition,
       i.is_disabled, c.name, ic.is_descending_key, ic.is_included_column, kc.name
FROM sys.indexes AS i
JOIN sys.index_columns AS ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
JOIN sys.columns AS c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
LEFT JOIN sys.key_constraints AS kc ON kc.parent_object_id = i.object_id AND kc.unique_index_id = i.index_id
WHERE i.object_id = OBJECT_ID(N'sqlsc.ObjectLock') AND i.type > 0 AND i.is_hypothetical = 0 AND i.name IS NOT NULL
ORDER BY i.index_id, ic.is_included_column, ic.key_ordinal, ic.index_column_id
"""
LOCK_DEFAULTS_SQL = """
SELECT dc.name, c.name, dc.definition
FROM sys.default_constraints AS dc
JOIN sys.columns AS c ON c.object_id = dc.parent_object_id AND c.column_id = dc.parent_column_id
WHERE dc.parent_object_id = OBJECT_ID(N'sqlsc.ObjectLock')
ORDER BY dc.name
"""
LOCK_CHECKS_SQL = """
SELECT cc.name, cc.definition, cc.is_disabled, cc.is_not_trusted
FROM sys.check_constraints AS cc
WHERE cc.parent_object_id = OBJECT_ID(N'sqlsc.ObjectLock')
ORDER BY cc.name
"""
LOCK_FOREIGN_KEYS_SQL = """
SELECT fk.name, COL_NAME(fkc.parent_object_id, fkc.parent_column_id),
       OBJECT_SCHEMA_NAME(fk.referenced_object_id), OBJECT_NAME(fk.referenced_object_id),
       COL_NAME(fkc.referenced_object_id, fkc.referenced_column_id),
       fk.delete_referential_action_desc, fk.update_referential_action_desc, fk.is_disabled, fk.is_not_trusted
FROM sys.foreign_keys AS fk
JOIN sys.foreign_key_columns AS fkc ON fkc.constraint_object_id = fk.object_id
WHERE fk.parent_object_id = OBJECT_ID(N'sqlsc.ObjectLock')
ORDER BY fk.name, fkc.constraint_column_id
"""
# Foreign keys on other tables that reference this one. Dropping a primary key
# that covers a name column fails while any of these remain.
LOCK_INBOUND_FOREIGN_KEYS_SQL = """
SELECT fk.name, OBJECT_SCHEMA_NAME(fk.parent_object_id), OBJECT_NAME(fk.parent_object_id),
       COL_NAME(fkc.parent_object_id, fkc.parent_column_id),
       COL_NAME(fkc.referenced_object_id, fkc.referenced_column_id),
       fk.delete_referential_action_desc, fk.update_referential_action_desc, fk.is_disabled, fk.is_not_trusted
FROM sys.foreign_keys AS fk
JOIN sys.foreign_key_columns AS fkc ON fkc.constraint_object_id = fk.object_id
WHERE fk.referenced_object_id = OBJECT_ID(N'sqlsc.ObjectLock')
  AND fk.parent_object_id <> OBJECT_ID(N'sqlsc.ObjectLock')
ORDER BY fk.name, fkc.constraint_column_id
"""
LOCK_STATISTICS_SQL = """
SELECT s.name, c.name, s.filter_definition
FROM sys.stats AS s
JOIN sys.stats_columns AS sc ON sc.object_id = s.object_id AND sc.stats_id = s.stats_id
JOIN sys.columns AS c ON c.object_id = sc.object_id AND c.column_id = sc.column_id
WHERE s.object_id = OBJECT_ID(N'sqlsc.ObjectLock') AND s.user_created = 1
ORDER BY s.stats_id, sc.stats_column_id
"""
# Always one row. sys.triggers leaves out a database trigger this login may not see, so the
# last two columns tell "there is none" from "not shown": either right shows it.
LOCK_TRIGGER_SQL = """
SELECT (SELECT m.definition
        FROM sys.triggers AS t
        JOIN sys.sql_modules AS m ON m.object_id = t.object_id
        WHERE t.parent_class = 0 AND t.name = N'sqlsc_guard'),
       (SELECT COUNT(*) FROM sys.triggers AS t WHERE t.parent_class = 0 AND t.name = N'sqlsc_guard'),
       HAS_PERMS_BY_NAME(NULL, N'DATABASE', N'VIEW DEFINITION'),
       HAS_PERMS_BY_NAME(NULL, N'DATABASE', N'ALTER ANY DATABASE DDL TRIGGER')
"""


@dataclass(frozen=True)
class GuardTrigger:
    """The LOCK_TRIGGER_SQL row: the installed guard as far as this login can see it."""

    definition: str | None
    installed: int
    may_view_definition: int | None
    may_alter_trigger: int | None

    @property
    def unreadable(self) -> bool:
        """There is a guard without a readable definition, or there may be one we are not shown."""
        return not self.definition and bool(self.installed or not (self.may_view_definition or self.may_alter_trigger))


@dataclass(frozen=True)
class LockColumn:
    name: str
    type_name: str
    length: int  # characters; -1 means max
    nullable: bool


@dataclass(frozen=True)
class IndexedColumn:
    name: str
    descending: bool = False
    included: bool = False


@dataclass(frozen=True)
class IndexArtifact:
    """A primary key, unique constraint, unique index or index on the lock table."""

    name: str
    index_name: str
    kind: str  # primary_key, unique_constraint, unique_index, index
    type_desc: str
    columns: tuple[IndexedColumn, ...]
    filter_definition: str | None = None
    disabled: bool = False

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)


@dataclass(frozen=True)
class DefaultArtifact:
    name: str
    column: str
    definition: str


@dataclass(frozen=True)
class CheckArtifact:
    name: str
    definition: str
    disabled: bool = False
    not_trusted: bool = False


@dataclass(frozen=True)
class ForeignKeyArtifact:
    name: str
    columns: tuple[str, ...]
    ref_schema: str
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: str = "NO_ACTION"
    on_update: str = "NO_ACTION"
    disabled: bool = False
    not_trusted: bool = False
    # Set when another table references the lock table. `columns` are then the
    # child columns and `ref_columns` are the lock-table columns.
    child_schema: str = ""
    child_table: str = ""

    @property
    def inbound(self) -> bool:
        return bool(self.child_table)


@dataclass(frozen=True)
class StatisticArtifact:
    name: str
    columns: tuple[str, ...]
    filter_definition: str | None = None


def is_permission_error(exc: BaseException) -> bool:
    """True when SQL Server refused a statement for lack of rights.

    The text is the English message the CI image returns. The numbers are the
    same in every language: 229 on an object, 262 and 300 in a database. DDL has
    its own, most of them "does not exist or you do not have permission": 1088 and
    4902 for ALTER TABLE, 3701 for DROP INDEX and DROP STATISTICS, 2104 and 15151
    for CREATE OR ALTER TRIGGER.
    """
    text = str(exc)
    if "permission" in text.lower():
        return True
    return any(number in text for number in _PERMISSION_NUMBERS)


def column_from_catalog(name: str, type_name: str, max_length: int, is_nullable: bool) -> LockColumn:
    """One sys.columns row. `max_length` is bytes, as SQL Server stores it."""
    base = (type_name or "").strip().lower()
    if max_length is None or int(max_length) == 0:
        length = 0
    elif int(max_length) < 0:
        length = -1
    elif base in ("nvarchar", "nchar"):
        length = int(max_length) // 2
    else:
        length = int(max_length)
    return LockColumn(str(name), base, length, bool(is_nullable))


def indexes_from_catalog(rows: Sequence[Sequence[Any]]) -> tuple[IndexArtifact, ...]:
    """Groups index-column rows. Callers pass them in key order, included columns last."""
    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in rows:
        index_name = str(row[0])
        constraint_name = row[10]
        key = f"{constraint_name or index_name}\0{index_name}"
        if key not in grouped:
            if row[1]:
                kind = "primary_key"
            elif row[3]:
                kind = "unique_constraint"
            elif row[2]:
                kind = "unique_index"
            else:
                kind = "index"
            grouped[key] = {
                "name": str(constraint_name or index_name),
                "index_name": index_name,
                "kind": kind,
                "type_desc": str(row[4] or "").upper(),
                "filter": row[5] or None,
                "disabled": bool(row[6]),
                "columns": [],
            }
            order.append(key)
        grouped[key]["columns"].append(IndexedColumn(str(row[7]), descending=bool(row[8]), included=bool(row[9])))
    return tuple(
        IndexArtifact(
            name=grouped[key]["name"],
            index_name=grouped[key]["index_name"],
            kind=grouped[key]["kind"],
            type_desc=grouped[key]["type_desc"],
            columns=tuple(grouped[key]["columns"]),
            filter_definition=grouped[key]["filter"],
            disabled=grouped[key]["disabled"],
        )
        for key in order
    )


def defaults_from_catalog(rows: Sequence[Sequence[Any]]) -> tuple[DefaultArtifact, ...]:
    return tuple(DefaultArtifact(str(row[0]), str(row[1]), str(row[2])) for row in rows)


def checks_from_catalog(rows: Sequence[Sequence[Any]]) -> tuple[CheckArtifact, ...]:
    return tuple(CheckArtifact(str(row[0]), str(row[1]), bool(row[2]), bool(row[3])) for row in rows)


def foreign_keys_from_catalog(rows: Sequence[Sequence[Any]]) -> tuple[ForeignKeyArtifact, ...]:
    """Outbound keys. Columns: name, column, ref schema, ref table, ref column, delete, update, disabled, untrusted."""
    return tuple(_foreign_key(item, inbound=False) for item in _foreign_key_groups(rows).values())


def inbound_foreign_keys_from_catalog(rows: Sequence[Sequence[Any]]) -> tuple[ForeignKeyArtifact, ...]:
    """Keys that reference the lock table.

    Columns: name, child schema, child table, child column, lock column, delete, update, disabled, untrusted.
    """
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = str(row[0])
        item = grouped.setdefault(
            name,
            {
                "columns": [],
                "ref_columns": [],
                "schema": str(row[1]),
                "table": str(row[2]),
                "on_delete": str(row[5] or "NO_ACTION"),
                "on_update": str(row[6] or "NO_ACTION"),
                "disabled": bool(row[7]),
                "not_trusted": bool(row[8]),
            },
        )
        item["columns"].append(str(row[3]))
        item["ref_columns"].append(str(row[4]))
    return tuple(_foreign_key(grouped[name], name, inbound=True) for name in grouped)


def _foreign_key_groups(rows: Sequence[Sequence[Any]]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = str(row[0])
        item = grouped.setdefault(
            name,
            {
                "name": name,
                "columns": [],
                "ref_columns": [],
                "schema": str(row[2]),
                "table": str(row[3]),
                "on_delete": str(row[5] or "NO_ACTION"),
                "on_update": str(row[6] or "NO_ACTION"),
                "disabled": bool(row[7]),
                "not_trusted": bool(row[8]),
            },
        )
        item["columns"].append(str(row[1]))
        item["ref_columns"].append(str(row[4]))
    return grouped


def _foreign_key(item: dict[str, Any], name: str | None = None, *, inbound: bool) -> ForeignKeyArtifact:
    key = name if name is not None else str(item["name"])
    child_schema = item["schema"] if inbound else ""
    child_table = item["table"] if inbound else ""
    ref_schema = "sqlsc" if inbound else item["schema"]
    ref_table = "ObjectLock" if inbound else item["table"]
    return ForeignKeyArtifact(
        key,
        tuple(item["columns"]),
        ref_schema,
        ref_table,
        tuple(item["ref_columns"]),
        item["on_delete"],
        item["on_update"],
        item["disabled"],
        item["not_trusted"],
        child_schema,
        child_table,
    )


def statistics_from_catalog(rows: Sequence[Sequence[Any]]) -> tuple[StatisticArtifact, ...]:
    grouped: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in rows:
        name = str(row[0])
        if name not in grouped:
            grouped[name] = {"columns": [], "filter": row[2] or None}
            order.append(name)
        grouped[name]["columns"].append(str(row[1]))
    return tuple(StatisticArtifact(name, tuple(grouped[name]["columns"]), grouped[name]["filter"]) for name in order)


def migration_statements(
    columns: Sequence[LockColumn],
    *,
    indexes: Sequence[IndexArtifact] = (),
    defaults: Sequence[DefaultArtifact] = (),
    checks: Sequence[CheckArtifact] = (),
    foreign_keys: Sequence[ForeignKeyArtifact] = (),
    statistics: Sequence[StatisticArtifact] = (),
    trigger_definition: str | None = None,
) -> tuple[str, ...]:
    """SQL that converts varchar name columns to nvarchar, or () when nothing is varchar.

    Only columns that TYPE_NAME still reports as varchar are altered, and only
    to nvarchar of the same character length and nullability. A primary key,
    unique constraint, index, check, default, foreign key or user-created
    statistic that covers one of those columns is dropped and recreated around
    the ALTER, because SQL Server refuses the type change while it exists.
    The guard trigger is included when its text still declares @owner as varchar.
    A missing trigger is left missing. Rows already stored as '?' are not rewritten.
    """
    changing = _varchar_name_columns(columns)
    rewrite_trigger = trigger_declares_varchar_owner(trigger_definition)
    if not changing and not rewrite_trigger:
        return ()
    if not changing:
        return (GUARD_SQL,)
    names = {column.name for column in changing}
    inbound = [fk for fk in foreign_keys if fk.inbound and _overlaps(names, fk.ref_columns)]
    outbound = [fk for fk in foreign_keys if not fk.inbound and _overlaps(names, fk.columns)]
    covering_checks = [check for check in checks if any(_mentions_column(check.definition, name) for name in names)]
    covering_defaults = [default for default in defaults if default.column in names]
    covering_indexes = [
        index
        for index in indexes
        if _overlaps(names, index.column_names) or _filters_on(names, index.filter_definition)
    ]
    _reject_unsupported(covering_indexes)
    covering_stats = [
        stat for stat in statistics if _overlaps(names, stat.columns) or _filters_on(names, stat.filter_definition)
    ]
    drops = (
        [_drop_foreign_key(fk) for fk in inbound]
        + [_drop_foreign_key(fk) for fk in outbound]
        + [_drop_constraint(check.name) for check in covering_checks]
        + [_drop_constraint(default.name) for default in covering_defaults]
        + [_drop_index(index) for index in covering_indexes]
        + [_drop_statistic(stat) for stat in covering_stats]
    )
    alters = [_alter_column(column) for column in changing]
    creates = (
        [_create_statistic(stat) for stat in covering_stats]
        + _recreate_indexes(covering_indexes)
        + [_create_default(default) for default in covering_defaults]
        + _recreate_checks(covering_checks)
        + _recreate_foreign_keys(outbound)
        + _recreate_foreign_keys(inbound)
    )
    statements = drops + alters + creates
    if rewrite_trigger:
        statements.append(GUARD_SQL)
    return tuple(statements)


def _is_trigger_batch(statement: str) -> bool:
    return statement.lstrip().upper().startswith("CREATE OR ALTER TRIGGER")


def trigger_declares_varchar_owner(definition: str | None) -> bool:
    """True only when the installed guard still assigns the holder to a varchar variable.

    No trigger, or a definition we cannot read, is left alone: ensure() does not
    install the guard, and must not rewrite a trigger it cannot see. It warns about
    the unreadable one instead (GuardTrigger.unreadable).
    """
    return bool(definition and _OWNER_VARCHAR.search(definition))


def _varchar_name_columns(columns: Sequence[LockColumn]) -> tuple[LockColumn, ...]:
    by_name = {column.name: column for column in columns}
    return tuple(
        by_name[name] for name, _length in NAME_COLUMNS if name in by_name and by_name[name].type_name == "varchar"
    )


def _overlaps(wanted: set[str], columns: Sequence[str]) -> bool:
    return any(column in wanted for column in columns)


def _filters_on(wanted: set[str], predicate: str | None) -> bool:
    return any(_mentions_column(predicate or "", name) for name in wanted)


def _reject_unsupported(indexes: Sequence[IndexArtifact]) -> None:
    for index in indexes:
        if index.type_desc not in ("CLUSTERED", "NONCLUSTERED"):
            raise LockError(
                f"sqlsc.ObjectLock has an index '{index.index_name}' of type {index.type_desc or 'unknown'}, "
                "which this upgrade cannot rebuild. Drop that index, run `sqlsc checkout` once, and create it again."
            )


def _ident(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def _qualified(schema: str, table: str) -> str:
    return f"{_ident(schema)}.{_ident(table)}"


def _key_list(columns: Sequence[IndexedColumn]) -> str:
    keys = [column for column in columns if not column.included]
    return ", ".join(f"{_ident(column.name)} {'DESC' if column.descending else 'ASC'}" for column in keys)


def _include_clause(columns: Sequence[IndexedColumn]) -> str:
    included = [column for column in columns if column.included]
    if not included:
        return ""
    return " INCLUDE (" + ", ".join(_ident(column.name) for column in included) + ")"


def _where_clause(predicate: str | None) -> str:
    return f" WHERE {predicate}" if predicate else ""


def _alter_column(column: LockColumn) -> str:
    if column.length < 0:
        size = "max"
    elif column.length > 0:
        size = str(column.length)
    else:
        size = str(_NAME_COLUMN_LENGTH[column.name])
    nullability = "NULL" if column.nullable else "NOT NULL"
    name_type = name_column_type(transactional=True)
    return f"ALTER TABLE {_LOCK_TABLE} ALTER COLUMN {_ident(column.name)} {name_type}({size}) {nullability}"


def _drop_constraint(name: str) -> str:
    return f"ALTER TABLE {_LOCK_TABLE} DROP CONSTRAINT {_ident(name)}"


def _drop_index(index: IndexArtifact) -> str:
    if index.kind in ("primary_key", "unique_constraint"):
        return _drop_constraint(index.name)
    return f"DROP INDEX {_ident(index.index_name)} ON {_LOCK_TABLE}"


def _drop_foreign_key(fk: ForeignKeyArtifact) -> str:
    table = _qualified(fk.child_schema, fk.child_table) if fk.inbound else _LOCK_TABLE
    return f"ALTER TABLE {table} DROP CONSTRAINT {_ident(fk.name)}"


def _drop_statistic(stat: StatisticArtifact) -> str:
    return f"DROP STATISTICS {_LOCK_TABLE}.{_ident(stat.name)}"


def _create_index(index: IndexArtifact) -> str:
    unique = "UNIQUE " if index.kind == "unique_index" else ""
    clustered = "CLUSTERED" if index.type_desc == "CLUSTERED" else "NONCLUSTERED"
    return (
        f"CREATE {unique}{clustered} INDEX {_ident(index.index_name)} ON {_LOCK_TABLE} "
        f"({_key_list(index.columns)}){_include_clause(index.columns)}{_where_clause(index.filter_definition)}"
    )


def _create_key(index: IndexArtifact) -> str:
    kind = "PRIMARY KEY" if index.kind == "primary_key" else "UNIQUE"
    clustered = "CLUSTERED" if index.type_desc == "CLUSTERED" else "NONCLUSTERED"
    return (
        f"ALTER TABLE {_LOCK_TABLE} ADD CONSTRAINT {_ident(index.name)} {kind} {clustered} ({_key_list(index.columns)})"
    )


def _recreate_indexes(indexes: Sequence[IndexArtifact]) -> list[str]:
    statements: list[str] = []
    for index in indexes:
        create = _create_key if index.kind in ("primary_key", "unique_constraint") else _create_index
        statements.append(create(index))
        if index.disabled:
            statements.append(f"ALTER INDEX {_ident(index.name)} ON {_LOCK_TABLE} DISABLE")
    return statements


def _create_default(default: DefaultArtifact) -> str:
    return (
        f"ALTER TABLE {_LOCK_TABLE} ADD CONSTRAINT {_ident(default.name)} "
        f"DEFAULT {default.definition} FOR {_ident(default.column)}"
    )


def _trust(not_trusted: bool, disabled: bool) -> str:
    return "NOCHECK" if not_trusted or disabled else "CHECK"


def _recreate_checks(checks: Sequence[CheckArtifact]) -> list[str]:
    statements: list[str] = []
    for check in checks:
        statements.append(
            f"ALTER TABLE {_LOCK_TABLE} WITH {_trust(check.not_trusted, check.disabled)} "
            f"ADD CONSTRAINT {_ident(check.name)} CHECK {check.definition}"
        )
        if check.disabled:
            statements.append(f"ALTER TABLE {_LOCK_TABLE} NOCHECK CONSTRAINT {_ident(check.name)}")
    return statements


_FK_ACTIONS = {"NO_ACTION": "", "CASCADE": "CASCADE", "SET_NULL": "SET NULL", "SET_DEFAULT": "SET DEFAULT"}


def _fk_action(clause: str, action: str) -> str:
    rendered = _FK_ACTIONS.get(action.upper())
    if rendered is None:
        rendered = action.replace("_", " ")
    if not rendered:
        return ""
    return f" ON {clause} {rendered}"


def _recreate_foreign_keys(foreign_keys: Sequence[ForeignKeyArtifact]) -> list[str]:
    statements: list[str] = []
    for fk in foreign_keys:
        table = _qualified(fk.child_schema, fk.child_table) if fk.inbound else _LOCK_TABLE
        columns = ", ".join(_ident(column) for column in fk.columns)
        referenced = ", ".join(_ident(column) for column in fk.ref_columns)
        statements.append(
            f"ALTER TABLE {table} WITH {_trust(fk.not_trusted, fk.disabled)} ADD CONSTRAINT {_ident(fk.name)} "
            f"FOREIGN KEY ({columns}) REFERENCES {_qualified(fk.ref_schema, fk.ref_table)} ({referenced})"
            f"{_fk_action('DELETE', fk.on_delete)}{_fk_action('UPDATE', fk.on_update)}"
        )
        if fk.disabled:
            statements.append(f"ALTER TABLE {table} NOCHECK CONSTRAINT {_ident(fk.name)}")
    return statements


def _create_statistic(stat: StatisticArtifact) -> str:
    columns = ", ".join(_ident(column) for column in stat.columns)
    return f"CREATE STATISTICS {_ident(stat.name)} ON {_LOCK_TABLE} ({columns}){_where_clause(stat.filter_definition)}"


def _mentions_column(expression: str, column: str) -> bool:
    if not expression:
        return False
    bracketed = "[" + column.replace("]", "]]") + "]"
    if bracketed.lower() in expression.lower():
        return True
    return re.search(rf"(?<![\w\[]){re.escape(column)}(?![\w\]])", expression, re.IGNORECASE) is not None
