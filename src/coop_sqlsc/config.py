"""sqlsc.yml, and the coop project contract it can borrow targets from.

A repo linked to a database has an `sqlsc.yml` at its root:

    folder: Shop          # object scripts live here, relative to this file; `sqlsc init`
                          # names it after the database, and left out it is `database`
    layout: type          # optional: `type` (Tables/dbo.Customer.sql, the default) or
                          # `schema` (dbo/Tables/Customer.sql, what SSMS and SqlPackage
                          # write); left out, the files in the folder decide
    target: dev           # the target commands use when none is named
    targets:              # optional when .coop/project.yml has sql_targets
      dev:
        kind: sql_server
        server: localhost,1433
        database: Shop
        auth: sql         # sql | windows | entra | entra-interactive; entra (the Azure CLI's
        user: sa          # sign-in) is the default for every kind but sql_server; for
        password_env: SQLSC_PASSWORD   # entra-interactive `user:` is an optional sign-in hint
    locks:                # optional: where checkouts are recorded
      target: shared      # default: the target being worked on
      repo: sales-db      # default: the git origin URL
    schemas: [sales, finance]           # optional: only these schemas
    exclude_schemas: [staging]          # optional: never these (wins over schemas)

When the repo also has coop's `.coop/project.yml` (here or in a parent folder),
its `sql_targets` entries are available by name too. An entry in sqlsc.yml with
the same name is laid over the coop one field by field, which is how a Fabric
target gets the `server` coop itself discovers through the Fabric API.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CONFIG_NAME = "sqlsc.yml"
COOP_CONTRACT = Path(".coop") / "project.yml"


class ConfigError(Exception):
    """A problem the user fixes in a config file; the message says how."""


# What each kind of target can hold. `tables` False means tables are not ours to
# script (a Lakehouse SQL endpoint's tables come from Delta and are read-only).
KINDS: dict[str, dict[str, Any]] = {
    "sql_server": {
        "label": "SQL Server",
        "tables": True,
        "indexes": True,
        "triggers": True,
        "enforced_keys": True,
        "default_auth": "windows",
    },
    "azure_sql": {
        "label": "Azure SQL Database",
        "tables": True,
        "indexes": True,
        "triggers": True,
        "enforced_keys": True,
        "default_auth": "entra",
    },
    "fabric_sql_database": {
        "label": "Fabric SQL database",
        "tables": True,
        "indexes": True,
        "triggers": True,
        "enforced_keys": True,
        "default_auth": "entra",
    },
    "fabric_warehouse": {
        "label": "Fabric Warehouse",
        "tables": True,
        "indexes": False,
        "triggers": False,
        "enforced_keys": False,
        "default_auth": "entra",
    },
    "fabric_lakehouse": {
        "label": "Fabric Lakehouse SQL endpoint",
        "tables": False,
        "indexes": False,
        "triggers": False,
        "enforced_keys": False,
        "default_auth": "entra",
    },
    "synapse_serverless": {
        "label": "Synapse serverless SQL pool",
        "tables": False,
        "indexes": False,
        "triggers": False,
        "enforced_keys": False,
        "default_auth": "entra",
    },
}

AUTH_MODES = ("sql", "windows", "entra", "entra-interactive")
PROTECTED_NAMES = {"prod", "production", "prd", "live"}


@dataclass
class Target:
    name: str
    kind: str
    server: str
    database: str
    auth: str
    user: str = ""
    password_env: str = "SQLSC_PASSWORD"
    tenant_id: str = ""
    trust_server_certificate: bool = False
    protected: bool = False
    source: str = CONFIG_NAME
    # From sqlsc.yml's schemas / exclude_schemas, lowercased: SQL Server's
    # default collation compares names without case.
    include_schemas: frozenset[str] = frozenset()
    ignore_schemas: frozenset[str] = frozenset()

    def keeps_schema(self, schema: str) -> bool:
        """False for a schema sqlsc.yml leaves out: it is neither scripted, compared nor applied."""
        name = schema.lower()
        if name in self.ignore_schemas:
            return False
        return not self.include_schemas or name in self.include_schemas

    @property
    def caps(self) -> dict[str, Any]:
        return KINDS[self.kind]

    @property
    def label(self) -> str:
        return KINDS[self.kind]["label"]

    def summary(self) -> dict[str, Any]:
        """Safe to print or return to an agent: no password, no secret."""
        return {
            "name": self.name,
            "kind": self.kind,
            "server": self.server,
            "database": self.database,
            "auth": self.auth,
            "protected": self.protected,
            "source": self.source,
        }


@dataclass
class Config:
    path: Path
    folder: str = "database"
    layout: str = ""  # `type`, `schema`, or "" to go by the files (see resolved_layout)
    default_target: str = ""
    targets: dict[str, dict[str, Any]] = field(default_factory=dict)
    coop_targets: dict[str, dict[str, Any]] = field(default_factory=dict)
    coop_path: Path | None = None
    coop_tenant_id: str = ""
    lock_target: str = ""
    lock_repo: str = ""
    include_schemas: frozenset[str] = frozenset()
    ignore_schemas: frozenset[str] = frozenset()

    @property
    def root(self) -> Path:
        return self.path.parent

    @property
    def scripts_dir(self) -> Path:
        return (self.root / self.folder).resolve()

    def resolved_layout(self) -> str:
        """The layout this repo's files are in: `layout:` when set, else what the scripts
        folder holds (an empty or unknown folder is `type`, sqlsc's own default)."""
        from . import layout as layout_mod

        if self.layout:
            return self.layout
        return layout_mod.detect_layout(layout_mod.sql_files(self.scripts_dir)) or layout_mod.TYPE_LAYOUT

    def target_names(self) -> list[str]:
        names = list(self.targets)
        names += [n for n in self.coop_targets if n not in self.targets]
        return names

    def target(self, name: str | None = None, *, lookup: bool = True) -> Target:
        """The named target (or the default one). `lookup=False` is for `sqlsc sign-in`, which
        must work while the sign-in is broken: a Fabric entry with no `server` is then not
        looked up through the Fabric API (that needs a token) and gets a placeholder host."""
        chosen = name or self.default_target
        if not chosen:
            raise ConfigError(f"No target named. Pass --target, or set `target:` in {self.path.name}.")
        base = dict(self.coop_targets.get(chosen) or {})
        own = self.targets.get(chosen) or {}
        if not base and not own:
            known = ", ".join(self.target_names()) or "none"
            raise ConfigError(f"There is no target called '{chosen}'. Known targets: {known}.")
        merged = {**base, **own}
        if base and self.coop_tenant_id and not _text(merged.get("tenant_id")):
            merged["tenant_id"] = self.coop_tenant_id
        if lookup:
            _fill_fabric_server(chosen, merged)
        elif _awaits_fabric_lookup(merged):
            merged["server"] = SERVER_NOT_LOOKED_UP
        source = (
            CONFIG_NAME
            if own and not base
            else ("coop project.yml" if base and not own else f"coop project.yml + {CONFIG_NAME}")
        )
        target = build_target(chosen, merged, source=source)
        target.include_schemas = self.include_schemas
        target.ignore_schemas = self.ignore_schemas
        return target


def build_target(name: str, raw: dict[str, Any], *, source: str = CONFIG_NAME) -> Target:
    kind = _text(raw.get("kind"))
    if kind not in KINDS:
        raise ConfigError(f"Target '{name}' has kind '{kind or '(blank)'}'. Use one of: {', '.join(KINDS)}.")
    server = _text(raw.get("server"))
    database = _text(raw.get("database"))
    if not server or server.upper().startswith("TODO"):
        hint = ""
        if kind in ("fabric_warehouse", "fabric_lakehouse"):
            hint = (
                " For Fabric, copy the SQL connection string from the item's settings in the"
                f" Fabric portal and add `server: <host>` under targets.{name} in {CONFIG_NAME}."
            )
        raise ConfigError(f"Target '{name}' has no server.{hint}")
    if not database or database.upper().startswith("TODO"):
        raise ConfigError(f"Target '{name}' has no database.")
    user = _text(raw.get("user"))
    auth = _text(raw.get("auth"))
    if not auth:
        auth = "sql" if (kind == "sql_server" and user) else KINDS[kind]["default_auth"]
    if auth not in AUTH_MODES:
        raise ConfigError(f"Target '{name}' has auth '{auth}'. Use one of: {', '.join(AUTH_MODES)}.")
    if auth == "sql" and not user:
        raise ConfigError(f"Target '{name}' uses SQL authentication but has no `user`.")
    return Target(
        name=name,
        kind=kind,
        server=server,
        database=database,
        auth=auth,
        user=user,
        password_env=_text(raw.get("password_env")) or "SQLSC_PASSWORD",
        tenant_id=_text(raw.get("tenant_id")),
        trust_server_certificate=bool(raw.get("trust_server_certificate", False)),
        # Production is read-only for get-latest unless the entry says otherwise.
        protected=bool(raw.get("protected", name.lower() in PROTECTED_NAMES)),
        source=source,
    )


SERVER_NOT_LOOKED_UP = "(not looked up)"


def _awaits_fabric_lookup(raw: dict[str, Any]) -> bool:
    """True for an entry _fill_fabric_server would ask the Fabric API about."""
    server = _text(raw.get("server"))
    return (
        _text(raw.get("kind")) in ("fabric_warehouse", "fabric_lakehouse", "fabric_sql_database")
        and (not server or server.upper().startswith("TODO"))
        and bool(_text(raw.get("workspace_id")) and _text(raw.get("item_id")))
    )


def _fill_fabric_server(name: str, raw: dict[str, Any]) -> None:
    """A Fabric Warehouse, Lakehouse or SQL database entry with workspace_id and item_id but
    no server (how coop's contract names them) gets its SQL host from the Fabric API. A SQL
    database also gets its name on the server, which is not its display name."""
    kind = _text(raw.get("kind"))
    server = _text(raw.get("server"))
    workspace_id, item_id = _text(raw.get("workspace_id")), _text(raw.get("item_id"))
    fabric_kinds = ("fabric_warehouse", "fabric_lakehouse", "fabric_sql_database")
    if kind not in fabric_kinds or (server and not server.upper().startswith("TODO")):
        return
    if not workspace_id or not item_id:
        return  # build_target explains the missing server
    from .fabric_api import FabricLookupError, lookup_database, lookup_server

    tenant = _text(raw.get("tenant_id"))
    try:
        raw["server"] = lookup_server(kind, workspace_id, item_id, tenant)
        if kind == "fabric_sql_database":
            raw["database"] = lookup_database(kind, workspace_id, item_id, tenant) or raw.get("database")
    except FabricLookupError as exc:
        raise ConfigError(
            f"Target '{name}' has no server, and looking it up from workspace_id and item_id failed: {exc}. "
            f"Add `server: <host>` under targets.{name} in {CONFIG_NAME}."
        ) from exc


OLD_FOLDER = "database"  # what a sqlsc.yml with no `folder:` means, and what init used to name every repo
FOLDER_NAME_LIMIT = 64
_FOLDER_FORBIDDEN = frozenset('<>:"/\\|?*')  # what Windows does not allow in a name
_DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(10)), *(f"LPT{n}" for n in range(10))]
)


