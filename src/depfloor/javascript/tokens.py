"""Split JavaScript and TypeScript into tokens, well enough to find imports.

This is not a parser. Text in JSX may confuse it for the rest of a line.
"""

from __future__ import annotations

import re
import threading
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Iterator
from functools import cached_property
from itertools import accumulate
from typing import NamedTuple

TOKEN = re.compile(
    r"""
    (?P<space>\s+ | //[^\n]* | /\*.*?(?:\*/|\Z))
  | (?P<string>"(?:[^"\\\n]|\\.)*" | '(?:[^'\\\n]|\\.)*')
  | (?P<name>[A-Za-z_$\u0080-\U0010ffff#@][\w$]*)
  | (?P<number>\.?\d[\w.]*)
  | (?P<sign>\.\.\. | => | \?\. | \?\?=? | &&=? | \|\|=? | [=!]==? | \+\+ | -- | [-+*/%&|^<>]=? | .)
    """,
    re.VERBOSE | re.DOTALL,
)
STRING_TEXT = {quote: re.compile(rf"(?:[^{quote}\\\n]|\\.)*+", re.DOTALL) for quote in "\"'"}
REGEX = re.compile(r"/(?![*/])(?:[^\\/\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[a-z]*")
# After these, a slash starts a regular expression instead of dividing.
BEFORE_REGEX = {
    "return", "typeof", "case", "in", "of", "delete", "void", "throw", "new", "else", "do",
    "await", "yield", "instanceof",
}  # fmt: skip
TEMPLATE_TEXT = re.compile(r"(?:[^`\\$]+|\\.|\$(?!\{))*+", re.DOTALL)
MODIFIERS = {"get", "set", "async", "*"}
MAX_ATTEMPTS = 50  # to find a regular expression in one line


class Token(NamedTuple):
    kind: str  # "name", "string", "number", "sign", "template" or "regex"
    text: str
    position: int

    @property
    def value(self) -> str:
        """The content of a string without escapes."""
        return self.text[1:-1]


class Tokens(list[Token]):
    """The tokens of a file, and what it takes to find their brackets quickly."""

    # Whether the file was surely split in the right places.
    reliable = True
    source = ""

    def on_new_line(self, index: int) -> bool:
        """Whether a line break comes before a token."""
        before = self[index - 1]
        end = before.position + len(before.text)
        return "\n" in self.source[end : self[index].position]

    @cached_property
    def pairs(self) -> dict[int, int]:
        """The index of the closing bracket for that of each opening one."""
        found = {}
        opened = []
        for index, token in enumerate(self):
            if token.kind == "sign" and token.text in "([{":
                opened.append(index)
            elif token.kind == "sign" and token.text in ")]}" and opened:
                found[opened.pop()] = index
        return found

    @cached_property
    def opening(self) -> dict[int, int]:
        return {end: start for start, end in self.pairs.items()}

    @cached_property
    def names(self) -> dict[str, list[int]]:
        """Where each name occurs."""
        found = defaultdict(list)
        for index, token in enumerate(self):
            if token.kind == "name":
                found[token.text].append(index)
        return dict(found)

    @cached_property
    def statements(self) -> list[int]:
        """Where ``import`` and ``export`` occur."""
        return sorted(self.names.get("import", []) + self.names.get("export", []))

    @cached_property
    def only_read(self) -> dict[tuple[str, bool], bool]:
        """Answers of the function with this name."""
        return {}


class Ranges:
    """Parts of a file, from one token to another, that can be inside of each other."""

    def __init__(self, parts: Iterable[tuple[int, int]]) -> None:
        ordered = sorted(parts)
        self.starts = [start for start, _ in ordered]
        self.ends = list(accumulate((end for _, end in ordered), max))

    def __contains__(self, index: int) -> bool:
        before = bisect_right(self.starts, index)
        return before > 0 and index <= self.ends[before - 1]


