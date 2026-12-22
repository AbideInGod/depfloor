"""Split Dart into tokens, well enough to find declarations and uses of names."""

from __future__ import annotations

import re
from functools import cached_property

from ..javascript.tokens import Ranges, Token, Tokens, closing

__all__ = ["DartTokens", "Ranges", "Token", "closing", "tokenize", "uri"]

MAX_TOKENS = 1_000_000  # in a file

TOKEN = re.compile(
    r"""
    (?P<space>\s++ | //[^\n]*+)
  | (?P<comment>/\*)
  | (?P<raw>r(?=['"]))?(?P<quote>'''|\"""|'|")
  | (?P<name>[A-Za-z_$][\w$]*+)
  | (?P<number>0[xX][\da-fA-F_]++ | \d[\d_]*+(?:\.\d[\d_]*+)?+(?:[eE][+-]?\d++)?+)
  | (?P<sign>=> | == | != | <= | \.\.\.\?? | \?\.\. | \.\. | \?\. | \?\?=? | && | \|\| | .)
    """,
    re.VERBOSE | re.DOTALL | re.ASCII,
)
COMMENT = re.compile(r"/\*|\*/")
TEXT = {
    "'": re.compile(r"(?:[^\\$'\n]|\\.)*+", re.DOTALL),
    '"': re.compile(r'(?:[^\\$"\n]|\\.)*+', re.DOTALL),
    "'''": re.compile(r"(?:[^\\$']|\\.|'(?!''))*+", re.DOTALL),
    '"""': re.compile(r'(?:[^\\$"]|\\.|"(?!""))*+', re.DOTALL),
}
INSERTED = re.compile(r"\$(?:[A-Za-z_]\w*+)?", re.ASCII)
IN_TYPES = {".", ",", "?", "@", "&"}


class DartTokens(Tokens):
    @cached_property
    def angles(self) -> dict[int, int]:
        """The index of ``>`` for each ``<`` that could start a list of types."""
        found = {}
        levels: list[list[int]] = [[]]
        for index, (kind, text, _) in enumerate(self):
            if kind == "name" or (kind == "sign" and text in IN_TYPES):
                continue
            if kind != "sign":
                levels[-1].clear()
            elif text == "<":
                levels[-1].append(index)
            elif text == ">":
                if levels[-1]:
                    found[levels[-1].pop()] = index
            elif text in ("(", "[", "{"):
                if text != "(":
                    levels[-1].clear()
                levels.append([])
            elif text in (")", "]", "}"):
                if len(levels) > 1:
                    levels.pop()
            else:
                levels[-1].clear()
        return found

    def after_types(self, index: int) -> int:
        """The first token after the types in ``<...>``, if ``index`` is where those start."""
        return self.angles[index] + 1 if index in self.angles else index

    def is_at(self, index: int, *texts: str) -> bool:
        if not 0 <= index < len(self):
            return False
        kind, text, _ = self[index]
        return text in texts and kind in ("sign", "name")

    def is_name(self, index: int) -> bool:
        return 0 <= index < len(self) and self[index].kind == "name"


def uri(token: Token) -> str | None:
    """What a string of a directive says, unless it is unusual."""
    match = re.fullmatch(r"(?s)r?('''|\"\"\"|'|\")(.*)\1", token.text)
    if token.kind != "string" or not match or re.search(r"[\\\n%]", match[2]):
        return None
    return match[2]


def tokenize(source: str) -> DartTokens:
    """The parts of a string around ``${...}`` are tokens of the kind "piece"."""
    tokens = DartTokens()
    tokens.source = source
    tokens.reliable = False  # until the end is reached
    position = 0
    if source.startswith("#!"):
        position = source.find("\n") if "\n" in source else len(source)
    opened: list[tuple[str, str]] = []  # what closes a bracket, and the string that goes on
    while position < len(source):
        match = TOKEN.match(source, position)
        if not match or len(tokens) > MAX_TOKENS:
            return tokens
        start, position = position, match.end()
        if match["space"]:
            continue
        if match["comment"]:
            depth = 1
            while depth:
                mark = COMMENT.search(source, position)
                if not mark:
                    return tokens
                depth += 1 if mark[0] == "/*" else -1
                position = mark.end()
            continue
        quote = match["quote"]
        if match["raw"]:
            end = source.find(quote, position)
            if end < 0 or (len(quote) == 1 and "\n" in source[position:end]):
                return tokens
            position = end + len(quote)
            tokens.append(Token("string", source[start:position], start))
            continue
        whole = True
        if not quote:
            text = match[0]
            kind = match.lastgroup or "sign"
            if kind == "sign" and text in ("(", "[", "{"):
                opened.append(({"(": ")", "[": "]", "{": "}"}[text], ""))
            elif kind == "sign" and text in (")", "]", "}"):
                if not opened or opened[-1][0] != text:
                    return tokens
                quote = opened.pop()[1]
            tokens.append(Token(kind, text, start))
            if not quote:
                continue
            whole, start = False, position
        # The text of a string, up to its end or the next expression in it.
        while True:
            position = TEXT[quote].match(source, position).end()  # type: ignore[union-attr]
            if source.startswith(quote, position):
                position += len(quote)
                kind = "string" if whole else "piece"
                tokens.append(Token(kind, source[start:position], start))
                break
            if source.startswith("${", position):
                tokens.append(Token("piece", source[start:position], start))
                tokens.append(Token("sign", "{", position + 1))
                opened.append(("}", quote))
                position += 2
                break
            inserted = INSERTED.match(source, position)
            if not inserted:
                return tokens  # The string has no end.
            position = inserted.end()
            whole = False
    tokens.reliable = not opened
    return tokens