def folder_name_for(database: str) -> str:
    """The scripts folder `sqlsc init` gives a new repo: the database's name, as far as it
    can be a folder name on every platform. Characters Windows forbids and control
    characters are dropped, as are dots, spaces and dashes at the start (a hidden folder,
    or a name git would read as an option) and dots and spaces at the end (Windows drops
    them itself); it is cut to FOLDER_NAME_LIMIT characters. A name with nothing usable
    left, or one of Windows's device names (CON, NUL, COM1, ...), gives `database`."""
    kept = "".join(ch for ch in database if ch not in _FOLDER_FORBIDDEN and ch.isprintable())
    kept = kept.lstrip(". -")[:FOLDER_NAME_LIMIT].rstrip(". ")
    if not kept or kept.split(".")[0].strip().upper() in _DEVICE_NAMES:
        return OLD_FOLDER
    return kept


def folder_for_init(path: Path, target: str, entry: dict[str, Any] | None, has_scripts: Any) -> str:
    """The scripts folder for the repo `init` is linking at `path` (its sqlsc.yml) when no
    --folder was given. A repo that already has its scripts keeps where they are: the
    folder an sqlsc.yml being replaced names, or `database`, when `has_scripts(folder)`.
    Only a new repo is named after the target's database (see folder_name_for), which is
    `entry`'s, or coop's contract entry for `target` when init borrows its targets."""
    root = path.parent
    current = ""
    if path.is_file():
        try:
            current = _text(_read_yaml(path).get("folder")) or OLD_FOLDER
        except (ConfigError, OSError, UnicodeDecodeError):
            current = ""
    for existing in dict.fromkeys(filter(None, [current, OLD_FOLDER])):
        if has_scripts(root / existing):
            return existing
    database = _text((entry or {}).get("database"))
    coop = None if entry else find_coop_contract(root)
    if coop is not None:
        try:
            borrowed = _mapping(_read_yaml(coop).get("sql_targets"), "sql_targets").get(target)
        except (ConfigError, OSError, UnicodeDecodeError):
            borrowed = None
        database = _text(borrowed.get("database")) if isinstance(borrowed, dict) else ""
    if database.upper().startswith("TODO"):
        database = ""
    return folder_name_for(database)


