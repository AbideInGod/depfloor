"""List the classes and static members that Java code imports."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from ..files import read_source
from ..pinned import Name
from ..usage import Usage

MAX_FILE = 4 * 1024 * 1024
MAX_TOKENS = 1_000_000
MAX_NAME = 500
TOKEN = re.compile(
    r"""(?P<skip>\s++|//[^\r\n]*+|/\*(?:.*?\*/|.*\Z))
    | (?P<text>\"\"\"(?:[^\\"]|\\.|"(?!""))*+(?:\"\"\"|\Z)
        |"(?:[^"\\\r\n]|\\.)*+"?|'(?:[^'\\\r\n]|\\.)*+'?)
    | (?P<name>[^\W\d][\w$]*+)
    | (?P<number>\d[\w.]*+)
    | (?P<sign>::|->|.)""",
    re.VERBOSE | re.DOTALL,
)
IGNORE = re.compile(r"(?:(?!//|/\*).)*+(?://|/\*).*\bdepfloor:\s*ignore\b")
# What can stand in front of a name that is used, so that it is not the type of a variable.
KEYWORDS = {
    "return", "throw", "new", "case", "else", "do", "assert", "yield", "instanceof", "extends",
    "implements", "throws", "import", "package", "static", "final", "default", "permits",
}  # fmt: skip
ENDS = {",", ";", "(", "{", "}"}  # of the name of a constant in an enum
NOT_MEMBERS = {"class", "this", "super", "new"}


@dataclass(slots=True)
class Token:
    kind: str
    text: str
    position: int


def tokenize(text: str) -> list[Token]:
    """Raises ``OSError`` if there are too many."""
    found = []
    for match in TOKEN.finditer(text):
        kind = match.lastgroup or ""
        if kind == "skip":
            continue
        found.append(Token(kind, "" if kind == "text" else match[0], match.start()))
        if len(found) > MAX_TOKENS:
            raise OSError("file is too large")
    return found


def read_file(path: Path) -> list[Usage]:
    text = read_source(path, MAX_FILE).decode("utf-8-sig", "replace")
    starts = [0, *(m.end() for m in re.finditer(r"\n", text))]
    lines = text.split("\n")
    ignored: dict[int, bool] = {}
    found = []
    for name, position in dict.fromkeys(find(tokenize(text))):
        line = bisect_right(starts, position)
        if line not in ignored:
            ignored[line] = bool(IGNORE.match(lines[line - 1]))
        column = position - starts[line - 1] + 1
        found.append(Usage(name, path, line, column, ignored[line]))
    return found


def find(tokens: list[Token]) -> Iterator[tuple[Name, int]]:
    """What is imported, and what is used of it. Without the kind of a member."""
    texts = [token.text for token in tokens]
    texts += ["", "", ""]
    imported: dict[str, str] = {}  # as it is called here -> full name
    index, size = 0, len(tokens)
    while index < size and texts[index] not in ("class", "interface", "enum", "{"):
        if texts[index] != "import":
            index += 1
            continue
        start = index + 1
        is_static = texts[start] == "static"
        start += is_static
        end = start
        while end < size and texts[end] != ";":
            end += 1
        parts = texts[start:end:2]
        position = tokens[start].position if start < size else 0
        index = end
        if sum(map(len, parts)) + len(parts) > MAX_NAME:
            continue
        if len(parts) < 2 or any(dot != "." for dot in texts[start + 1 : end : 2]):
            continue
        if parts[-1] == "*":
            if is_static:
                yield Name(".".join(parts[:-1])), position
        elif is_static:
            yield Name(".".join(parts[:-1])), position
            yield Name(".".join(parts[:-1]), parts[-1]), position
        else:
            yield Name(".".join(parts)), position
            imported[parts[-1]] = ".".join(parts)
    hidden = set(_hidden(tokens, texts, index, set(imported)))
    for place in range(index, size):
        full = imported.get(texts[place])
        if not full or texts[place] in hidden or texts[place - 1] in (".", "::"):
            continue
        dot, member = texts[place + 1], texts[place + 2]
        if (
            dot not in (".", "::")
            or tokens[place + 2 if place + 2 < size else place].kind != "name"
        ):
            continue
        if member in NOT_MEMBERS or len(member) > MAX_NAME:
            continue
        yield Name(full, member), tokens[place].position
        after = texts[place + 4] if texts[place + 3] == "." else ""
        if after.isidentifier() and len(after) <= MAX_NAME and after not in NOT_MEMBERS:
            # Only counts if the member is a class.
            yield Name(f"{full}.{member}", after), tokens[place].position


def _hidden(tokens: list[Token], texts: list[str], start: int, known: set[str]) -> Iterator[str]:
    """Names that also stand for something else in this file, such as a variable."""
    blocks = [""]  # what each open bracket belongs to
    opened = ""
    for place in range(start, len(tokens)):
        name, before, after = texts[place], texts[place - 1], texts[place + 1]
        if name in ("{", "("):
            blocks.append(opened if name == "{" else "")
            opened = "" if name == "{" else opened
        elif name in ("}", ")") and len(blocks) > 1:
            blocks.pop()
        elif name == ";":
            blocks[-1] = ""  # The constants of an enum end here.
        elif name == "enum":
            opened = "enum"
        if name not in known:
            continue
        is_constant = blocks[-1] == "enum" and before in ("{", ",", ")") and after in ENDS
        in_lambda = after == "->" or (after == ")" and texts[place + 2] == "->")
        if (
            before in ("class", "interface", "enum", "record")
            or after == "="
            or is_constant
            or (in_lambda and before != "case")
            or (before == "(" and after == ",")
        ):
            yield name
        elif (
            (tokens[place - 1].kind == "name" and before not in KEYWORDS)
            or before in (">", "]")
            or (before == "." and texts[place - 2] == ".")  # Type... name
        ):
            while after == "[" and texts[place + 2] == "]":
                place += 2
                after = texts[place + 1]
            follows = tokens[place + 1].kind if place + 1 < len(tokens) else ""
            if follows != "name" and after not in (".", "<", "[", "(", "@", "::"):
                yield name
