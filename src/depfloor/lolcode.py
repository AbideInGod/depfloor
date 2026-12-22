"""KTHX FOR CHECKIN: does a LOLCODE program need a newer LOLCODE than it says HAI to?

The differences are taken from versions 1.2 and 1.3 of the specification at
https://github.com/justinmeza/lolcode-spec.
"""

from __future__ import annotations

import re
from pathlib import Path

from .api import Symbol
from .check import Finding, Result
from .files import line_and_column, line_starts, read_source
from .metadata import ProjectError
from .usage import Usage

MAX_FILE = 1024 * 1024
HAI = re.compile(r"^[^\S\n]*HAI[ \t]+(\d+)\.(\d+)\b", re.MULTILINE)
COMMENT_OR_STRING = re.compile(
    # Without the end of a string or comment, the rest of the file belongs to it.
    r'(?P<string>"(?::.|[^":])*+")|"(?::.|[^":])*+:?\Z'
    r"|(?:^|(?<=,))[ \t]*OBTW\b(?:.*?\bTLDR\b|.*)|\bBTW\b[^\n]*",
    re.DOTALL | re.MULTILINE,
)
IDENTIFIER = r"[A-Za-z]\w*"
# What version 1.3 added.
NEW = {
    "SRS": rf"\bSRS\b(?=[ \t]+(?:{IDENTIFIER}|\"))",
    "BUKKIT": r"\bITZ[ \t]+A[ \t]+BUKKIT\b",
    "ITZ A": r"\bITZ[ \t]+A[ \t]+(?:YARN|TROOF|NUMBR|NUMBAR|NOOB)\b",
    "ITZ LIEK A": r"\bITZ[ \t]+LIEK[ \t]+A\b",
    "O HAI IM": r"^[ \t]*O[ \t]+HAI[ \t]+IM\b",
    "'Z": rf"(?<=\w)[ \t]*'Z\b(?=[ \t]+{IDENTIFIER})",
    "HAS A (on a BUKKIT)": rf"^[ \t]*(?!I\b){IDENTIFIER}[ \t]+HAS[ \t]+A\b",
    "HOW IZ (on a BUKKIT)": rf"\bHOW[ \t]+IZ[ \t]+(?!I\b){IDENTIFIER}[ \t]+{IDENTIFIER}",
}


def find_programs(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    found = (p for pattern in ("*.lol", "*.lols") for p in root.rglob(pattern))
    # A link could lead to a file that is not part of the project.
    return sorted(p for p in found if p.resolve().is_relative_to(root.resolve()))


def _blank(match: re.Match[str]) -> str:
    """Hide comments and strings, but keep every position."""
    text = match[0]
    if match["string"]:
        return '"' + re.sub(r"[^\n]", " ", text[1:-1]) + '"'
    return re.sub(r"[^\n]", " ", text)


def find_hai(text: str) -> re.Match[str] | None:
    """Where a program says its version."""
    return HAI.search(COMMENT_OR_STRING.sub(_blank, text))


def check(root: Path) -> Result:
    programs = find_programs(root)
    if not programs:
        raise ProjectError("CAN NOT HAS .lol FILES?")
    result = Result()
    findings: dict[tuple[str, str], Finding] = {}
    for path in programs:
        try:
            source = COMMENT_OR_STRING.sub(_blank, read_source(path, MAX_FILE).decode("utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            result.unparsed.append((path, str(exc)))
            continue
        hai = HAI.search(source)
        if not hai:
            result.skipped.append((path.name, "it does not say HAI to a version"))
            continue
        declared = f"{int(hai[1])}.{int(hai[2])}"
        result.checked.append((f"{path.name} (HAI {declared})", declared, "1.3"))
        if (int(hai[1]), int(hai[2])) >= (1, 3):
            continue
        starts = line_starts(source)
        for feature, pattern in NEW.items():
            for match in re.finditer(pattern, source, re.MULTILINE):
                start = match.start() + len(match[0]) - len(match[0].lstrip())
                line, column = line_and_column(starts, start)
                symbol = Symbol((feature,))
                finding = findings.setdefault(
                    (declared, feature),
                    Finding(
                        "LOLCODE",
                        f"HAI {declared}",
                        symbol,
                        "too-new",
                        declared,
                        "1.3",
                        "1.3",
                        [],
                        "1.3",
                    ),
                )
                finding.usages.append(Usage(symbol, path, line, column))
    result.findings = list(findings.values())
    return result