def find_config(start: Path | None = None) -> Path | None:
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        candidate = folder / CONFIG_NAME
        if candidate.is_file():
            return candidate
    return None


def find_coop_contract(start: Path) -> Path | None:
    for folder in (start.resolve(), *start.resolve().parents):
        candidate = folder / COOP_CONTRACT
        if candidate.is_file():
            return candidate
    return None


def load(start: Path | None = None, *, config_path: Path | None = None, config_text: str | None = None) -> Config:
    if config_path is not None and not config_path.is_file():
        raise ConfigError(f"{config_path} does not exist. Run `sqlsc init` to create it.")
    path = config_path or find_config(start)
    if path is None:
        raise ConfigError(f"No {CONFIG_NAME} found here or in any parent folder. Run `sqlsc init` in the repo first.")
    raw = _read_yaml(path, config_text)
    config = Config(
        path=path,
        folder=_text(raw.get("folder")) or "database",
        layout=_text(raw.get("layout")).lower(),
        default_target=_text(raw.get("target")),
        targets=_named(_mapping(raw.get("targets"), f"`targets` in {path.name}"), f"`targets` in {path.name}"),
    )
    if config.layout and config.layout not in ("type", "schema"):
        raise ConfigError(f"`layout` in {path.name} must be `type` or `schema`, not '{config.layout}'.")
    locks = _mapping(raw.get("locks"), f"`locks` in {path.name}")
    config.lock_target = _text(locks.get("target"))
    config.lock_repo = _text(locks.get("repo"))
    config.include_schemas = _schema_list(raw.get("schemas"), f"`schemas` in {path.name}")
    config.ignore_schemas = _schema_list(raw.get("exclude_schemas"), f"`exclude_schemas` in {path.name}")
    coop = find_coop_contract(path.parent)
    if coop is not None:
        contract = _read_yaml(coop)
        sql_targets = _mapping(contract.get("sql_targets"), "`sql_targets` in .coop/project.yml")
        entries = {k: v for k, v in sql_targets.items() if isinstance(v, dict)}
        config.coop_targets = _named(entries, "`sql_targets` in .coop/project.yml")
        config.coop_path = coop
        config.coop_tenant_id = _text(
            _mapping(contract.get("fabric"), "`fabric` in .coop/project.yml").get("tenant_id")
        )
        if not config.default_target:
            config.default_target = _text(sql_targets.get("default_environment"))
    return config


