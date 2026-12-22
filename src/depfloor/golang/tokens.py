"""Split Go into tokens, with the semicolons that Go adds at the ends of lines."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

TOKEN = re.compile(
    r"""(?P<newline>\n)
    | (?P<space>[^\S\n]+)
    | (?P<comment>//[^\n]*|/\*(?:[^*]|\*(?!/))*+\*/)
    | (?P<raw>`[^`]*`)
    | (?P<string>"(?:[^"\\\n]|\\.)*+")
    | (?P<rune>'(?:[^'\\\n]|\\.)++')
    | (?P<name>[^\W\d]\w*)
    | (?P<number>\.?\d(?:[\w.]|(?<=[eEpP])[+-])*)
    | (?P<sign>:=|\.\.\.|\+\+|--|(?!/\*)[^\s\w"'`])""",
    re.VERBOSE,
)
PAIRS = {")": "(", "]": "[", "}": "{"}
KEYWORDS = {
    "case", "chan", "const", "default", "defer", "else", "for", "func", "go", "goto", "if",
    "import", "interface", "map", "package", "range", "select", "struct", "switch", "type", "var",
}  # fmt: skip


@dataclass(slots=True)
class Token:
    kind: str  # name, string, value or sign
    text: str
    position: int


@dataclass
class Tokens:
    items: list[Token] = field(default_factory=list)
    closing: dict[int, int] = field(default_factory=dict)  # from an opening bracket to its end
    reliable: bool = True

    def text(self, index: int) -> str:
        """The text of a name or a sign; empty for anything else."""
        if 0 <= index < len(self.items) and self.items[index].kind in ("name", "sign"):
            return self.items[index].text
        return ""

    def kind(self, index: int) -> str:
        return self.items[index].kind if 0 <= index < len(self.items) else ""

    def end(self, index: int) -> int:
        """The index of the bracket that closes the one at ``index``."""
        return self.closing.get(index, len(self.items))


MAX_TOKENS = 1_000_000


def tokenize(text: str) -> Tokens:
    found = Tokens()
    items = found.items
    position = 0
    while position < len(text):
        match = TOKEN.match(text, position)
        if not match or len(items) > MAX_TOKENS:
            found.reliable = False  # Too large, or a string or comment that never ends.
            break
        kind = match.lastgroup or ""
        if kind == "newline" or (kind == "comment" and "\n" in match[0]):
            if items and _ends_statement(items[-1]):
                items.append(Token("sign", ";", position))
        elif kind in ("name", "sign"):
            items.append(Token(kind, match[0], position))
        elif kind in ("raw", "string"):
            items.append(Token("string", match[0][1:-1], position))
        elif kind in ("rune", "number"):
            items.append(Token("value", "", position))
        position = match.end()
    if items and _ends_statement(items[-1]):
        items.append(Token("sign", ";", position))
    stack: list[int] = []
    for index, token in enumerate(items):
        if token.kind != "sign":
            continue
        if token.text in ("(", "[", "{"):
            stack.append(index)
        elif token.text in PAIRS:
            if not stack or items[stack[-1]].text != PAIRS[token.text]:
                found.reliable = False
                break
            found.closing[stack.pop()] = index
    found.reliable &= not stack
    return found


def _ends_statement(token: Token) -> bool:
    if token.kind == "name":
        return token.text not in KEYWORDS
    return token.kind != "sign" or token.text in (")", "]", "}", "++", "--")
