"""Find the names that a Dart file uses, and those that it declares itself."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ..files import line_and_column, line_starts, read_source
from ..usage import IGNORE_COMMENT
from .source import MAX_DIRECTIVES, MODIFIERS, Unit, follows_value, read_unit
from .tokens import DartTokens, Ranges, closing, tokenize

MAX_FILE = 4 * 1024 * 1024
MAX_AHEAD = 300  # tokens between parameters and the end of a function without braces
MAX_NESTED = 50
IGNORE = re.compile(IGNORE_COMMENT.pattern.replace("#", "//", 1))
GENERATED = re.compile(r"\.(?:g|freezed|gr|config|mocks|chopper|pb|pbenum|pbgrpc|pbjson)\.dart$")

# Words that are never names of something that a package declares.
WORDS = {
    "assert", "await", "break", "case", "catch", "class", "const", "continue", "default", "do",
    "else", "enum", "extends", "false", "final", "finally", "for", "if", "in", "is", "new", "null",
    "rethrow", "return", "super", "switch", "this", "throw", "true", "try", "var", "void", "while",
    "with", "yield", "as", "on", "show", "hide", "async", "sync", "when", "dynamic", "late",
    "required", "static", "covariant", "external", "factory", "get", "set", "operator", "typedef",
    "abstract", "implements", "extension", "mixin", "sealed", "base", "interface", "Function",
    "type", "library", "import", "export", "part", "of", "deferred", "augment",
}  # fmt: skip
# After these, a name is not declared but used.
USES = {
    "return", "throw", "await", "yield", "in", "is", "as", "case", "else", "new", "when",
    "extends", "implements", "with", "on", "assert", "do", "show", "hide", "async", "sync",
}  # fmt: skip
DECLARING = {"class", "mixin", "enum", "typedef", "extension", "type", "get", "set", "required"}
CLAUSES = {"extends", "implements", "with", "on"}
CONTROL = {"if", "while", "for", "switch", "assert", "return", "await", "super", "this", "throw"}
OF_OBJECTS = {"toString", "hashCode", "runtimeType", "noSuchMethod"}


@dataclass(frozen=True)
class Use:
    """``prefix.name.member(keyword: ...)``"""

    prefix: str
    name: str
    member: str
    keywords: tuple[tuple[str, int], ...]  # with their tokens
    index: int
    member_index: int = 0


@dataclass
class DartFile:
    path: Path
    unit: Unit
    is_generated: bool = False  # Then only what it declares counts.
    uses: list[Use] = field(default_factory=list)
    places: dict[int, tuple[int, int, bool]] = field(default_factory=dict)  # and if it is ignored


def read_file(path: Path) -> DartFile:
    text = read_source(path, MAX_FILE).decode("utf-8", "replace")
    tokens = tokenize(text)
    if not tokens.reliable:
        raise OSError("cannot be read reliably")
    found = DartFile(path, read_unit(text, tokens))
    if len(found.unit.directives) >= MAX_DIRECTIVES:
        raise OSError(f"has more than {MAX_DIRECTIVES} imports and exports")
    if GENERATED.search(path.name):
        found.is_generated = True
        return found
    finder = _Finder(tokens, found.unit)
    found.uses = list(finder.uses())
    starts, lines = line_starts(text), text.split("\n")
    needed = {u.index for u in found.uses} | {k for u in found.uses for _, k in u.keywords}
    needed |= {u.member_index for u in found.uses if u.member}
    for directive in found.unit.directives:
        needed |= {directive.position, *(index for _, index in directive.shown)}
    ignored: dict[int, bool] = {}
    for index in needed:
        line, column = line_and_column(starts, tokens[index].position)
        if line not in ignored:
            ignored[line] = bool(IGNORE.search(lines[line - 1]))
        found.places[index] = line, column, ignored[line]
    return found


class _Finder:
    def __init__(self, tokens: DartTokens, unit: Unit) -> None:
        self.tokens = tokens
        self.start = unit.start
        self.opening: list[int] = []  # the brackets around the current token
        self.declared: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self.inheriting: list[tuple[int, int]] = []  # classes that get members from elsewhere
        self.patterns: list[tuple[int, int]] = []
        for index in range(self.start, len(tokens)):
            self._look(index)
        self.scopes = {name: Ranges(parts) for name, parts in self.declared.items()}

    def _look(self, index: int) -> None:
        tokens = self.tokens
        kind, text, _ = tokens[index]
        if kind == "sign":
            if text in ("(", "[", "{"):
                self.opening.append(index)
                if text == "(":
                    self._untyped(index)
            elif text in (")", "]", "}") and self.opening:
                self.opening.pop()
            return
        if kind != "name":
            return
        if text in CLAUSES:
            self._clause(index)
        elif text == "enum":
            self._values(index)
        elif text == "case":
            self.patterns.append((index, self._pattern_end(index)))
        elif text == "switch" and tokens.is_at(index + 1, "("):
            self._switch(closing(tokens, index + 1) + 1)
        if text in WORDS and text not in ("type", "of", "show", "hide", "on", "when", "part"):
            if text in ("extension", "Function") and tokens.is_at(index + 1, "<"):
                self._type_parameters(index + 1)
            return
        if self._declares(index):
            self.declared[text].append(self._scope())
            if tokens.is_at(index + 1, "<"):
                self._type_parameters(index + 1)

    def _declares(self, index: int) -> bool:
        tokens = self.tokens
        before = tokens[index - 1] if index else None
        following = tokens[index + 1].text if index + 1 < len(tokens) else ";"
        is_word = tokens.is_name(index + 1)
        if before is None or before.kind in ("string", "piece", "number"):
            return self._is_function(index)
        if before.kind == "name":
            if before.text in USES:
                return False
            if before.text in DECLARING:
                return True
            if before.text == "const":
                return following == "="
            if before.text in ("final", "var"):
                return following in ("=", ";", ",", ")", "}", "]") or tokens.is_at(index + 1, "in")
            if before.text in MODIFIERS:
                return following in ("=", ";", ",", ")", "}", "]", "(", "=>")
            return not is_word or following in (
                "in", "extends", "with", "implements", "on", "async", "sync", "when",
            )  # fmt: skip
        if before.text in (">", "?"):
            if following == ":":
                return False
            if following == "(" and before.text == "?":
                return not tokens.is_at(closing(tokens, index + 1) + 1, ":")
            return following in ("=", ";", ",", ")", "}", "]", "(", "=>", "{") or (
                tokens.is_at(index + 1, "in", "async")
            )
        if before.text == ")":
            return following in ("=", ";", ",")
        if before.text == ":" and tokens.is_at(index - 2, "(", ",", "{"):
            return following in (",", ")", "}")  # `:name` in a pattern
        if before.text == "," and following in ("=", ";"):  # as in `var a = 1, b = 2;`
            return bool(self.opening) and tokens[self.opening[-1]].text == "{"
        return self._is_function(index)

    def _is_function(self, index: int) -> bool:
        """Whether it is a function without a type, such as ``f(a) {``."""
        tokens = self.tokens
        opens = tokens.after_types(index + 1)
        if not tokens.is_at(opens, "(") or tokens.is_at(index - 1, ".", "?.", "..", "@"):
            return False
        after = closing(tokens, opens) + 1
        return tokens.is_at(after, "{", "async", "sync") or (
            tokens.is_at(after, "=>") and tokens.is_at(index - 1, "{", "}", ";")
        )

    def _untyped(self, start: int) -> None:
        """Declare ``a`` and ``b`` in ``(a, b) => ...``, ``catch (a, b)`` or ``var (a, b)``."""
        tokens = self.tokens
        end = closing(tokens, start)
        follows = tokens.is_at(end + 1, "=>", "{", "async", "sync")
        before = tokens[start - 1] if start else None
        if before is not None and before.kind == "name" and before.text in CONTROL:
            return
        is_pattern = tokens.is_at(start - 1, "var", "final")
        if not follows and not is_pattern:
            return
        if is_pattern:  # The names can be used outside of these parentheses.
            self.opening.pop()
            scope = self._scope()
            self.opening.append(start)
        else:
            scope = self._after(start)
        index = start + 1
        while index < end:
            if tokens.is_at(index, "(") and not is_pattern:
                index = closing(tokens, index) + 1
                continue
            if (
                tokens.is_name(index)
                and tokens.is_at(index - 1, "(", ",", "{", "[")
                and tokens.is_at(index + 1, ",", ")", "=", "]", "}")
            ):
                self.declared[tokens[index].text].append(scope)
            index += 1

    def _type_parameters(self, start: int) -> None:
        tokens = self.tokens
        end = tokens.angles.get(start, start)
        block = self._block()
        index = start + 1
        while index < end:
            if index in tokens.angles:
                index = tokens.angles[index]
            elif tokens.is_name(index) and tokens.is_at(index - 1, "<", ","):
                self.declared[tokens[index].text].append(block)
            index += 1

    def _block(self) -> tuple[int, int]:
        for opened in self.opening[: -MAX_NESTED - 1 : -1]:
            if self.tokens[opened].text == "{" and not self._is_group(opened):
                return opened, closing(self.tokens, opened)
        return 0, len(self.tokens)

    def _is_group(self, opened: int) -> bool:
        """Whether a brace starts named parameters, a set or a map, not statements."""
        return self.tokens.is_at(opened - 1, "(", ",", "[")

    def _scope(self) -> tuple[int, int]:
        """Where a name can be used that the current token declares."""
        for opened in self.opening[: -MAX_NESTED - 1 : -1]:
            text = self.tokens[opened].text
            if text == "(":
                return self._after(opened)
            if text == "{" and not self._is_group(opened):
                return opened, closing(self.tokens, opened)
        return 0, len(self.tokens)

    def _after(self, opened: int) -> tuple[int, int]:
        """The parentheses that open there, and the function or statement that they belong to."""
        tokens = self.tokens
        index = closing(tokens, opened) + 1
        initializes = tokens.is_at(index, ":")
        for _ in range(MAX_AHEAD):
            if index >= len(tokens):
                break
            kind, text, _position = tokens[index]
            if kind != "sign":
                index += 1
            elif text == "{":
                if not initializes or follows_value(tokens, index):
                    return opened, closing(tokens, index)
                index = closing(tokens, index) + 1
            elif text in ("(", "["):
                index = closing(tokens, index) + 1
            elif text in (";", ")", "]", "}") or (text == "," and not initializes):
                return opened, index
            else:
                index += 1
        return self._block()

    def _clause(self, index: int) -> None:
        """Remember the braces of a class with ``extends`` and the like."""
        tokens = self.tokens
        for position in range(index + 1, min(index + MAX_AHEAD, len(tokens))):
            if tokens.is_at(position, "{"):
                self.inheriting.append((position, closing(tokens, position)))
                return
            if tokens.is_at(position, "class", "enum", ";", "}"):
                return

    def _values(self, index: int) -> None:
        tokens = self.tokens
        limit = min(index + MAX_AHEAD, len(tokens))
        index += 1
        while index < limit and not tokens.is_at(index, "{", ";", "enum"):
            index += 1
        if not tokens.is_at(index, "{"):
            return
        block = index, closing(tokens, index)
        while index < block[1] and not tokens.is_at(index, ";"):
            index += 1
            if tokens.is_name(index) and tokens.is_at(index - 1, "{", ",", ")"):
                self.declared[tokens[index].text].append(block)
            elif tokens.is_at(index, "(", "[", "{"):
                index = closing(tokens, index)

    def _pattern_end(self, index: int) -> int:
        tokens = self.tokens
        index += 1
        limit = min(index + MAX_AHEAD, len(tokens))
        while index < limit and not tokens.is_at(index, ":", "=>", "when", ")", "}", ";", "case"):
            index = closing(tokens, index) + 1 if tokens.is_at(index, "(", "[", "{") else index + 1
        return index

    def _switch(self, start: int) -> None:
        """Remember the patterns of ``switch (x) { a => b, c => d }``."""
        tokens = self.tokens
        if not tokens.is_at(start, "{") or tokens.is_at(start + 1, "case", "default"):
            return
        end = closing(tokens, start)
        index = begin = start + 1
        in_pattern = True
        while index < end:
            if tokens.is_at(index, "(", "[", "{"):
                index = closing(tokens, index)
            elif in_pattern and tokens.is_at(index, "=>"):
                self.patterns.append((begin, index))
                in_pattern = False
            elif not in_pattern and tokens.is_at(index, ","):
                begin = index + 1
                in_pattern = True
            index += 1

    def _is_free(self, name: str, index: int) -> bool:
        return name not in self.scopes or index not in self.scopes[name]

    def uses(self) -> Iterator[Use]:
        tokens = self.tokens
        inheriting, patterns = Ranges(self.inheriting), Ranges(self.patterns)
        for index in range(self.start, len(tokens)):
            kind, name, _ = tokens[index]
            if kind != "name" or name in WORDS or name in OF_OBJECTS or name.startswith("_"):
                continue
            if tokens.is_at(index - 1, ".", "?.", "..", "?..", "#"):
                continue
            if tokens.is_at(index + 1, ":") and tokens.is_at(index - 1, "(", ",", "{"):
                continue  # the name of an argument
            if not self._is_free(name, index):
                continue
            inherited = name[0].islower() and index in inheriting
            in_pattern = index in patterns
            # What stands before a period can be a prefix, which only the imports tell.
            if (
                tokens.is_at(index + 1, ".")
                and tokens.is_name(index + 2)
                and not tokens[index + 2].text.startswith("_")
            ):
                yield self._use(name, index + 2, in_pattern)
            if not inherited:
                yield self._use("", index, in_pattern)

    def _use(self, prefix: str, index: int, in_pattern: bool) -> Use:
        tokens = self.tokens
        name = tokens[index].text
        member, member_index = "", 0
        after = tokens.after_types(index + 1)
        if tokens.is_at(after, ".") and tokens.is_name(after + 1):
            member_index = after + 1
            member = tokens[member_index].text
            after = tokens.after_types(after + 2)
        keywords: tuple[tuple[str, int], ...] = ()
        # Patterns look like calls: `var A(b: c) = d` and `A(b: c) = d`.
        is_pattern = in_pattern or tokens.is_at(index - 1, "var", "final")
        if not is_pattern and tokens.is_at(after, "("):
            is_pattern = tokens.is_at(closing(tokens, after) + 1, "=")
            if not is_pattern:
                keywords = tuple(self._arguments(after))
        return Use(prefix, name, member, keywords, index, member_index)

    def _arguments(self, start: int) -> Iterator[tuple[str, int]]:
        tokens = self.tokens
        end = closing(tokens, start)
        index = start + 1
        while index < end:
            if (
                tokens.is_name(index)
                and tokens.is_at(index + 1, ":")
                and tokens.is_at(index - 1, "(", ",")
            ):
                yield tokens[index].text, index
            index = closing(tokens, index) + 1 if tokens.is_at(index, "(", "[", "{") else index + 1
