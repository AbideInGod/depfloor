"""Split C# into tokens, without comments, and remember what is in ``#if``."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field

TOKEN = re.compile(
    r"""(?P<space>\s++)
    | (?P<comment>//[^\r\n]*+|/\*(?:[^*]|\*(?!/))*+(?:\*/|\Z))
    | (?P<raw>\${0,20}+"{3,}+)
    | (?P<fancy>(?:\$@|@\$|\$)")
    | (?P<verbatim>@"(?:[^"]|"")*+")
    | (?P<string>"(?:[^"\\\r\n]|\\.)*+"(?:u8)?)
    | (?P<char>'(?:[^'\\\r\n]|\\.)[^'\r\n]{0,10}')
    | (?P<name>@?[^\W\d]\w*+)
    | (?P<number>\d[\w.]*+)
    | (?P<sign>::|=>|==|!=|<=|&&|\|\||\?\?=?|->|\+\+|--|[^\s\w"'])""",
    re.VERBOSE,
)
DIRECTIVE = re.compile(r"^[ \t\ufeff]*#[ \t]*(\w+)[^\r\n]*", re.MULTILINE)
BRACKETS = {")": "(", "]": "[", "}": "{"}
MAX_NESTED = 30


@dataclass(slots=True)
class Token:
    kind: str  # name, number, string or sign
    text: str
    position: int


@dataclass
class Tokens:
    items: list[Token] = field(default_factory=list)
    closing: dict[int, int] = field(default_factory=dict)
    opening: dict[int, int] = field(default_factory=dict)
    conditional: list[tuple[int, int]] = field(default_factory=list)  # from #if to #endif
    reliable: bool = True

    def text(self, index: int) -> str:
        """Of names and signs only."""
        if 0 <= index < len(self.items) and self.items[index].kind != "string":
            return self.items[index].text
        return ""

    def is_name(self, index: int) -> bool:
        return 0 <= index < len(self.items) and self.items[index].kind == "name"

    def end(self, index: int) -> int:
        return self.closing.get(index, len(self.items))

    def in_condition(self, position: int) -> bool:
        index = bisect_right(self.conditional, (position, 1 << 62)) - 1
        return index >= 0 and position < self.conditional[index][1]


def tokenize(text: str) -> Tokens:
    found = Tokens()
    position, depth, start = 0, 0, 0
    directives = {match.start(): match for match in DIRECTIVE.finditer(text)}
    while position < len(text):
        match = TOKEN.match(text, position)
        if match and match.lastgroup == "space":
            # Directives begin a line, so there is space or nothing in front.
            position = match.end()
            line = max(text.rfind("\n", match.start(), position), match.start() - 1) + 1
            if line not in directives or text[position : position + 1] != "#":
                continue
        else:
            line = position
        if directive := directives.get(line):
            word = directive[1]
            if word == "if":
                start = line if not depth else start
                depth += 1
            elif word == "endif" and depth:
                depth -= 1
                if not depth:
                    found.conditional.append((start, line))
            position = max(directive.end(), position)
            continue
        if not match:
            found.reliable = False
            return found
        kind = match.lastgroup or ""
        end = match.end()
        if kind == "raw":
            quotes = '"' * (len(match[0]) - match[0].index('"'))
            end = text.find(quotes, match.end())
            if end < 0:
                found.reliable = False
                return found
            while text[end + len(quotes) : end + len(quotes) + 1] == '"':
                end += 1
            end += len(quotes)
        elif kind == "fancy":
            end = _skip_interpolated(text, match.end(), "@" in match[0], 0)
            if end < 0:
                found.reliable = False
                return found
        if kind in ("raw", "fancy", "verbatim", "string", "char"):
            found.items.append(Token("string", "", position))
        elif kind != "comment":
            found.items.append(Token(kind, match[0].removeprefix("@"), position))
        position = end
    if depth:
        found.conditional.append((start, len(text)))
    _pair(found)
    return found


def _pair(found: Tokens) -> None:
    stack: list[int] = []
    for index, token in enumerate(found.items):
        if token.kind != "sign":
            continue
        if token.text in ("(", "[", "{"):
            stack.append(index)
        elif token.text in BRACKETS:
            if stack and found.items[stack[-1]].text == BRACKETS[token.text]:
                start = stack.pop()
                found.closing[start], found.opening[index] = index, start
            elif not found.conditional:
                # Both branches of an #if may open what is closed once.
                found.reliable = False
                return
    found.reliable &= not stack or bool(found.conditional)


INSIDE = re.compile(r'\{\{|\}\}|\{|"|\\.', re.DOTALL)
INSIDE_VERBATIM = re.compile(r'\{\{|\}\}|\{|""|"')
IN_HOLE = re.compile(
    r"""(?P<open>[({\[])|(?P<close>[)}\]])|(?P<raw>\${0,20}+"{3,}+)|(?P<fancy>(?:\$@|@\$|\$)")
    |(?P<plain>@"(?:[^"]|"")*+"|"(?:[^"\\]|\\.)*+"|'(?:[^'\\]|\\.)[^']{0,10}')
    |(?P<comment>/\*(?:[^*]|\*(?!/))*+\*/)|(?P<unclosed>/\*|")""",
    re.VERBOSE,
)


def _skip_interpolated(text: str, position: int, verbatim: bool, nested: int) -> int:
    """The position after ``$"...{code}..."``, or -1."""
    pattern = INSIDE_VERBATIM if verbatim else INSIDE
    while nested <= MAX_NESTED and (match := pattern.search(text, position)):
        position = match.end()
        if match[0] == '"':
            return position
        if match[0] == "{":
            position = _skip_hole(text, position, nested)
            if position < 0:
                break
    return -1


def _skip_hole(text: str, position: int, nested: int) -> int:
    depth = 1
    while match := IN_HOLE.search(text, position):
        position = match.end()
        if match["open"]:
            depth += 1
        elif match["close"]:
            depth -= 1
            if not depth:
                return position
        elif match["unclosed"]:
            return -1  # To go on would mean to look for the end again and again.
        elif match["raw"]:
            quotes = match[0].lstrip("$@")
            end = text.find(quotes, position)
            if end < 0:
                return -1
            position = end + len(quotes)
        elif match["fancy"]:
            position = _skip_interpolated(text, position, "@" in match[0], nested + 1)
            if position < 0:
                return -1
    return -1


def line_starts(text: str) -> list[int]:
    return [0, *(match.end() for match in re.finditer(r"\n", text))]


def place(starts: list[int], position: int) -> tuple[int, int]:
    """The line and the column, counted from 1."""
    line = bisect_right(starts, position)
    return line, position - starts[line - 1] + 1