def write_new(
    path: Path,
    *,
    folder: str,
    target: str,
    target_entry: dict[str, Any] | None,
    filters: dict[str, list[str]] | None = None,
    layout: str = "",
    locks_target: str = "",
    locks_entry: dict[str, Any] | None = None,
) -> None:
    """Writes a new sqlsc.yml. `locks_target` and `locks_entry` add a second target, the
    shared checkout database, and the `locks: target:` that names it; the working target
    (`target`) is written exactly as without them. Raises ConfigError, and writes nothing,
    when the file would not read back as what was asked for (#128)."""
    lines = [
        "# coop-sql-source-control: links this repo to a database.",
        f"folder: {_yaml_text(folder)}",
    ]
    if layout:
        lines.append(f"layout: {layout}")
    lines.append(f"target: {_yaml_text(target)}")
    for key, names in (filters or {}).items():
        lines.append(f"{key}: {_yaml_scalar(list(names))}")
    entries = {name: entry for name, entry in ((target, target_entry), (locks_target, locks_entry)) if entry}
    if entries:
        lines.append("targets:")
    for name, entry in entries.items():
        lines.append(f"  {_yaml_text(name)}:")
        for key, value in entry.items():
            if value in (None, ""):
                continue
            lines.append(f"    {key}: {_yaml_scalar(value)}")
    if locks_target and locks_entry:
        lines.append("locks:")
        lines.append(f"  target: {_yaml_text(locks_target)}")
    text = "\n".join(lines) + "\n"
    expected: dict[str, Any] = {"folder": folder, "target": target, **(filters or {})}
    if layout:
        expected["layout"] = layout
    if entries:
        expected["targets"] = {n: {k: v for k, v in e.items() if v not in (None, "")} for n, e in entries.items()}
    if locks_target and locks_entry:
        expected["locks"] = {"target": locks_target}
    # Names are read without the spaces around them, so one that has any would not be found.
    names = [target, *entries]
    if any(not name or name != _text(name) for name in names) or not _reads_as(text, expected):
        raise ConfigError(
            f"A setting for {path.name} would not read back as it was given. Use target names, a folder, a server "
            "and a database without line breaks or surrounding spaces."
        )
    path.write_text(text, encoding="utf-8")


