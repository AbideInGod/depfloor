from __future__ import annotations

import json

import pytest

from depfloor import cli

OLD = """HAI 1.2
CAN HAS STDIO?
BTW I HAS A KITTEH ITZ A BUKKIT
OBTW
  O HAI IM KITTEH
TLDR
I HAS A VAR ITZ "I HAS A X ITZ A BUKKIT"
HOW IZ I CHEEZIN YR BURGER
  VISIBLE BURGER
IF U SAY SO
KTHXBYE
"""


@pytest.fixture
def program(tmp_path):
    def write(text: str) -> str:
        (tmp_path / "cat.lol").write_text(text, encoding="utf-8")
        return str(tmp_path / "cat.lol")

    return write


def test_old_programs_are_fine(program):
    assert cli.main([program(OLD)]) == 0


@pytest.mark.parametrize(
    ("line", "feature"),
    [
        ("I HAS A KITTEH ITZ A BUKKIT", "BUKKIT"),
        ("I HAS A X ITZ A NUMBR", "ITZ A"),
        ("I HAS A X ITZ LIEK A KITTEH", "ITZ LIEK A"),
        ("O HAI IM KITTEH", "O HAI IM"),
        ("VISIBLE KITTEH'Z NAME", "'Z"),
        ("KITTEH HAS A NAME ITZ 1", "HAS A (on a BUKKIT)"),
        ("VISIBLE SRS X", "SRS"),
    ],
)
def test_new_features(program, capsys, line, feature):
    assert cli.main([program(f"HAI 1.2\n{line}\nKTHXBYE\n"), "--format", "json"]) == 1
    findings = json.loads(capsys.readouterr().out)["findings"]
    assert [f["symbol"] for f in findings] == [feature]
    assert findings[0]["usages"][0]["line"] == 2
    assert findings[0]["usages"][0]["path"] == "cat.lol"


def test_fix(program, capsys):
    path = program("HAI 1.2 BTW HAI 1.2\nI HAS A X ITZ A BUKKIT\nKTHXBYE\n")
    assert cli.main([path, "--fix"]) == 0
    with open(path, encoding="utf-8") as file:
        assert file.readline() == "HAI 1.3 BTW HAI 1.2\n"
    assert "HAI 1.2 -> HAI 1.3" in capsys.readouterr().out


def test_no_version_is_not_a_pass(program):
    assert cli.main([program("HAI\nKTHXBYE\n")]) == 2
