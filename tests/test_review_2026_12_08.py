"""Regression tests for the 2026-12-08 review of v1.0.21..main.

1: a control character in a varchar/char static-data value is CHAR(n), not NCHAR(n).
   NCHAR(n) is nchar(1), which outranks varchar, so the `+` chain became non-max
   nvarchar and was cut at 4,000 characters before the CAST to varchar(8000).
"""

from __future__ import annotations

from coop_sqlsc.data import DataColumn, render
from coop_sqlsc.objects import ObjectKey

NOTE = ObjectKey("data", "dbo", "Note")


def _values_line(sql_type: str, base: str, kind: str, value: str) -> str:
    columns = [
        DataColumn("Id", "int", "int", False, "num"),
        DataColumn("Body", base, sql_type, False, kind),
    ]
    text = render(NOTE, columns, ["Id"], [(1, value)])
    return next(line for line in text.splitlines() if line.strip().startswith("(1,")).strip()


# --- 1: control characters in varchar/char values ------------------------------------------


def test_a_varchar_value_over_4000_characters_with_a_line_break_stays_varchar():
    # 6,001 characters: over the nvarchar limit, under the varchar one. NCHAR(10)
    # would make the chain nvarchar(4000) and cut it; CHAR(10) keeps it varchar(8000).
    body = "A" * 3000 + "\n" + "B" * 3000
    line = _values_line("varchar(8000)", "varchar", "str", body)
    assert line == "(1, '" + "A" * 3000 + "' + CHAR(10) + '" + "B" * 3000 + "')"
    assert "NCHAR" not in line


def test_a_varchar_value_over_8000_characters_with_a_line_break_starts_as_varchar_max():
    body = "A" * 4000 + "\r\n" + "B" * 4001
    line = _values_line("varchar(8000)", "varchar", "str", body)
    assert line == ("(1, CAST('' AS varchar(max)) + '" + "A" * 4000 + "' + CHAR(13) + CHAR(10) + '" + "B" * 4001 + "')")


def test_a_char_column_writes_its_control_characters_as_char():
    line = _values_line("char(5)", "char", "str", "a\tb")
    assert line == "(1, 'a' + CHAR(9) + 'b')"


def test_an_nvarchar_column_still_writes_nchar():
    line = _values_line("nvarchar(50)", "nvarchar", "nstr", "a\nb")
    assert line == "(1, N'a' + NCHAR(10) + N'b')"
    long = _values_line("nvarchar(max)", "nvarchar", "nstr", "A" * 3000 + "\n" + "B" * 3000)
    assert long == "(1, CAST(N'' AS nvarchar(max)) + N'" + "A" * 3000 + "' + NCHAR(10) + N'" + "B" * 3000 + "')"
