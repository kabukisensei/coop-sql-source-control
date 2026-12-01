"""How a .sql file's bytes become text.

SSMS saves "Unicode" as UTF-16 with a byte order mark, and UTF-8 with or without
one. Anything else is not guessed: a replacement character would be deployed as
the text of the file.
"""

from __future__ import annotations

from pathlib import Path


class SqlEncodingError(Exception):
    """A .sql file is not UTF-8 or UTF-16 with a byte order mark.

    `paths` are the files, relative to the scripts folder or the repository, that
    could not be decoded. The message names each of them.
    """

    def __init__(self, paths: list[str]):
        self.paths = sorted(paths)
        if not self.paths:
            message = "a file is not UTF-8/UTF-16 and was not read"
        elif len(self.paths) == 1:
            message = f"{self.paths[0]} is not UTF-8/UTF-16 and was not read"
        else:
            message = "These files are not UTF-8/UTF-16 and were not read: " + ", ".join(self.paths)
        super().__init__(message)


def decode_sql(data: bytes) -> str:
    """A .sql file's text: UTF-16 when it starts with a UTF-16 byte order mark (SSMS
    saves that way), else UTF-8 with or without its mark. Nothing is replaced: bytes
    that do not decode raise UnicodeDecodeError, so the caller reports the file as
    not UTF-8/UTF-16 rather than as text that lost characters."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def read_sql(path: Path, where: str) -> str:
    """The text of one .sql file. `where` is the path named when it cannot be decoded."""
    data = path.read_bytes()
    try:
        return decode_sql(data)
    except UnicodeDecodeError as exc:
        raise SqlEncodingError([where]) from exc
