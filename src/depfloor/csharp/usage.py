"""List the names in C# code that can only be types, and what is used of them.

Without compiling the code, it is not clear what a name means. So this only takes names in
places where nothing but a type can be, and ``check`` only those that fit one type.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..files import MAX_SOURCE, read_source
from .tokens import Tokens, line_starts, place, tokenize

MAX_FILE = 2 * 1024 * 1024
MAX_GENERIC = 200  # tokens between < and >
MAX_PARTS = 50  # of a name with dots
# For files that cannot be read reliably: what looks like the declaration of a type.
DECLARED = re.compile(
    r"\b(?:class|struct|interface|record|enum)\s{1,99}+(\w{1,500}+)"
    r"|\bdelegate\b[^;(){}]{0,300}?\b(\w{1,500}+)\s{0,99}+[(<]"
)
IGNORE = re.compile(r"(?:(?!//|/\*).)*+(?://|/\*).*\bdepfloor:\s*ignore\b")
KINDS = {"class", "struct", "interface", "record", "enum", "delegate"}
MODIFIERS = {
    "public", "private", "protected", "internal", "static", "readonly", "sealed", "abstract",
    "virtual", "override", "async", "extern", "volatile", "unsafe", "required", "new", "partial",
    "ref", "out", "in", "params", "this", "const", "event", "scoped", "using", "fixed",
}  # fmt: skip
# Words that are never the name of a type here.
KEYWORDS = MODIFIERS | KINDS | {
    "as", "base", "bool", "break", "byte", "case", "catch", "char", "checked", "continue",
    "decimal", "default", "do", "double", "else", "explicit", "false", "finally", "float", "for",
    "foreach", "goto", "if", "implicit", "int", "is", "lock", "long", "namespace", "null",
    "object", "operator", "return", "sbyte", "short", "sizeof", "stackalloc", "string", "switch",
    "throw", "true", "try", "typeof", "uint", "ulong", "unchecked", "ushort", "void", "while",
    "var", "dynamic", "await", "yield", "nameof", "where", "when", "select", "from", "let",
    "join", "on", "equals", "into", "orderby", "by", "group", "get", "set", "init", "add",
    "remove", "value", "global", "and", "or", "not", "with", "field", "extension", "nint", "nuint",
}  # fmt: skip
BEFORE_VALUE = {"var", "in", "from", "let", "join", "into"}
SHARED = {"public", "protected", "internal"}
# In front of ``(Name)x``, these show that it is a cast and not ``if (Name) x``.
BEFORE_CAST = {
    "=", "(", ",", "return", "=>", "?", ":", "??", "&&", "||", "==", "!=", "+", "[", "{", "}", ";",
}  # fmt: skip
BUILT_IN = {
    "var", "bool", "byte", "char", "decimal", "double", "dynamic", "float", "int", "long", "object",
    "sbyte", "short", "string", "uint", "ulong", "ushort", "nint", "nuint",
}  # fmt: skip
# After a value, these begin the next part of an expression.
OPERATORS = {
    "is", "as", "when", "and", "or", "switch", "with", "where", "equals", "descending",
    "ascending", "into", "in", "on", "by", "select", "orderby", "join", "let", "group", "from",
}  # fmt: skip


@dataclass(frozen=True)
class Reference:
    """A name as the code has it, such as ``Lib.Thing<>`` or, if ``dotted``, ``Thing.Make``."""

    parts: tuple[str, ...]
    position: int
    # "type": all of it is a type. "dotted": a type, and maybe something in it.
    # "attribute": the type may end in Attribute. "pattern": a type or a constant.
    kind: str
    settings: tuple[tuple[str, int], ...] = ()  # new T { Setting = 1 }


@dataclass
class Found:
    path: Path
    usings: set[str] = field(default_factory=set)
    inner_usings: set[str] = field(default_factory=set)  # in a namespace: these come first
    aliases: dict[str, str] = field(default_factory=dict)  # to "" if it is no simple name
    global_usings: set[str] = field(default_factory=set)
    global_aliases: dict[str, str] = field(default_factory=dict)
    namespaces: set[str] = field(default_factory=set)  # that the file adds to
    references: list[Reference] = field(default_factory=list)
    types: set[str] = field(default_factory=set)  # declared here
    parameters: set[str] = field(default_factory=set)  # of types, such as T
    values: set[str] = field(default_factory=set)  # variables, properties and the like
    shared: set[str] = field(default_factory=set)  # those that other files may see
    conditional: set[str] = field(default_factory=set)  # usings and aliases that are in #if
    starts: list[int] = field(default_factory=list)
    guarded: set[int] = field(default_factory=set)  # positions

    def place(self, position: int) -> tuple[int, int]:
        return place(self.starts, position)


def _decode(path: Path, limit: int) -> str:
    data = read_source(path, limit)
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    return data.decode(encoding, "replace")


def read_file(path: Path) -> Found:
    """Raises ``OSError``."""
    text = _decode(path, MAX_FILE)
    tokens = tokenize(text)
    if not tokens.reliable:
        raise OSError("cannot be read reliably")
    found = Found(path, starts=line_starts(text))
    _Reader(tokens, found).read()
    lines = text.split("\n")
    ignored = {n for n, line in enumerate(lines, 1) if "depfloor:" in line and IGNORE.match(line)}
    found.guarded = {
        r.position
        for r in found.references
        if tokens.in_condition(r.position) or found.place(r.position)[0] in ignored
    }
    return found


def declared_types(path: Path) -> set[str]:
    """Only the names of the types in a file."""
    try:
        return read_file(path).types
    except (OSError, RecursionError, MemoryError):
        pass
    try:
        text = _decode(path, MAX_SOURCE)
        return {match[1] or match[2] for match in DECLARED.finditer(text)}
    except (OSError, MemoryError):
        return set()


class _Reader:
    def __init__(self, tokens: Tokens, found: Found) -> None:
        self.tokens = tokens
        self.found = found
        self.done: set[tuple[int, str]] = set()
        self.steps = 20_000 + 40 * len(tokens.items)
        self.is_partial = any(t.text == "partial" for t in tokens.items if t.kind == "name")

    def _look(self, count: int) -> None:
        """Count how far this looked ahead. Only for strange files is it much, again and again."""
        self.steps -= count
        if self.steps < 0:
            raise OSError("cannot be read in a reasonable time")

    def read(self) -> None:
        tokens = self.tokens
        index = 0
        while index < len(tokens.items):
            if not tokens.is_name(index):
                if tokens.text(index) == "[":
                    self._attributes(index)
                elif tokens.text(index) == "(":
                    if tokens.text(index - 1) in BEFORE_CAST:
                        self._cast(index + 1)
                    self._untyped(index)
                index += 1
                continue
            word, before = tokens.text(index), tokens.text(index - 1)
            if before in (".", "->") or (before == "?" and tokens.text(index - 2) == "."):
                index += 1
            elif word == "using" and tokens.text(index + 1) != "(":
                index = self._using(index)
            elif word == "namespace":
                index = self._namespace(index)
            elif word in KINDS and (word == "delegate" or tokens.is_name(index + 1)):
                index = self._declaration(index)
            elif word == "new" and tokens.is_name(index + 1):
                self._new(index + 1)
                index += 1
            elif (
                word in ("typeof", "nameof", "default", "sizeof") and tokens.text(index + 1) == "("
            ):
                if word == "typeof":
                    self._type(index + 2)
                index += 2
            elif word == "as" and tokens.is_name(index + 1):
                self._type(index + 1)
                index += 1
            elif word == "is":
                self._pattern(index + 1)
                index += 1
            elif word == "catch" and tokens.text(index + 1) == "(":
                self._type(index + 2)
                index += 2
            elif word not in KEYWORDS or word == "global":
                index = self._chain(index)
            else:
                index += 1

    # -- the parts of a file -----------------------------------------------

    def _using(self, index: int) -> int:
        """``using A.B;``, ``using static A.B;``, ``using X = A.B;`` or a statement."""
        tokens = self.tokens
        is_global = tokens.text(index - 1) == "global"
        in_condition = tokens.in_condition(tokens.items[index].position)
        start = index + 1
        if tokens.text(start) == "static":
            if name := self._name(start + 1):
                self._add(name[0], start + 1, "type")
            return start + 1
        alias = ""
        if tokens.is_name(start) and tokens.text(start + 1) == "=":
            alias, start = tokens.text(start), start + 2
        name = self._name(start)
        if alias:
            target = self.found.global_aliases if is_global else self.found.aliases
            target[alias] = ""
            if in_condition:
                self.found.conditional.add(alias)
        if not name or tokens.text(name[1]) != ";":
            return index + 1  # using var x = ...; or an alias of something else
        full = ".".join(name[0])
        if alias:
            target[alias] = full
            self._add(name[0], start, "type")
        else:
            known = self.found.usings, self.found.inner_usings, self.found.global_usings
            if in_condition and not any(full in names for names in known):
                self.found.conditional.add(full)
            elif not in_condition:
                self.found.conditional.discard(full)
            if is_global:
                self.found.global_usings.add(full)
            elif self.found.namespaces:
                self.found.inner_usings.add(full)
            else:
                self.found.usings.add(full)
        return name[1]

    def _namespace(self, index: int) -> int:
        if name := self._name(index + 1):
            self.found.namespaces.add(".".join(name[0]))
            return name[1]
        return index + 1

    def _declaration(self, index: int) -> int:
        """``class A<T>(int x) : B, C<D> where T : E {``"""
        tokens, kind = self.tokens, self.tokens.text(index)
        if kind == "record" and tokens.text(index + 1) in ("class", "struct"):
            index += 1
        if kind == "delegate":
            self._delegate(index + 1)
            return index + 1  # Its result is a type like that of a method.
        name = index + 1
        if tokens.text(name) in KEYWORDS:
            return name
        after = tokens.text(name + 1)
        if after not in ("{", ":", "<", "(", ";", "where"):
            return name  # Such as a variable that is called "record".
        self.found.types.add(tokens.text(name))
        position = name + 1
        if tokens.text(position) == "<":
            position = self._parameters(position)
        if tokens.text(position) == "(":
            if kind == "record":  # They become properties.
                last = min(tokens.end(position), position + 2000)
                self._look(last - position)
                for item in range(position, last):
                    if tokens.is_name(item) and tokens.text(item + 1) in (",", ")", "="):
                        self.found.shared.add(tokens.text(item))
            position = tokens.end(position) + 1
        if tokens.text(position) != ":" or kind == "enum":
            return name + 1
        while tokens.text(position) in (":", ","):
            end = self._type(position + 1)
            position = tokens.end(end) + 1 if tokens.text(end) == "(" else end
            if end == position + 1:
                break
        return name + 1

    def _parameters(self, index: int) -> int:
        """Remember ``T`` and ``U`` of ``<T, U>``. Returns the index after it."""
        tokens = self.tokens
        for position in range(index, index + MAX_GENERIC):
            if tokens.is_name(position):
                self.found.parameters.add(tokens.text(position))
            elif tokens.text(position) not in ("<", ",", "[", "]"):
                self._look(position - index)
                return position + 1
        self._look(MAX_GENERIC)
        return index + MAX_GENERIC

    def _delegate(self, index: int) -> None:
        """``delegate A<B> Name<T>(...);``, but not ``delegate (int x) { ... }``."""
        tokens = self.tokens
        position = tokens.end(index) + 1 if tokens.text(index) == "(" else index
        for end in range(position, position + MAX_GENERIC):
            self._look(1)
            text = tokens.text(end)
            if text == "(" and end > position:
                name = end - 1
                if tokens.text(name) == ">":
                    while name > position and tokens.text(name) != "<":
                        name -= 1
                    self._parameters(name)
                    name -= 1
                if tokens.is_name(name):
                    self.found.types.add(tokens.text(name))
                return
            if text in ("", ";", "{", "}", "("):
                return

    def _cast(self, index: int) -> None:
        """``(A)x``, if what follows shows that it is one."""
        tokens = self.tokens
        named = self._name(index)
        if not named or named[0][0] in KEYWORDS:
            return
        end = named[1]
        if tokens.text(end) == "<":
            generic = self._generic(end)
            if not generic:
                return
            end = generic[0]
        while tokens.text(end) in ("?", "[", "]"):
            self._look(1)
            end += 1
        following = tokens.items[end + 1] if end + 1 < len(tokens.items) else None
        if tokens.text(end) != ")" or not following or following.kind == "sign":
            return
        if following.text not in OPERATORS:
            self._type(index)

    def _untyped(self, index: int) -> None:
        """The variables of ``(a, b) => ...`` and ``var (a, b) = ...``."""
        tokens, end = self.tokens, self.tokens.end(index)
        if tokens.text(end + 1) != "=>" and tokens.text(index - 1) != "var":
            return
        last = min(end, index + MAX_GENERIC)
        self._look(last - index)
        for position in range(index + 1, last):
            if tokens.is_name(position) and tokens.text(position + 1) in (",", ")"):
                self.found.values.add(tokens.text(position))

    def _pattern(self, index: int) -> None:
        """What is after ``is``. ``A.B`` may be a constant; ``_chain`` finds it."""
        tokens = self.tokens
        kind = "type"
        if tokens.text(index) == "not":
            kind, index = "pattern", index + 1
        named = self._name(index)
        if named and (len(named[0]) == 1 or tokens.is_name(named[1])):
            self._type(index, kind)

    def _attributes(self, index: int) -> None:
        """``[A, B(1)]`` in front of a declaration."""
        tokens, before = self.tokens, self.tokens.text(index - 1)
        end = tokens.end(index)
        if before not in ("", "{", "}", ";", "]") or tokens.text(end + 1) in ("=", ".", ";", ""):
            return
        if before == "]" and tokens.opening.get(index - 1, 0) and not self._is_first(index - 1):
            return
        position = index + 1
        if tokens.is_name(position) and tokens.text(position + 1) == ":":
            position += 2
        while position < end and (name := self._name(position)):
            after = tokens.text(name[1])
            if after not in ("(", ",", "]", "<"):
                return
            if after != "<":
                self._add(name[0], position, "attribute")
            position = tokens.end(name[1]) + 1 if after == "(" else name[1]
            if tokens.text(position) != ",":
                return
            position += 1

    def _is_first(self, index: int) -> bool:
        """Whether the brackets that end here begin a declaration, and are not ``a[1][2]``."""
        start = self.tokens.opening.get(index, 0)
        for _ in range(50):
            before = self.tokens.text(start - 1)
            if before != "]":
                return before in ("", "{", "}", ";")
            start = self.tokens.opening.get(start - 1, 0)
        return False

    # -- names of types ----------------------------------------------------

    def _name(self, index: int) -> tuple[tuple[str, ...], int] | None:
        """The parts of ``A.B.C``, and the index after it."""
        tokens = self.tokens
        if tokens.text(index) == "global" and tokens.text(index + 1) == "::":
            index += 2
        parts: list[str] = []
        while tokens.is_name(index):
            if len(parts) == MAX_PARTS:
                return None
            parts.append(tokens.text(index))
            index += 1
            if tokens.text(index) not in (".", "::"):
                break
            index += 1
        return (tuple(parts), index) if parts else None

    def _generic(self, index: int) -> tuple[int, int, list[int]] | None:
        """For ``<A, B<C>>``: the index after it, how many, and where each begins."""
        tokens = self.tokens
        depth, position, begins = 0, index, [index + 1]
        while position < index + MAX_GENERIC:
            self._look(1)
            text = tokens.text(position)
            if text == "<":
                depth += 1
            elif text == ">":
                depth -= 1
                if not depth:
                    return position + 1, len(begins), begins
            elif text == "," and depth == 1:
                begins.append(position + 1)
            elif text == "(":
                if tokens.end(position) > index + MAX_GENERIC:
                    return None
                position = tokens.end(position)
            elif not tokens.is_name(position) and text not in (".", ",", "?", "[", "]", "::", "*"):
                return None
            position += 1
        return None

    def _type(self, index: int, kind: str = "type", settings: bool = False) -> int:
        """Add the type at ``index``, and those in its brackets. Returns where it ends."""
        tokens = self.tokens
        named = self._name(index)
        if not named or named[0][0] in KEYWORDS:
            return index + 1
        parts, end = named
        if tokens.text(end) == "<" and (generic := self._generic(end)):
            end, count, begins = generic
            parts = (*parts[:-1], f"{parts[-1]}<{',' * (count - 1)}>")
            for begin in begins:
                if tokens.is_name(begin):
                    self._type(begin)
            if tokens.text(end) == "." and kind == "type":
                return end  # Something in a generic type: too rare to follow.
        self._add(parts, index, kind, self._settings(end) if settings else ())
        return end

    def _settings(self, index: int) -> tuple[tuple[str, int], ...]:
        """The names in ``{ A = 1, B = 2 }`` after ``new T(...)``."""
        tokens = self.tokens
        if tokens.text(index) == "(":
            index = tokens.end(index) + 1
        if tokens.text(index) != "{":
            return ()
        found, end, position = [], tokens.end(index), index + 1
        while position < end:
            if (
                tokens.is_name(position)
                and tokens.text(position + 1) == "="
                and tokens.text(position - 1) in ("{", ",")
            ):
                found.append((tokens.text(position), tokens.items[position].position))
            if tokens.text(position) in ("(", "[", "{"):
                position = tokens.end(position)
            position += 1
        return tuple(found)

    def _new(self, index: int) -> None:
        self._type(index, settings=True)

    def _chain(self, index: int) -> int:
        """A name that is not a keyword: maybe a type in a declaration or before a dot."""
        tokens = self.tokens
        named = self._name(index)
        if not named:
            return index + 1
        parts, end = named
        before, position = tokens.text(index - 1), end
        if tokens.text(end) == "<":
            generic = self._generic(end)
            if generic is None:
                return end
            position = generic[0]
            if tokens.text(position) == "(" and self._is_method(index, position):
                self._parameters(end)
            if tokens.text(position) == "(":
                # A call such as Find<A>(), or the constructor of a type.
                for begin in generic[2]:
                    if tokens.is_name(begin):
                        self._type(begin)
        after = position
        while tokens.text(after) == "?" or (
            tokens.text(after) == "[" and tokens.text(after + 1) in ("]", ",")
        ):
            after = after + 1 if tokens.text(after) == "?" else tokens.end(after) + 1
        begins = (
            before in ("", ";", "{", "}", "(", ",", "]", ")", ">", "=>", "delegate")
            or before in MODIFIERS
        )
        if (
            tokens.is_name(after)
            and tokens.text(after) not in OPERATORS
            and tokens.text(after + 1) in ("=", ";", ",", ")", "{", "=>", "(", "in", "<", "[")
            and begins
        ):
            if before not in (")", ">", "=>"):
                self._type(index)
            if tokens.text(after + 1) not in ("(", "<"):
                self._value(after, index)
            elif tokens.text(after + 1) == "<":
                self._parameters(after + 1)
            return position
        in_pattern = before in ("is", "not", "case", "or", "and")
        if in_pattern and tokens.is_name(after) and tokens.text(after) not in OPERATORS:
            self.found.values.add(tokens.text(after))
        if tokens.text(index + 1) == "=>" or before in BEFORE_VALUE:
            self.found.values.add(parts[0])
        elif len(parts) > 1 and (tokens.text(end) != "<" or tokens.text(position) == "("):
            self._add(parts, index, "dotted")
        if self._has_built_in_type(index):
            self._value(index, index)
        return max(end, position if tokens.text(position) == "(" else end)

    def _value(self, name: int, start: int) -> None:
        """Remember a variable or property, whose type begins at ``start`` or before it."""
        tokens = self.tokens
        self.found.values.add(tokens.text(name))
        words = set()
        for position in range(start - 1, max(start - 12, -1), -1):
            word = tokens.text(position)
            if word not in MODIFIERS and word not in BUILT_IN and word not in ("?", "[", "]"):
                break
            words.add(word)
        # Without a word it can be in an interface, but those need an object.
        if words & SHARED or self.is_partial:
            self.found.shared.add(tokens.text(name))

    def _is_method(self, index: int, position: int) -> bool:
        """Whether ``Name<T>(...)`` begins a method, and does not call it."""
        before = self.tokens.text(index - 1)
        if before == "void" or before in BUILT_IN or before == ")":
            return True
        after = self.tokens.text(self.tokens.end(position) + 1)
        return after in ("{", "=>", "where") and before not in ("new", ":", ",", "{", "is", "case")

    def _has_built_in_type(self, index: int) -> bool:
        """``int Name``"""
        position = index - 1
        while self.tokens.text(position) in ("?", "[", "]"):
            position -= 1
        return self.tokens.text(position) in BUILT_IN

    def _add(
        self,
        parts: tuple[str, ...],
        index: int,
        kind: str,
        settings: tuple[tuple[str, int], ...] = (),
    ) -> None:
        position = self.tokens.items[index].position
        if (position, kind) not in self.done:
            self.done.add((position, kind))
            self.found.references.append(Reference(parts, position, kind, settings))
