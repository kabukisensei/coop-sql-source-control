"""Propose a single insertion into an existing config. Never serialize the old document."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
from codecs import BOM_UTF8
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import config
from .config import ConfigError
from .connect import scrub_secrets


@dataclass(frozen=True)
class Proposal:
    line: int
    text: str
    candidate: bytes
    problem: str = ""

    def fields(self) -> dict[str, Any]:
        return {"line": self.line, "proposal": self.text}


def fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_text(value: str) -> None:
    if not value.strip() or not value.isprintable() or value != value.strip():
        raise ConfigError("Use a nonempty value without control characters or surrounding spaces.")
    if scrub_secrets(value) != value or re.search(r"(?i)\b(?:pwd|password)\s*=", value):
        raise ConfigError("Do not put credentials in a target setting.")


def new_entry(name: str, **values: Any) -> dict[str, Any]:
    entry = {k: v for k, v in values.items() if v is not None and v is not False}
    for value in entry.values():
        if isinstance(value, str):
            validate_text(value)
    target = config.build_target(name, entry)
    if target.auth == "entra-interactive" and not target.user:
        raise ConfigError("For targets add, entra-interactive needs --user. For Azure CLI sign-in use --auth entra.")
    if target.auth == "entra":
        entry["auth"] = target.auth
    return entry


def _plain_mapping(node: yaml.Node) -> bool:
    if not isinstance(node, yaml.MappingNode) or node.flow_style:
        return False
    keys = [key for key, _ in node.value]
    return all(key.tag == "tag:yaml.org,2002:str" for key in keys) and len({k.value for k in keys}) == len(keys)


def _same(left: Any, right: Any) -> bool:
    # Python's ordinary equality would quietly accept a boolean in place of an integer.
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        keys = {(type(key), key) for key in left}
        return keys == {(type(key), key) for key in right} and all(_same(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right, strict=True))
    return left == right


def _insert(lines: list[str], index: int, addition: str, bom: bytes) -> bytes:
    return bom + ("".join(lines[:index]) + addition + "".join(lines[index:])).encode("utf-8")


def propose(path: Path, original: bytes, name: str, entry: dict[str, Any] | None) -> Proposal:
    """Insert just below the block header, or immediately before targets for a new locks block."""
    validate_text(name)
    text = original.decode("utf-8-sig")
    bom = BOM_UTF8 if original.startswith(BOM_UTF8) else b""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    raw = yaml.safe_load(text)
    if not isinstance(raw, dict) or not isinstance(root, yaml.MappingNode):
        raise ConfigError("sqlsc.yml must contain a mapping of settings.")
    section = "targets" if entry is not None else "locks"
    for setting in ("targets", "locks"):
        if raw.get(setting) is not None and not isinstance(raw[setting], dict):
            change = {name: entry} if entry is not None else {"target": name}
            fragment = yaml.safe_dump({section: change}, sort_keys=False, allow_unicode=True)
            return Proposal(
                1, fragment, original, f"Expected a block mapping for {setting}. Merge these settings by hand."
            )
    cfg = config.load(config_path=path, config_text=text)
    if entry is not None:
        if name in cfg.target_names():
            raise ConfigError(f"Target '{name}' already exists. It will not be replaced.")
        change = {name: entry}
    else:
        if name not in cfg.target_names():
            raise ConfigError(f"There is no target called '{name}'.")
        if not cfg.target(name, lookup=False).caps["tables"]:
            raise ConfigError(f"Target '{name}' cannot hold the checkout table.")
        if cfg.lock_target and cfg.lock_target != name:
            raise ConfigError(f"locks.target is already '{cfg.lock_target}'. It will not be replaced.")
        change = {"target": name}

    lines = text.splitlines(keepends=True)
    blocks = {k.value: (k, v) for k, v in root.value if isinstance(k, yaml.ScalarNode)}
    problem = ""
    if not _plain_mapping(root) or any(k.start_mark.column for k, _ in root.value):
        problem = "Expected unique top-level keys in a block mapping."
    elif any(isinstance(t, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken)) for t in yaml.scan(text)):
        problem = "YAML anchors and aliases need a manual edit."
    elif "targets" not in blocks:
        problem = "The top-level targets: block is missing."
    elif any(c in text for c in "\x85\u2028\u2029"):
        problem = "Use ordinary line endings in sqlsc.yml."

    index = blocks["targets"][0].start_mark.line if "targets" in blocks else 0
    indent = 2
    for key in ("targets", "locks"):
        if key not in blocks:
            continue
        header, node = blocks[key]
        row = header.start_mark.line
        empty = isinstance(node, yaml.ScalarNode) and node.tag.endswith(":null") and node.value == ""
        if not re.fullmatch(rf"{key} *:(?:[ \t]+#.*)?[ \t]*", lines[row].rstrip("\r\n")) or not (
            empty or _plain_mapping(node)
        ):
            problem = f"Expected a simple {key}: block mapping with unique keys, not flow style or inline values."
        elif not empty and node.start_mark.column < 1:
            problem = f"Cannot detect the indentation under {key}:."
        if key == section:
            index = row + 1
            if not empty and _plain_mapping(node):
                indent = node.start_mark.column

    if entry is None and "target" in (raw.get("locks") or {}):
        if cfg.lock_target == name:
            return Proposal(index + 1, "", original, problem)
        problem = "An empty locks.target key already exists. Set its value by hand."

    ending = re.search(r"\r\n?|\n", lines[max(index - 1, 0)]) or re.search(r"\r\n?|\n", text)
    newline = ending.group() if ending else "\n"
    # Only the new fragment is serialized. PyYAML quotes ambiguous strings, including keys.
    fragment = yaml.safe_dump(change, sort_keys=False, allow_unicode=True, width=1_000_000)
    addition = "".join(" " * indent + line + newline for line in fragment.splitlines())
    if section not in blocks:
        addition = section + ":" + newline + addition
    if index and not lines[index - 1].endswith(("\n", "\r")):
        addition = newline + addition
    if scrub_secrets(addition) != addition:
        raise ConfigError("The proposed text looks like a credential. Check the target settings.")
    candidate = _insert(lines, index, addition, bom)
    if not problem:
        expected = {**raw, section: {**change, **(raw.get(section) or {})}}
        try:
            updated = candidate.decode("utf-8-sig")
            if not _same(expected, yaml.safe_load(updated)):
                problem = "Parsing the proposed YAML did not give exactly the intended change."
            else:
                config.load(config_path=path, config_text=updated)
        except (ConfigError, yaml.YAMLError, ValueError, UnicodeError):
            problem = "The proposed YAML did not pass configuration validation."
    return Proposal(index + 1, addition, candidate, problem)


def replace(path: Path, original: bytes, proposal: Proposal) -> None:
    """Validate the actual staged file too, and check for concurrent edits before replacing."""
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode) or not mode & 0o222:
        raise ConfigError("Choose a writable regular configuration file, not a link or read-only file.")
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            staged = Path(stream.name)
            stream.write(proposal.candidate)
            stream.flush()
            os.fsync(stream.fileno())
        config.load(config_path=staged)
        staged.chmod(stat.S_IMODE(mode))
        if path.is_symlink() or path.read_bytes() != original:
            raise ConfigError("The file changed during the edit. Review a fresh proposal.")
        os.replace(staged, path)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
