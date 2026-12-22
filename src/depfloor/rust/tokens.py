"""Split Rust into tokens, well enough to find items and paths."""

from __future__ import annotations

import re

from ..javascript.tokens import Ranges, Token, Tokens, closing

__all__ = ["Ranges", "Token", "Tokens", "closing", "tokenize"]

MAX_SEGMENTS = 30  # of a path in a `use`

TOKEN = re.compile(
    r"""
    (?P<space>\s+ | //[^\n]*)
  | (?P<comment>/\*)
  | (?P<raw>(?:b|c)?r(?P<hashes>\#*)")
  | (?P<string>(?:b|c)?"(?:[^"\\]|\\.)*" | b?'(?:\\(?:u\{[^}\n]*\}|x..|.)|[^\\'\n])')
  | (?P<lifetime>'[^\W\d]\w*)
  | (?P<name>(?:r\#)?[^\W\d]\w*)
  | (?P<number>\d[\w]*(?:\.\d[\w]*)?)
  | (?P<sign>:: | -> | => | .)
    """,
    re.VERBOSE | re.DOTALL,
)
COMMENT = re.compile(r"/\*|\*/")


class TooComplexError(OSError):
    """The code has something that real code never has and that would take much memory."""


def tokenize(source: str) -> Tokens:
    tokens = Tokens()
    tokens.source = source
    position = 0
    opened: list[str] = []
    while position < len(source):
        match = TOKEN.match(source, position)
        if not match:  # Cannot happen; "." matches everything.
            break
        start, position = position, match.end()
        kind = match.lastgroup or "sign"
        if match["comment"]:
            depth = 1
            while depth:
                bracket = COMMENT.search(source, position)
                if not bracket:
                    tokens.reliable = False
                    return tokens
                depth += 1 if bracket[0] == "/*" else -1
                position = bracket.end()
            continue
        if match["raw"]:
            end = source.find('"' + match["hashes"], position)
            if end < 0:
                tokens.reliable = False
                return tokens
            position = end + 1 + len(match["hashes"])
            tokens.append(Token("string", source[start:position], start))
            continue
        if kind == "space":
            continue
        text = match[0]
        if kind == "name":
            text = text.removeprefix("r#")
        elif kind == "sign" and text in "([{":
            opened.append({"(": ")", "[": "]", "{": "}"}[text])
        elif text in "\"'":  # It has no end. Looking for more would take forever.
            tokens.reliable = False
            return tokens
        elif kind == "sign" and text in ")]}" and (not opened or opened.pop() != text):
            tokens.reliable = False
        tokens.append(Token(kind, text, start))
    tokens.reliable &= not opened
    return tokens


def use_tree(tokens: Tokens, index: int) -> tuple[list[tuple[tuple[str, ...], str, int]], int]:
    """The ``(path, local name, token)`` of each import in ``use a::{b as c, d::*};``.

    ``index`` is the first token after ``use``. The name of a glob import is ``*``.
    Returns the index of the semicolon, too.
    """
    found: list[tuple[tuple[str, ...], str, int]] = []
    stack: list[tuple[str, ...]] = []
    prefix: tuple[str, ...] = ()
    path: tuple[str, ...] = ()
    position = index
    last = index

    def finish(name: str | None = None) -> None:
        if path == prefix and stack:
            return  # After a closing brace, or nothing between commas.
        full = path[:-1] if path[-1:] == ("self",) and len(path) > 1 else path
        if full:
            found.append((full, name or full[-1], last))

    done = False
    if index < len(tokens) and tokens[index].text == "::":
        path = ("::",)  # surely another crate
    while index < len(tokens):
        text = tokens[index].text
        if text == ";":
            break
        if text == "{":
            stack.append(prefix)
            prefix = path
            done = False
        elif text == "}":
            if not done:
                finish()
            done = True
            prefix = stack.pop() if stack else ()
            path = prefix
        elif text == ",":
            if not done:
                finish()
            done = False
            path = prefix
        elif text == "as" and index + 1 < len(tokens):
            finish(tokens[index + 1].text)
            done = True
            index += 1
        elif text == "*":
            found.append((path, "*", index))
            done = True
        elif tokens[index].kind == "name":
            is_variable = tokens[index - 1].text == "$" and text != "crate"  # of a macro
            path = (*path, f"${text}" if is_variable else text)
            if len(path) > MAX_SEGMENTS:
                raise TooComplexError(f"a path has more than {MAX_SEGMENTS} parts")
            last = index
        elif text not in ("::", "$"):
            break
        index += 1
    if not done and index > position:
        finish()
    return found, index
