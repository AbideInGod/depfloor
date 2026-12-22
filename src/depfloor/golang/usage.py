"""List what Go code uses from the packages that it imports."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from ..pinned import Name
from ..usage import Usage
from .module import group, statements
from .project import IGNORE
from .tokens import Tokens, tokenize

MAX_FILE = 4 * 1024 * 1024
STATEMENTS = {"for", "switch", "select", "if", "goto", "return", "break", "continue", "{", "}", ";"}


@dataclass
class Import:
    path: str
    alias: str | None
    position: int


@dataclass
class GoFile:
    path: Path
    text: str
    tokens: Tokens
    imports: list[Import] = field(default_factory=list)


def read_file(path: Path) -> GoFile:
    data = path.read_bytes()
    if len(data) > MAX_FILE:
        raise OSError("file is too large")
    text = data.decode("utf-8-sig", "replace")
    tokens = tokenize(text)
    if not tokens.reliable:
        raise OSError("cannot be read reliably")
    found = GoFile(path, text, tokens)
    for index in statements(tokens, 0, len(tokens.items)):
        if tokens.text(index) == "import":
            for start in group(tokens, index + 1):
                alias = tokens.text(start) or None
                item = start + (alias is not None)
                if tokens.kind(item) == "string":
                    token = tokens.items[item]
                    found.imports.append(Import(token.text, alias, token.position))
        elif tokens.text(index) not in ("package", ""):
            break  # Imports come first.
    return found


def find_usages(file: GoFile, called: Callable[[str], str | None]) -> Iterator[Usage]:
    """``called`` tells the name of a package, or None if it is not to be checked."""
    starts = [0]
    for line in file.text.split("\n"):
        starts.append(starts[-1] + len(line) + 1)

    @cache
    def is_ignored(line: int) -> bool:
        text = file.text[starts[line - 1] : starts[line] - 1]
        return "depfloor" in text and bool(IGNORE.search(text))

    def usage(name: Name, position: int) -> Usage:
        line = bisect_right(starts, position)
        column = position - starts[line - 1] + 1
        return Usage(name, file.path, line, column, is_ignored(line))

    packages: dict[str, str] = {}
    for item in file.imports:
        name = called(item.path)
        if name is None:
            continue
        yield usage(Name(item.path), item.position)
        if item.alias not in ("_", "."):
            packages[item.alias or name] = item.path
    if not packages:
        return
    tokens = file.tokens
    hidden = _variables(tokens, packages.keys())
    for index, token in enumerate(tokens.items):
        if token.kind != "name" or token.text not in packages or token.text in hidden:
            continue
        member = tokens.text(index + 2)
        before = tokens.text(index - 1)
        if before == "." or tokens.text(index + 1) != "." or not member[:1].isupper():
            continue
        path = packages[token.text]
        yield usage(Name(path, member), token.position)
        # In []pkg.T{A: 1}, A is not a field but an index, and `func() pkg.T {` begins a body.
        before = tokens.text(index - 2) if before == "*" else before
        if before not in ("]", ")") and tokens.text(index + 3) == "{":
            for field_name, position in _keys(file, index + 3):
                yield usage(Name(path, member, field_name), position)


def _keys(file: GoFile, index: int) -> Iterator[tuple[str, int]]:
    """The names in ``{A: 1, B: 2}``, but no labels, as in ``{ A: for {} }``."""
    tokens = file.tokens
    position, end = index + 1, tokens.end(index)
    while position < end:
        text = tokens.text(position)
        if (
            tokens.kind(position) == "name"
            and text[0].isupper()
            and tokens.text(position + 1) == ":"
            and tokens.text(position - 1) in ("{", ",")
            and position + 2 < len(tokens.items)
            and tokens.text(position + 2) not in STATEMENTS
            and "\n"
            not in file.text[
                tokens.items[position + 1].position : tokens.items[position + 2].position
            ]
        ):
            yield text, tokens.items[position].position
        position = tokens.end(position) + 1 if text in ("(", "[", "{") else position + 1


def _variables(tokens: Tokens, names: object) -> set[str]:
    """Which names of packages also stand for something else, such as a parameter."""
    found = set()
    known = set(names)  # type: ignore[call-overload]
    struct_ends: list[int] = []
    for index, token in enumerate(tokens.items):
        while struct_ends and index >= struct_ends[-1]:
            struct_ends.pop()
        if token.text == "struct" and tokens.text(index + 1) == "{":
            struct_ends.append(tokens.end(index + 1))
        elif token.kind == "name" and token.text in known and not struct_ends:
            after = tokens.text(index + 1)
            is_import = tokens.kind(index + 1) == "string"
            if tokens.text(index - 1) != "." and after not in (".", ":") and not is_import:
                found.add(token.text)
    return found