class TokenCache:
    """Keeps the tokens of the files that were used last, of all packages together."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.files: dict[tuple[int, str], Tokens] = {}
        self.size = 0
        self._lock = threading.Lock()  # as several packages are read at the same time

    def get(self, key: tuple[int, str]) -> Tokens | None:
        with self._lock:
            if key in self.files:
                self.files[key] = self.files.pop(key)  # now the latest
            return self.files.get(key)

    def add(self, key: tuple[int, str], tokens: Tokens) -> None:
        with self._lock:
            if replaced := self.files.pop(key, None):
                self.size -= len(replaced)
            self.files[key] = tokens
            self.size += len(tokens)
            while self.size > self.limit and len(self.files) > 1:
                self.size -= len(self.files.pop(next(iter(self.files))))


def tokenize(source: str) -> Tokens:
    tokens = Tokens()
    tokens.source = source
    position = 0
    unclosed: dict[str, int] = {}  # quotes that begin no string before this position
    attempts = line_end = 0
    opened: list[int] = []  # the brackets that are open, as indexes of tokens
    templates: list[int] = []  # how many were open at each "${" that is open
    while position < len(source):
        character = source[position]
        if character == "`" or (character == "}" and templates and templates[-1] == len(opened)):
            if character == "}":
                templates.pop()
                opened.pop()
                tokens.append(Token("sign", "}", position))
            tokens.append(Token("template", "``", position))
            match = TEMPLATE_TEXT.match(source, position + 1)
            position = match.end() if match else len(source)
            if source.startswith("${", position):
                opened.append(len(tokens))
                templates.append(len(opened))
                tokens.append(Token("sign", "{", position + 1))
                position += 2
            else:
                tokens.reliable &= position < len(source)
                position += 1
            continue
        if character == "/" and not source.startswith(("//", "/*"), position):
            if position >= line_end:
                attempts = 0
                line_end = _line_end(source, position)
            attempts += 1
            tokens.reliable &= attempts < MAX_ATTEMPTS
            match = REGEX.match(source, position) if attempts < MAX_ATTEMPTS else None
            if match and _may_precede_regex(tokens):
                tokens.append(Token("regex", match[0], position))
                position = match.end()
                continue
            if match and tokens[-1].text == "}" and set(match[0]) & set("\"'`(){}[]"):
                tokens.reliable = False  # After a block, this would be an expression.
        if position < unclosed.get(character, 0):
            tokens.append(Token("sign", character, position))
            position += 1
            continue
        match = TOKEN.match(source, position)
        if not match:  # Cannot happen; "." matches everything.
            break
        if character in "\"'" and match.lastgroup == "sign":
            # The other quotes up to there are all escaped, so do not look again.
            text = STRING_TEXT[character].match(source, position + 1)
            unclosed[character] = text.end() if text else position
            tokens.reliable = False
        if match.lastgroup and match.lastgroup != "space":
            if match.lastgroup == "sign" and match[0] in "([{":
                opened.append(len(tokens))
            elif match.lastgroup == "sign" and match[0] in ")]}":
                expected = {")": "(", "]": "[", "}": "{"}[match[0]]
                if opened and tokens[opened[-1]].text == expected:
                    opened.pop()
                else:
                    tokens.reliable = False
            tokens.append(Token(match.lastgroup, match[0], position))
        position = match.end()
    tokens.reliable &= not opened
    return tokens


def _line_end(source: str, position: int) -> int:
    end = source.find("\n", position)
    return end if end >= 0 else len(source)


def _may_precede_regex(tokens: Tokens) -> bool:
    if not tokens:
        return True
    token = tokens[-1]
    if token.kind == "sign":
        if token.text == ")":
            # "if (x) /y/" but "f(x) / y".
            start = _opening(tokens)
            return start > 0 and tokens[start - 1].text in ("if", "while", "for", "with")
        return token.text not in ("]", "}", "<", "++", "--")  # "</div>" is no expression.
    return token.kind == "name" and token.text in BEFORE_REGEX


def _opening(tokens: Tokens) -> int:
    """The bracket that the last token closes, or 0 if that is far away."""
    depth = 0
    for index in range(len(tokens) - 1, max(-1, len(tokens) - 200), -1):
        if tokens[index].kind == "sign":
            depth += (tokens[index].text in ")]}") - (tokens[index].text in "([{")
            if not depth:
                return index
    return 0


def closing(tokens: Tokens, start: int) -> int:
    """The index of the bracket that closes the one at ``start``, or the last index."""
    return tokens.pairs.get(start, len(tokens) - 1)


def names_in_braces(tokens: Tokens, start: int) -> Iterator[tuple[str, str, bool]]:
    """``(a, b, False)`` for each ``a as b`` or ``a: b`` in the braces at ``start``.

    The last item tells whether there is a default value, as in ``{ a = 1 }``.
    """
    end = closing(tokens, start)
    index = start + 1
    while index < end:
        item = []
        while index < end and tokens[index].text != ",":
            if tokens[index].text in ("{", "[", "("):
                index = closing(tokens, index)
            else:
                item.append(tokens[index])
            index += 1
        index += 1
        words = [t.value if t.kind == "string" else t.text for t in item]
        # { get a() {}, async *b() {} }
        first = 0
        while (
            first + 1 < len(words)
            and words[first] in MODIFIERS
            and words[first + 1] not in (":", "as", "=")
        ):
            first += 1
        words, item = words[first:], item[first:]
        if not item or item[0].kind not in ("name", "string"):
            continue
        if words[0] == "type" and len(words) in (2, 4) and words[1] != ":":
            continue  # import { type a, type b as c }
        renamed = len(words) >= 3 and words[1] in ("as", ":")
        yield words[0], words[2] if renamed else words[0], "=" in words
