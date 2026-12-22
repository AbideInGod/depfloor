"""Does a Whitespace program use commands that are newer than the version it is for?

Version 0.3 added two, says https://web.archive.org/web/2015/http://compsoc.dur.ac.uk/whitespace/.
Everything but spaces, tabs and line feeds is a comment, so that is where a program can say
``Whitespace-0.2``. (With a space instead of the hyphen, that would be part of the program.)
"""

from __future__ import annotations

import re
from pathlib import Path

from .api import Symbol
from .check import Finding, Result
from .metadata import ProjectError
from .usage import Usage

MAX_FILE = 4 * 1024 * 1024
DECLARED = re.compile(r"\bwhitespace-v?(\d{1,4})\.(\d{1,4})(?!\d)", re.IGNORECASE)
# Space, tab and line feed are s, t and l here. What follows is a number or label (n), or not.
COMMANDS = {
    *("ssn", "sls", "slt", "sll", "stsn", "stln"),
    *("tsss", "tsst", "tssl", "tsts", "tstt"),
    *("tts", "ttt", "tlss", "tlst", "tlts", "tltt"),
    *("lssn", "lstn", "lsln", "ltsn", "lttn", "ltl", "lll"),
}
NAMES = {"stsn": "copy", "stln": "slide"}  # added in version 0.3
STARTS = {command[:length] for command in COMMANDS for length in range(1, 5)}
LETTERS = {" ": "s", "\t": "t", "\n": "l"}


def find_programs(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    found = (p for p in root.rglob("*.ws") if p.is_file())
    return sorted(p for p in found if p.resolve().is_relative_to(root.resolve()))


def new_commands(text: str) -> list[tuple[str, int]]:
    """The commands of version 0.3, and where they are.

    Raises ``ValueError`` if this is no Whitespace. An incomplete command at the very end is
    fine: editors like to add an empty line there.
    """
    found: list[tuple[str, int]] = []
    code = [(LETTERS[m[0]], m.start()) for m in re.finditer(r"[ \t\n]", text)]
    index = 0
    while index < len(code):
        start = code[index][1]
        command = ""
        while command not in COMMANDS and command + "n" not in COMMANDS:
            if index == len(code):
                return found
            command += code[index][0]
            index += 1
            if command not in STARTS:
                line = text.count("\n", 0, start) + 1
                raise ValueError(f"line {line} has a command that Whitespace does not know")
        if command + "n" in COMMANDS:
            while index < len(code) and code[index][0] != "l":
                index += 1
            if index == len(code):
                return found
            index += 1
        if name := NAMES.get(command + "n"):
            found.append((name, start))
    return found


def check(root: Path) -> Result:
    programs = find_programs(root)
    if not programs:
        raise ProjectError("no .ws files found")
    result = Result()
    findings: dict[tuple[str, str], Finding] = {}
    for path in programs:
        try:
            data = path.read_bytes()
            if len(data) > MAX_FILE:
                raise ValueError("file is too large")
            text = data.decode("latin-1")
            used = new_commands(text)
        except (OSError, ValueError) as exc:
            result.unparsed.append((path, str(exc)))
            continue
        said = DECLARED.search(text)
        if not said:
            needs = f"it needs version {'0.3' if used else '0.2'} or newer"
            result.skipped.append((path.name, f"no comment says Whitespace-0.2 or so; {needs}"))
            continue
        declared = f"{int(said[1])}.{int(said[2])}"
        result.checked.append((path.name, declared, "0.3"))
        if (int(said[1]), int(said[2])) >= (0, 3):
            continue
        for name, position in used:
            symbol = Symbol((name,))
            finding = findings.setdefault(
                (declared, name),
                Finding("Whitespace", said[0], symbol, "too-new", declared, "0.3", "0.3", []),
            )
            line = text.count("\n", 0, position) + 1
            column = position - text.rfind("\n", 0, position)
            finding.usages.append(Usage(symbol, path, line, column))
    result.findings = list(findings.values())
    return result
