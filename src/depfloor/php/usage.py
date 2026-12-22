"""List the classes, members and functions that PHP code needs when it runs.

Types, ``instanceof`` and ``catch`` are left out: PHP does not mind if such a class is missing.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import accumulate
from pathlib import Path

from ..files import read_source
from ..usage import Usage
from .declared import KINDS, is_declaration
from .names import RESERVED, Scope, read_import
from .package import PhpSymbol
from .tokens import Tokens, line_starts, place, tokenize

MAX_FILE = 2 * 1024 * 1024
IGNORE = re.compile(r"(?:(?!//|\#|/\*).)*+(?://|\#|/\*).*\bdepfloor:\s*ignore\b")
VERSIONS = re.compile(r"(?:MAJOR_|MINOR_)?VERSION(?:_ID)?")
ASKS = {
    "class_exists", "interface_exists", "trait_exists", "enum_exists", "function_exists",
    "method_exists", "property_exists", "is_callable", "is_a", "is_subclass_of", "defined",
}  # fmt: skip

# What else can stand in front of a bracket.
KEYWORDS = {
    "if", "elseif", "while", "for", "foreach", "switch", "match", "catch", "fn", "return", "echo",
    "print", "isset", "empty", "unset", "list", "exit", "die", "eval", "declare", "and", "or",
    "xor", "not", "include", "include_once", "require", "require_once", "throw", "clone", "use",
    "case", "yield", "instanceof", "else", "do", "extends", "implements",
}  # fmt: skip


@dataclass
class Found:
    usages: list[Usage] = field(default_factory=list)
    declared: set[str] = field(default_factory=set)  # by the project, in lower case
    # What the file asks the existence of; "" is for a version, which can be of anything.
    asked: set[str] = field(default_factory=set)
    # The same for each function, with the classes that it names.
    choices: list[tuple[set[str], set[str]]] = field(default_factory=list)
    # Functions that PHP looks for before the one in no namespace.
    first: dict[str, set[str]] = field(default_factory=dict)
    mentioned: set[str] = field(default_factory=set)  # every class that it names


def read_file(path: Path) -> Found:
    text = read_source(path, MAX_FILE).decode("utf-8", "replace")
    tokens = tokenize(text)
    if not tokens.reliable:
        raise OSError("cannot be read reliably")
    reader = _Reader(tokens)
    reader.read()
    starts, lines = line_starts(text), text.split("\n")
    unclear = reader.choose()
    ignored: dict[int, bool] = {}
    for symbol, position, guarded in reader.symbols:
        line, column = place(starts, position)
        if line not in ignored:
            ignored[line] = bool(IGNORE.match(lines[line - 1]))
        body = reader.body(position)
        handled = guarded or ignored[line] or (body >= 0 and body in unclear)
        reader.found.usages.append(Usage(symbol, path, line, column, handled))
    return reader.found


class _Reader:
    def __init__(self, tokens: Tokens) -> None:
        self.tokens = tokens
        self.found = Found()
        self.symbols: list[tuple[PhpSymbol, int, bool]] = []
        self.scope = Scope()
        self.asked: list[tuple[str | None, int]] = []  # names and positions; None if unclear
        self.mentioned: list[tuple[str, int]] = []
        self.php_versions = [
            index
            for index, token in enumerate(tokens.items)
            if token.kind == "name" and token.text.strip("\\") == "PHP_VERSION"
        ]
        self.bodies = self._bodies()
        self.starts = [start for start, _ in self.bodies]
        tried = sorted(self._tried())
        self.tries = [start for start, _ in tried]
        self.caught = list(accumulate((end for _, end in tried), max))

    def _tried(self) -> Iterator[tuple[int, int]]:
        """The blocks whose errors are caught, if that includes missing classes."""
        for index in range(len(self.tokens.items)):
            if self.tokens.text(index).lower() != "try" or self.tokens.text(index + 1) != "{":
                continue
            end = position = self.tokens.end(index + 1)
            while self.tokens.text(position + 1).lower() == "catch":
                close = self.tokens.end(position + 2)
                caught = {
                    self.tokens.text(i).strip("\\").lower() for i in range(position + 3, close)
                }
                if caught & {"error", "throwable"}:
                    yield index, end
                position = self.tokens.end(close + 1)

    def _bodies(self) -> list[tuple[int, int]]:
        """The functions and methods, but not those inside of others."""
        items, found, done = self.tokens.items, [], 0
        for index, token in enumerate(items):
            if index < done or token.kind != "name" or token.text.lower() != "function":
                continue
            done = index
            while done < len(items) and self.tokens.text(done) not in ("{", ";"):
                done = self.tokens.end(done) if self.tokens.text(done) == "(" else done
                done += 1
            if self.tokens.text(done) == "{" and self.tokens.end(done) < len(items):
                done = self.tokens.end(done)
                found.append((token.position, items[done].position))
        return found

    def body(self, position: int) -> int:
        """Which function a position is in, or -1."""
        found = bisect_right(self.starts, position) - 1
        return found if found >= 0 and position <= self.bodies[found][1] else -1

    def choose(self) -> set[int]:
        """Fill in what the file asks, and which classes may depend on the answer.

        Returns the functions that ask for something without saying what of.
        """
        named: dict[int, set[str]] = defaultdict(set)
        for name, position in self.mentioned:
            named[self.body(position)].add(name)
            self.found.mentioned.add(name)
        asked: dict[int, set[str]] = defaultdict(set)
        unclear = set()
        for question, position in self.asked:
            body = self.body(position)
            asked[body].add(question or "")
            if question is None and body >= 0:
                unclear.add(body)
            else:
                self.found.asked.add(question or "")
        self.found.choices = [(names, named[body]) for body, names in asked.items()]
        return unclear

    def _add(self, symbol: PhpSymbol, index: int) -> None:
        before = bisect_left(self.tries, index)
        guarded = before > 0 and index < self.caught[before - 1]
        self.symbols.append((symbol, self.tokens.items[index].position, guarded))

    def read(self) -> None:
        tokens, index = self.tokens, 0
        bodies: list[int] = []  # where the classes end that we are in
        is_attribute = False
        while index < len(tokens.items):
            while bodies and index >= bodies[-1]:
                bodies.pop()
            if tokens.kind(index) != "name":
                # PHP only looks into attributes when it is asked to.
                if tokens.text(index) == "#[":
                    is_attribute |= tokens.text(index + 1).lower().strip("\\") == "attribute"
                    index = tokens.end(index)
                index += 1
                continue
            word, before = tokens.text(index).lower(), tokens.text(index - 1)
            if word == "php_version_id":
                self.asked.append((None, tokens.items[index].position))
            if before in ("->", "?->", "::"):
                index += 1
            elif word == "namespace" and tokens.text(index + 1) in ("{", ";"):
                self.scope = Scope()
                index += 1
            elif word == "namespace" and tokens.kind(index + 1) == "name":
                self.scope = Scope(tokens.text(index + 1))
                index += 2
            elif word == "use" and tokens.text(index + 1) != "(":
                index = self._traits(index) if bodies else read_import(tokens, index, self.scope)
            elif word in KINDS and is_declaration(tokens, index):
                name = f"{self.scope.namespace}\\{tokens.text(index + 1)}".strip("\\")
                self.found.declared.add(name.lower())
                index = self._heads(index + 2, bodies, lazy=is_attribute)
                is_attribute = False
            elif word == "class" and before.lower() in ("new", "readonly", "]"):
                index = self._heads(index + 1, bodies)
            elif word == "function":
                start = index + 1 + (tokens.text(index + 1) == "&")
                if tokens.kind(start) == "name" and not bodies:
                    name = f"{self.scope.namespace}\\{tokens.text(start)}".strip("\\")
                    self.found.declared.add(name.lower())
                index = start + (tokens.kind(start) == "name")
            elif word == "new" and tokens.kind(index + 1) == "name":
                index = self._new(index + 1)
            elif tokens.text(index + 1) == "::":
                index = self._static(index)
            elif tokens.text(index + 1) == "(" and before.lower() not in ("function", "new"):
                index = self._call(index)
            else:
                index += 1

    def _class(self, index: int) -> str | None:
        text = self.tokens.text(index)
        if self.tokens.kind(index) != "name" or text.lower() in RESERVED:
            return None
        name = self.scope.resolve(text)
        self.mentioned.append((name.lower(), self.tokens.items[index].position))
        return name

    def _heads(self, index: int, bodies: list[int], lazy: bool = False) -> int:
        """What follows ``extends`` and ``implements``. Attributes may never be loaded."""
        tokens = self.tokens
        if tokens.text(index) == "(":  # new class(...) extends A
            index = tokens.end(index) + 1
        while index < len(tokens.items) and tokens.text(index) != "{":
            word = tokens.text(index).lower()
            name = self._class(index) if word not in ("extends", "implements") else None
            if name and not lazy:
                self._add(PhpSymbol(name), index)
            index += 1
        bodies.append(tokens.end(index))
        return index + 1

    def _traits(self, index: int) -> int:
        while self.tokens.text(index + 1) not in (";", "{", ""):
            index += 1
            if name := self._class(index):
                self._add(PhpSymbol(name), index)
        return self.tokens.end(index + 1) if self.tokens.text(index + 1) == "{" else index + 1

    def _new(self, index: int) -> int:
        if self.tokens.text(index).lower() == "class":
            return index
        if name := self._class(index):
            self._add(PhpSymbol(name), index)
            self._arguments(index + 1, PhpSymbol(name))
        return index + 1

    def _static(self, index: int) -> int:
        tokens, name = self.tokens, self._class(index)
        member = tokens.text(index + 2)
        # Whoever asks for a version knows that there are several.
        if name and (VERSIONS.fullmatch(member) or name.endswith("\\InstalledVersions")):
            self.asked.append(("", tokens.items[index].position))
        if name is None or member.lower() == "class" or not member:
            return index + 2
        self._add(PhpSymbol(name), index)
        if tokens.kind(index + 2) == "variable":
            if tokens.text(index + 3) != "(":  # A::$name() calls what the variable names.
                self._add(PhpSymbol(name, member[1:], "property"), index)
        elif tokens.kind(index + 2) == "name":
            is_call = tokens.text(index + 3) == "("
            symbol = PhpSymbol(name, member, "method" if is_call else "constant")
            self._add(symbol, index)
            if is_call:
                self._arguments(index + 3, symbol)
        return index + 3

    def _call(self, index: int) -> int:
        tokens, text = self.tokens, self.tokens.text(index)
        word = text.strip("\\").lower()
        if word in ASKS:
            self._asked(index + 1, word)
        elif word == "version_compare":
            near = bisect_left(self.php_versions, index + 2)
            inside = self.php_versions[near : near + 1]
            of_php = bool(inside) and inside[0] < tokens.end(index + 1)
            self.asked.append((None if of_php else "", tokens.items[index].position))
        elif word not in RESERVED and word not in KEYWORDS:
            if "\\" not in text and self.scope.namespace and word not in self.scope.functions:
                first = f"{self.scope.namespace}\\{text}".lower()
                self.found.first.setdefault(word, set()).add(first)
            symbol = PhpSymbol(self.scope.resolve_function(text), kind="function")
            self._add(symbol, index)
            self._arguments(index + 1, symbol)
        return index + 1

    def _asked(self, index: int, word: str) -> None:
        """What ``class_exists(A::class)`` and ``method_exists($a, "b")`` ask about."""
        tokens = self.tokens
        first = tokens.items[index + 1] if index + 1 < len(tokens.items) else None
        name = None
        if first and first.kind == "string":
            name = first.text.replace("\\\\", "\\").strip("\\").partition("::")[0]
        elif first and first.kind == "name" and tokens.text(index + 2) == "::":
            name = self.scope.resolve(first.text)
        elif first and first.kind == "variable" and word in ("is_callable", "is_a"):
            return  # This says nothing about versions.
        self.asked.append((name and name.lower(), tokens.items[index].position))

    def _arguments(self, index: int, symbol: PhpSymbol) -> None:
        """Named arguments: ``f(name: 1)``."""
        tokens = self.tokens
        if tokens.text(index) != "(":
            return
        position, end = index + 1, tokens.end(index)
        while position < end:
            if (
                tokens.kind(position) == "name"
                and tokens.text(position + 1) == ":"
                and tokens.text(position - 1) in ("(", ",")
            ):
                name = tokens.text(position)
                self._add(PhpSymbol(symbol.name, symbol.member, symbol.kind, name), position)
            if tokens.text(position) in ("(", "[", "{", "#["):
                position = tokens.end(position)
            position += 1
