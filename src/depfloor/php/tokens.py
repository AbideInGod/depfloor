"""Split PHP into tokens, without comments and without the HTML around it."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field

NAME = r"[A-Za-z_\x80-\U0010ffff][\w\x80-\U0010ffff]*"
TOKEN = re.compile(
    rf"""(?P<space>\s+)
    | (?P<comment>(?://|\#(?!\[))(?:(?!\?>)[^\r\n])*|/\*(?:.|\n)*?(?:\*/|\Z))
    | (?P<close>\?>)
    | (?P<heredoc><<<[ \t]*(?P<quote>["']?)(?P<label>{NAME})(?P=quote)[ \t]*\r?\n)
    | (?P<variable>\${NAME})
    | (?P<name>\\?{NAME}(?:\\{NAME})*)
    | (?P<number>\d[\w.]*)
    | (?P<single>'(?:[^'\\]|\\(?:.|\n))*')
    | (?P<sign>\?->|->|::|=>|\.\.\.|\#\[|[^\s\w'])""",
    re.VERBOSE,
)
OPEN = re.compile(r"<\?(?:php\b|=)", re.IGNORECASE)
MAX_NAME = 300  # characters; imports and namespaces can repeat a name many times
MAX_NESTED = 50  # strings in code in strings
PAIRS = {")": "(", "]": "[", "}": "{"}


@dataclass(slots=True)
class Token:
    kind: str  # name, variable, number, string or sign
    text: str  # of a string: what is in the quotes
    position: int


@dataclass
class Tokens:
    items: list[Token] = field(default_factory=list)
    closing: dict[int, int] = field(default_factory=dict)  # from an opening bracket to its end
    reliable: bool = True

    def text(self, index: int) -> str:
        """The text of a name, a variable or a sign; empty for anything else."""
        if 0 <= index < len(self.items) and self.items[index].kind != "string":
            return self.items[index].text
        return ""

    def kind(self, index: int) -> str:
        return self.items[index].kind if 0 <= index < len(self.items) else ""

    def end(self, index: int) -> int:
        """The index of the bracket that closes the one at ``index``."""
        return self.closing.get(index, len(self.items))


def tokenize(text: str) -> Tokens:
    found = Tokens()
    position = 0
    while opening := OPEN.search(text, position):
        position = _read(text, opening.end(), found)
    stack: list[int] = []
    for index, token in enumerate(found.items):
        if token.kind != "sign":
            continue
        if token.text in ("(", "[", "{", "#["):
            stack.append(index)
        elif token.text in PAIRS:
            if not stack or found.items[stack[-1]].text[-1] != PAIRS[token.text]:
                found.reliable = False
                break
            found.closing[stack.pop()] = index
    found.reliable &= not stack
    return found


def _read(text: str, position: int, found: Tokens) -> int:
    """Add what is between ``<?php`` and ``?>``, and return where that ends."""
    while position < len(text):
        if text[position] in '"`':
            end = _skip_quoted(text, position)
            found.items.append(Token("string", text[position + 1 : end - 1], position))
            found.reliable &= end <= len(text)
            position = end
            continue
        match = TOKEN.match(text, position)
        if not match:
            found.reliable = False  # A quote that is never closed.
            return len(text)
        kind = match.lastgroup
        if kind == "comment" and re.match(r"/\*(?!(?:.|\n)*\*/)", match[0]):
            found.reliable = False
        if kind == "close":
            found.items.append(Token("sign", ";", position))
            return match.end()
        if match["heredoc"]:
            ending = re.compile(rf"^[ \t]*{match['label']}\b", re.MULTILINE)
            end_match = ending.search(text, match.end())
            if not end_match:
                found.reliable = False
                return len(text)
            content = text[match.end() : end_match.start()]
            found.items.append(Token("string", content, position))
            position = end_match.end()
            if re.match(r"\s*__halt_compiler", text[position : position + 40]):
                return len(text)
            continue
        if kind == "single":
            found.items.append(Token("string", match[0][1:-1].replace("\\\\", "\\"), position))
        elif kind in ("variable", "name", "number", "sign"):
            if match[0].lower() == "__halt_compiler":
                return len(text)
            found.reliable &= len(match[0]) <= MAX_NAME
            found.items.append(Token(kind, match[0][:MAX_NAME], position))
        position = match.end()
    return position


def _skip_quoted(text: str, start: int, nested: int = 0) -> int:
    """The position after a string that may have code, which may have strings, in it."""
    if nested > MAX_NESTED:
        return len(text) + 1
    quote = text[start]
    stop = re.compile(rf"\\(?:.|\n)|\{{\$|\$\{{|{quote}")
    position = start + 1
    while match := stop.search(text, position):
        position = match.end()
        if match[0] == quote:
            return position
        if match[0] in ("{$", "${"):
            position = _skip_code(text, position, nested)
    return len(text) + 1


def _skip_code(text: str, position: int, nested: int) -> int:
    """The position after the ``}`` that ends the code in a string."""
    depth = 1
    piece = re.compile(r"""[{}"]|'(?:[^'\\]|\\(?:.|\n))*'""")
    while match := piece.search(text, position):
        position = match.end()
        if match[0] == '"':
            position = _skip_quoted(text, match.start(), nested + 1)
        elif match[0] == "{":
            depth += 1
        elif match[0] == "}":
            depth -= 1
            if not depth:
                break
    return position


def line_starts(text: str) -> list[int]:
    return [0, *(m.end() for m in re.finditer(r"\n", text))]


def place(starts: list[int], position: int) -> tuple[int, int]:
    """The line and the column, counted from 1."""
    line = bisect_right(starts, position)
    return line, position - starts[line - 1] + 1
