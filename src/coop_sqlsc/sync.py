"""The sync record: what this working copy and a database last agreed on.

Without it, an object that is in the repo but not in the database reads one
way only: "deleted". That is right when the object was dropped from the
database (commit should remove its file) and wrong when a teammate committed
a new object you have not applied yet (commit would throw their work away).
The same ambiguity hides in every changed object: did the database move, or
did the repo?

So each time an object is seen to match on both sides (after status, script,
commit or get-latest), its text is remembered as the last synced version, per
target, in `.sqlsc/sync/<target>.json` next to sqlsc.yml. A later difference
is then read against that record: the side that still matches it is the side
that did not change. The record belongs to one working copy and one database,
so it stays out of git (init adds `.sqlsc/` to .gitignore). Redgate keeps the
same thing in its per-user working base.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .atomic import atomic_write_text
from .layout import _decode, _encode, key_for_path
from .objects import ObjectKey

SYNC_DIR = Path(".sqlsc") / "sync"

# Which side moved since the last sync, as seen from the database.
DATABASE, REPO, BOTH, UNKNOWN = "database", "repo", "both", "unknown"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# The record's key format: 2 escapes "." and "%" (as %XX) in the schema and the
# name, so the one dot left is the boundary between them. 1.0.10 wrote the parts
# as they were (format 1, unmarked): `view:a.b.c` could be [a.b].[c] or [a].[b.c].
FORMAT = 2
_KINDS = ("schema", "table", "view", "function", "procedure", "trigger", "data")


def _record_key(key: ObjectKey) -> str:
    """How an object is named in the record: `type:schema.name` (`type:name` for a
    schema), the schema and the name each with "." and "%" escaped as %XX, so a
    dot inside either cannot be read as the boundary (#64). Two objects can share
    one file (a table and its triggers in the `schema` layout), so a file path
    would not do."""
    if key.type == "schema":
        return f"{key.type}:{_encode(key.name, dot=True)}"
    return f"{key.type}:{_encode(key.schema, dot=True)}.{_encode(key.name, dot=True)}"


def _key_from_record(text: str, fmt: int) -> ObjectKey | None:
    """A record key back to the object: the escaped `type:` form (format 2), the
    plain one 1.0.10 wrote (format 1; a key with more than one dot is ambiguous
    and is dropped, so neither reading is guessed), or a file path written by
    1.0.9 and before (read in the active layout; a record is one clone's)."""
    kind, colon, rest = text.partition(":")
    if colon and kind in _KINDS:
        if kind == "schema":
            return ObjectKey(kind, "", _decode(rest) if fmt >= 2 else rest)
        schema, dot, name = rest.partition(".")
        if not dot or not name:
            return None
        if fmt >= 2:
            return ObjectKey(kind, _decode(schema), _decode(name))
        return ObjectKey(kind, schema, name) if "." not in name else None
    return key_for_path(text)


class SyncRecord:
    """{object: digest of its comparable text when both sides last matched}."""

    def __init__(self, path: Path | None, hashes: dict[ObjectKey, str] | None = None):
        self.path = path
        self.hashes: dict[ObjectKey, str] = dict(hashes or {})
        self.dirty = False
        # Why the file could not be read, when there may be one (see load).
        self.unreadable: str | None = None

    @classmethod
    def load(cls, root: Path, target_name: str) -> SyncRecord:
        """The target's record; empty when there is none. One this user may not read
        (`.sqlsc` or the file belongs to someone else) is no record either, with the
        reason in `unreadable`. It starts dirty, so a command that writes always tries
        to save it, and stops there when it cannot; try_save leaves the file alone."""
        record = cls(root / SYNC_DIR / f"{_safe(target_name)}.json")
        try:
            # No is_file() first: it raises when `.sqlsc` cannot be entered.
            raw = json.loads(record.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, NotADirectoryError):
            return record
        except OSError as exc:
            record.unreadable, record.dirty = _reason(exc), True
            return record
        except ValueError:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        fmt = raw.get("format") if isinstance(raw.get("format"), int) else 1
        for rel, value in (raw.get("objects") or {}).items():
            key = _key_from_record(rel, fmt)
            if key is not None and isinstance(value, str):
                record.hashes[key] = value
        return record

    def save(self) -> None:
        if self.path is None or not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "note": "Written by sqlsc: the last text each object was seen with on both sides. Safe to delete.",
            "format": FORMAT,
            "objects": {_record_key(k): v for k, v in sorted(self.hashes.items(), key=lambda kv: kv[0].sort_key)},
        }
        # A crash mid-write must not leave an empty record: load treats that as
        # "never synced", and the next commit would put a deleted file back.
        atomic_write_text(self.path, json.dumps(payload, indent=1) + "\n")
        self.dirty = False

    def try_save(self) -> str | None:
        """save, for a command that only reads (status, diff, script --dry-run): the
        record is optional, so a folder that cannot be written (a read-only checkout,
        `.sqlsc` owned by someone else or a file) is not a reason to fail the command
        (#116). Returns why the record could not be saved, or None. The record stays
        in memory and dirty, and the file on disk keeps its previous bytes. A record
        that could not be read is not replaced: what it holds is unknown here, and
        the warning about reading it has said so."""
        if self.unreadable:
            return None
        try:
            self.save()
        except OSError as exc:
            return _reason(exc)
        return None

    @property
    def display_path(self) -> str:
        """Where the record is kept, relative to sqlsc.yml (`.sqlsc/sync/dev.json`)."""
        name = self.path.name if self.path is not None else "<target>.json"
        return (SYNC_DIR / name).as_posix()

    def __contains__(self, key: ObjectKey) -> bool:
        return key in self.hashes

    def record(self, key: ObjectKey, comparable_text: str) -> None:
        value = digest(comparable_text)
        if self.hashes.get(key) != value:
            self.hashes[key] = value
            self.dirty = True

    def forget(self, key: ObjectKey) -> None:
        if self.hashes.pop(key, None) is not None:
            self.dirty = True

    def origin(self, key: ObjectKey, db_text: str | None, file_text: str | None) -> str:
        """Which side moved since the last sync, for an object that now differs.
        Texts are the comparable forms (see compare.comparable)."""
        last = self.hashes.get(key)
        if db_text is None:  # in the repo only
            # Never seen matching here: a teammate's new object, not applied yet.
            # Seen before: it was dropped from this database, unless the file moved
            # on since too; then a drop and an edit meet, and neither side wins.
            if last is None:
                return REPO
            return DATABASE if digest(file_text or "") == last else BOTH
        if file_text is None:  # in the database only
            # Seen before: the repo removed it (unless the database changed it since:
            # both moved). Never seen: new in the database.
            if last is None:
                return DATABASE
            return REPO if digest(db_text) == last else BOTH
        if last is None:
            return UNKNOWN
        file_same, db_same = digest(file_text) == last, digest(db_text) == last
        if file_same and not db_same:
            return DATABASE
        if db_same and not file_same:
            return REPO
        return BOTH


def _reason(exc: OSError) -> str:
    return exc.strerror or str(exc) or type(exc).__name__


def _safe(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name) or "target"