def password_for(target: Target) -> str:
    value = os.environ.get(target.password_env, "")
    if not value:
        raise ConfigError(
            f"Target '{target.name}' uses SQL authentication. Set the password in the "
            f"{target.password_env} environment variable (it is never stored in {CONFIG_NAME})."
        )
    return value


def _read_yaml(path: Path, text: str | None = None) -> dict[str, Any]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig") if text is None else text) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} should hold a mapping of settings.")
    return data


def _mapping(value: Any, what: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{what} should be a mapping.")
    return value


def _named(entries: dict[Any, Any], what: str) -> dict[str, Any]:
    """The entries, when every name is text. YAML reads an unquoted 2026, on or null as a
    number, true or nothing: no command could name that target, and earlier versions
    of `init` wrote such names unquoted (#128)."""
    for name in entries:
        if not isinstance(name, str):
            raise ConfigError(
                f"{what} has a target name that YAML reads as {name!r}, not as text. Put the name in quotes "
                "there (names such as 2026, on and null need them), and wherever `target:` names it."
            )
    return entries


def _schema_list(value: Any, what: str) -> frozenset[str]:
    if value is None:
        return frozenset()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ConfigError(f"{what} should be a list of schema names, like [sales, finance].")
    return frozenset(v.strip().lower() for v in value)


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _reads_as(text: str, expected: dict[str, Any]) -> bool:
    try:
        return yaml.safe_load(text) == expected
    except yaml.YAMLError:
        return False


def _yaml_text(value: str) -> str:
    """A string as one YAML scalar on one line: plain when it reads back as itself
    (`database`, `Sales DB`), quoted when it would not (`true`, `2024`, `a #b`)."""
    dumped = yaml.safe_dump(value, default_flow_style=True, width=1_000_000, allow_unicode=True)
    return dumped.strip().removesuffix("...").strip()


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    # One line: a long value wrapped at the default width would continue outside its block.
    return yaml.safe_dump(value, default_flow_style=True, width=1_000_000).strip().removesuffix("...").strip()
