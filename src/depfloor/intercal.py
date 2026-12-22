"""PLEASE NOTE: does an INTERCAL program need a newer INTERCAL than the one it is for?

The versions are those in https://www.catb.org/~esr/intercal/ick.htm. A program says what it
is for in a comment: ``PLEASE NOTE INTERCAL-72`` or ``PLEASE NOTE C-INTERCAL 0.24``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from .api import Symbol
from .check import Finding, Result
from .metadata import ProjectError
from .usage import Usage

MAX_FILE = 4 * 1024 * 1024
SUFFIXES = {".i", ".3i", ".4i", ".5i", ".6i", ".7i"}
DECLARED = re.compile(
    r"\bNOTE:?\s{1,9}(?:THIS\s{1,9}IS\s{1,9}|FOR\s{1,9})?"
    r"(INTERCAL-72|C-INTERCAL[ -]0\.(\d{1,4}))\b"
)
IDENTIFIER = re.compile(
    r"\b(?:(?P<maybe>MAYBE)\b\s{0,9}(?:PLEASE\s{0,9}DO|PLEASE|DO)?|PLEASE\s{0,9}DO|PLEASE|DO)"
    r"(?![A-MO-Z])\s{0,9}(?P<no>NOT|N'T)?\s{0,9}(?:%\s?\d+\s{0,9})?"
)
TARGET = r"(?P<label>\(\d+\))|(?P<gerund>[A-Z]+ING\b)|[.:,;#'\"]"
STATEMENT = re.compile(
    r"[.:,;][\d'\".:#]|\(\d+\)\s*NEXT\b"
    r"|(?:FORGET|RESUME|STASH|RETRIEVE|IGNORE|REMEMBER|WRITE\s+IN|READ\s+OUT)\b\s*[.:,;#'\"]"
    r"|(?:ABSTAIN|REINSTATE)\b[^\n]*(?:\(\d+\)|ING\b)|GIVE\s+UP\b"
    rf"|(?:COME|NEXT)\s+FROM\s*(?:{re.sub(r'[?]P<[a-z]+>', '?:', TARGET)})"
)
JUMP = re.compile(rf"(?P<word>COME|NEXT)\s+FROM\s*(?:{TARGET})")
# A whole array, not an element such as ,1 SUB #1, stands for text.
TEXT = re.compile(
    r"(?:READ\s+OUT|WRITE\s+IN)\b(?:[^+]*\+)*\s*,\s*\d+\s*(?:\+|$|ONCE\b|AGAIN\b|\(\d+\)\s*$)"
)
# Statements of their own, and what can be a part of any other statement.
NEW_STATEMENTS = {
    "TRY AGAIN": (25, r"TRY\s+AGAIN\s*$"),
    "GO BACK": (25, r"GO\s+BACK\b\s*(?:ONCE|AGAIN)?\s*(?:\(\d+\)\s*)?$"),
    "GO AHEAD": (25, r"GO\s+AHEAD\b\s*(?:ONCE|AGAIN)?\s*(?:\(\d+\)\s*)?$"),
    "ABSTAIN (computed)": (25, r"ABSTAIN\s*[.:,;#'\"][^\n]*?\bFROM\b"),
    "PIN": (26, r"PIN\s*[.:]\d"),
    "CREATE": (28, r"CREATE\s*(?:\(\d+\)|[.:,;#'\"])"),
}
NEW_PARTS = {
    "ONCE": (25, r"\bONCE\s*(?:\(\d+\)\s*)?$"),
    "AGAIN": (25, r"\bAGAIN\s*(?:\(\d+\)\s*)?$"),
    "operand overloading": (26, r"[.:,;]\d+\s*/\s*[.:,;#'\"]"),
    "WHILE": (27, r"\bWHILE\b"),
}


def looks_right(path: Path) -> bool:
    """Whether it can be INTERCAL: other tools use the ending ``.i``, too."""
    if path.suffix not in SUFFIXES:
        return False
    try:
        with path.open("rb") as handle:
            start = handle.read(65536)
    except OSError:
        return False
    return bool(re.search(rb"\b(?:PLEASE|DO)\b", start) and re.search(rb"<-|GIVE\s+UP", start))


def find_programs(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    found = (p for p in root.rglob("*.*i") if p.resolve().is_relative_to(root.resolve()))
    return sorted(p for p in found if looks_right(p))


def new_features(text: str) -> Iterator[tuple[str, int, int]]:
    """What INTERCAL-72 lacks, the version 0.x of C-INTERCAL that added it, and where it is."""
    starts = list(IDENTIFIER.finditer(text))
    for number, match in enumerate(starts, 1):
        end = starts[number].start() if number < len(starts) else len(text)
        body = text[match.end() : end]
        jump = JUMP.match(body)
        if jump and jump["word"] == "NEXT":
            yield "NEXT FROM", 26, match.start()
        elif jump and jump["gerund"]:
            yield "COME FROM (a gerund)", 26, match.start()
        elif jump:
            is_label = jump["label"] is not None
            name = "COME FROM" if is_label else "COME FROM (computed)"
            yield name, 5 if is_label else 25, match.start()
        known = [n for n, (_, pattern) in NEW_STATEMENTS.items() if re.match(pattern, body)]
        for name in known:
            yield name, NEW_STATEMENTS[name][0], match.start()
        # Anything else is a comment, unless it is executed.
        if not known and not STATEMENT.match(body):
            continue
        if match["maybe"]:
            yield "MAYBE", 25, match.start()
        if TEXT.match(body):
            yield "text input and output", 7, match.start()
        for name, (version, pattern) in NEW_PARTS.items():
            if known != ["TRY AGAIN"] and (part := re.search(pattern, body)):
                yield name, version, match.end() + part.start()


def check(root: Path) -> Result:
    programs = find_programs(root)
    if not programs:
        raise ProjectError("DO YOU EXPECT ME TO FIGURE THIS OUT? No INTERCAL programs found")
    result = Result()
    findings: dict[tuple[str, str], Finding] = {}
    for path in programs:
        try:
            data = path.read_bytes()
            if len(data) > MAX_FILE:
                raise ValueError("file is too large")
        except (OSError, ValueError) as exc:
            result.unparsed.append((path, str(exc)))
            continue
        text = data.decode("latin-1").replace("\r\n", "\n")
        used = list(new_features(text))
        if path.suffix != ".i":
            used.insert(0, (f"TriINTERCAL ({path.suffix})", 7, 0))
        said = DECLARED.search(text)
        if not said:
            newest = max(used, key=lambda feature: feature[1], default=None)
            needs = f"C-INTERCAL 0.{newest[1]}, for {newest[0]}" if newest else "INTERCAL-72"
            reason = f"it does not NOTE which INTERCAL it is for; it needs at least {needs}"
            result.skipped.append((path.name, reason))
            continue
        # INTERCAL-72 is older than every version of C-INTERCAL.
        minor = int(said[2]) if said[2] else 0
        name = "C-INTERCAL" if said[2] else "INTERCAL"
        declared = f"0.{minor}" if said[2] else "72"
        result.checked.append((path.name, said[1], "C-INTERCAL 0.28"))
        for feature, version, position in used:
            if version <= minor:
                continue
            added = f"0.{version}" if said[2] else f"C-INTERCAL 0.{version}"
            symbol = Symbol((feature,))
            finding = findings.setdefault(
                (said[1], feature),
                Finding(name, said[1], symbol, "too-new", declared, added, added, []),
            )
            line = text.count("\n", 0, position) + 1
            column = position - text.rfind("\n", 0, position)
            finding.usages.append(Usage(symbol, path, line, column))
    result.findings = list(findings.values())
    return result
