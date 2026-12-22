"""List the classes that Kotlin code imports, and the static members of those from Java.

A name in Kotlin can also be a function, a property or another name for a type. Of an import
such as ``a.b.name``, only those that begin with a capital letter are looked at.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator
from pathlib import Path

from ..files import line_starts, read_source
from ..pinned import Name
from ..usage import Usage
from .usage import IGNORE, MAX_FILE, MAX_NAME, MAX_TOKENS, Token

CODE = re.compile(
    r"""(?P<skip>[^\S\n]++|//[^\n]*+|\#![^\n]*+)
    | (?P<line>\n)
    | (?P<comment>/\*)
    | (?P<raw>\"\"\")
    | (?P<string>")
    | (?P<text>'(?:[^'\\\n]|\\.)*+'?)
    | (?P<name>[^\W\d]\w*+|`[^`\n]++`)
    | (?P<number>\d\w*+)
    | (?P<sign>::|->|.)""",
    re.VERBOSE | re.DOTALL,
)
COMMENT = re.compile(r"/\*|\*/")
# Up to the end or to an expression in it.
STRING = re.compile(r'(?:[^"\\$\n]|\\.|\$(?!\{))*+("|\$\{|)', re.DOTALL)
RAW = re.compile(r'(?:[^"$]|\$(?!\{)|"(?!""))*+("{3,}+|\$\{|)')
DECLARED = {"class", "interface", "object", "typealias", "val", "var", "fun"}
BODY = DECLARED | {"{"}


class KotlinName(Name):
    """A name in Kotlin, which can mean more than in Java. It is never equal to one of Java."""


def tokenize(text: str) -> list[Token]:
    """Without comments and texts, but with what is in the ``${}`` of a text.

    Raises ``OSError`` if there are too many.
    """
    found: list[Token] = []
    open_: list[str] = []  # brackets, and texts that go on after the end of a bracket
    position, inside = 0, ""  # the kind of text
    while position < len(text):
        if inside:
            match = (RAW if inside == "raw" else STRING).match(text, position)
            if not match:
                break  # This cannot happen, as both can be empty.
            position = match.end()
            if match[1] == "${":
                open_.append(inside)
                found.append(Token("sign", "(", position))
            else:
                found.append(Token("text", "", position))
            inside = ""
        else:
            match = CODE.match(text, position)
            if not match:
                break  # Nor this.
            kind, word = match.lastgroup or "", match[0]
            start, position = position, match.end()
            if kind == "comment":
                position = _after_comment(text, position)
            elif kind in ("raw", "string"):
                inside = kind
            elif word == "}" and open_ and (before := open_.pop()):
                inside = before
                found.append(Token("sign", ")", start))
            elif kind != "skip":
                if word == "{":
                    open_.append("")
                found.append(Token(kind, word.strip("`"), start))
        if len(found) + len(open_) > MAX_TOKENS:
            raise OSError("file is too large")
    return found


def _after_comment(text: str, position: int) -> int:
    """Comments can contain comments."""
    depth = 1
    for match in COMMENT.finditer(text, position):
        depth += 1 if match[0] == "/*" else -1
        if not depth:
            return match.end()
    return len(text)


def read_file(path: Path) -> list[Usage]:
    text = read_source(path, MAX_FILE).decode("utf-8-sig", "replace")
    starts, lines = line_starts(text), text.split("\n")
    ignored: dict[int, bool] = {}
    found = []
    for name, position in dict.fromkeys(find(tokenize(text))):
        line = bisect_right(starts, position)
        if line not in ignored:
            ignored[line] = bool(IGNORE.match(lines[line - 1]))
        found.append(Usage(name, path, line, position - starts[line - 1] + 1, ignored[line]))
    return found


def find(tokens: list[Token]) -> Iterator[tuple[KotlinName, int]]:
    """What is imported, and what is used of it."""
    imported: dict[str, str] = {}  # as it is called here -> full name
    index, end, size = 0, 0, len(tokens)
    while index < size and tokens[index].text not in BODY:
        first = index == 0 or tokens[index - 1].text in ("\n", ";")
        index += 1
        if not first or tokens[index - 1].text != "import":
            continue
        start = index
        while index < size and tokens[index].text not in ("\n", ";"):
            index += 1
        end = index
        words = [token.text for token in tokens[start:index]]
        called = ""
        if len(words) > 2 and words[-2] == "as":
            called = words[-1]
            words = words[:-2]
        parts = words[::2]
        if len(parts) < 2 or any(dot != "." for dot in words[1::2]) or len(words) % 2 == 0:
            continue
        if sum(map(len, parts)) + len(parts) > MAX_NAME:
            continue
        position, last = tokens[start].position, parts.pop()
        owner = ".".join(parts)
        if parts[-1][:1].isupper() and len(parts) > 1:
            # A class in a class, or a member of one.
            yield KotlinName(owner), position
            if last != "*":
                yield KotlinName(owner, last), position
        elif last[:1].isupper():
            yield KotlinName(f"{owner}.{last}"), position
        if last[:1].isupper():
            imported[called or last] = f"{owner}.{last}"
    rest = [token for token in tokens[end:] if token.kind != "line"]
    yield from _members(rest, imported)


def _members(tokens: list[Token], imported: dict[str, str]) -> Iterator[tuple[KotlinName, int]]:
    texts = [*(token.text for token in tokens), "", "", "", ""]
    kinds = [*(token.kind for token in tokens), "", "", "", ""]
    hidden = set(_hidden(texts, set(imported)))
    for place, token in enumerate(tokens):
        full = imported.get(token.text)
        # What is before it, as in x.Name, this@Name or ::Name, makes it something else.
        if not full or token.text in hidden or place and texts[place - 1] in (".", "@", "::"):
            continue
        member = texts[place + 2]
        if texts[place + 1] != "." or kinds[place + 2] != "name" or len(member) > MAX_NAME:
            continue
        yield KotlinName(full, member), token.position
        after = texts[place + 4]
        if texts[place + 3] == "." and kinds[place + 4] == "name" and len(after) <= MAX_NAME:
            # Only counts if the member is a class.
            yield KotlinName(f"{full}.{member}", after), token.position


def _hidden(texts: list[str], known: set[str]) -> Iterator[str]:
    """Names that may also stand for something else in this file, such as a variable."""
    has_enum = "enum" in texts
    generic = 0  # how many < are open after ``fun`` or the name of a class
    for place in range(len(texts) - 4):
        name, before, after = texts[place], texts[place - 1] if place else "", texts[place + 1]
        if name == "<" and (generic or before in DECLARED or texts[place - 2] in DECLARED):
            generic += 1
        elif name in (">", "(", "{") and generic:
            generic = generic - 1 if name == ">" else 0
        if name not in known:
            continue
        if (
            generic
            or before in DECLARED
            or after in (":", "->", "in", "=")
            or (before in ("{", "(", ",") and after == ",")
            or (before == "," and after == ")")  # val (a, Name) = ...
            or (has_enum and before in ("{", ",", ")") and after in (",", ";", "(", "{", "}"))
        ):
            yield name
