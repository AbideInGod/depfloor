"""Find the classes and functions that a PHP file declares."""

from __future__ import annotations

from dataclasses import dataclass, field

from .names import Scope, read_import
from .tokens import Tokens, tokenize

KINDS = {"class", "interface", "trait", "enum"}


@dataclass
class Function:
    parameters: set[str] = field(default_factory=set)
    takes_any: bool = False  # it has ...$options


@dataclass
class ClassLike:
    name: str
    kind: str
    is_backed: bool = False  # an enum whose cases have values
    above: list[str] = field(default_factory=list)  # the parent and interfaces
    traits: list[str] = field(default_factory=list)
    methods: dict[str, Function] = field(default_factory=dict)  # in lower case
    constants: set[str] = field(default_factory=set)  # and the cases of an enum
    properties: set[str] = field(default_factory=set)  # the static ones


@dataclass
class Declarations:
    classes: dict[str, ClassLike] = field(default_factory=dict)  # by full name in lower case
    functions: dict[str, Function] = field(default_factory=dict)
    reliable: bool = True


def read_declarations(text: str) -> Declarations:
    tokens = tokenize(text)
    found = Declarations(reliable=tokens.reliable)
    scope = Scope()
    index, size = 0, len(tokens.items)
    while index < size:
        if tokens.kind(index) != "name":
            index += 1
            continue
        word, before = tokens.text(index).lower(), tokens.text(index - 1)
        if before in ("->", "?->", "::"):
            index += 1
        elif word == "namespace" and tokens.text(index + 1) in ("{", ";"):
            scope = Scope()
            index += 1
        elif word == "namespace" and tokens.kind(index + 1) == "name":
            scope = Scope(tokens.text(index + 1))
            index += 2
        elif word == "use" and tokens.text(index + 1) != "(":
            index = read_import(tokens, index, scope)
        elif word in KINDS and is_declaration(tokens, index):
            item, index = read_class(tokens, index, scope)
            known = found.classes.setdefault(item.name.lower(), item)
            if known is not item:
                known.above.append("")  # Declared twice: which one counts depends.
        elif word == "function" and before.lower() != "use":
            start = index + 1 + (tokens.text(index + 1) == "&")
            if tokens.kind(start) == "name" and tokens.text(start + 1) == "(":
                name = scope.namespace + "\\" + tokens.text(start)
                found.functions[name.strip("\\").lower()] = _read_function(tokens, start + 1)
            index = start + 1
        else:
            index += 1
    return found


def is_declaration(tokens: Tokens, index: int) -> bool:
    """Whether ``class`` or ``enum`` begins one, and is not a name or ``new class``."""
    after = tokens.text(index + 1).lower()
    return (
        tokens.kind(index + 1) == "name"
        and after not in ("extends", "implements")
        and tokens.text(index - 1).lower() not in ("new", "function", "const", "case", "use")
        and (tokens.text(index + 2).lower() in ("{", "extends", "implements", ":"))
    )


def read_class(tokens: Tokens, index: int, scope: Scope) -> tuple[ClassLike, int]:
    """Read a declaration. Also returns the index after it."""
    name = (scope.namespace + "\\" + tokens.text(index + 1)).strip("\\")
    item = ClassLike(name, tokens.text(index).lower())
    position = index + 2
    if tokens.text(position) == ":":
        item.is_backed = True
        position += 2  # The type of the cases of an enum.
    while position < len(tokens.items) and tokens.text(position) != "{":
        if tokens.kind(position) == "name" and tokens.text(position).lower() not in (
            "extends", "implements",
        ):  # fmt: skip
            item.above.append(scope.resolve(tokens.text(position)))
        position += 1
    end = tokens.end(position)
    _read_body(tokens, position + 1, end, item, scope)
    return item, end + 1


def _read_body(tokens: Tokens, index: int, end: int, item: ClassLike, scope: Scope) -> None:
    is_static = False
    while index < end:
        text, word = tokens.text(index), tokens.text(index).lower()
        if text in ("#[", "(", "[", "{"):
            index = tokens.end(index)
        elif text in (";", "}"):
            is_static = False
        elif tokens.kind(index) == "variable":
            if is_static:
                item.properties.add(text[1:])
            index = _skip_value(tokens, index, end) - 1
        elif word == "static":
            is_static = True
        elif word == "function":
            start = index + 1 + (tokens.text(index + 1) == "&")
            item.methods[tokens.text(start).lower()] = _read_function(tokens, start + 1)
            index = tokens.end(start + 1)
            while index < end and tokens.text(index) not in ("{", ";"):
                index += 1
            index = tokens.end(index) if tokens.text(index) == "{" else index
            is_static = False
        elif word == "const":
            index = _read_constants(tokens, index + 1, end, item)
        elif word == "case" and item.kind == "enum":
            item.constants.add(tokens.text(index + 1))
            index = _skip_value(tokens, index + 1, end)
        elif word == "use":
            index = _read_traits(tokens, index + 1, end, item, scope)
        index += 1


def _skip_value(tokens: Tokens, index: int, end: int) -> int:
    """The next ``;`` or ``,``, or the hooks of a property."""
    while index < end and tokens.text(index) not in (";", ","):
        if tokens.text(index) == "{":
            return tokens.end(index)
        index = tokens.end(index) if tokens.text(index) in ("(", "[", "#[") else index
        index += 1
    return index


def _read_constants(tokens: Tokens, index: int, end: int, item: ClassLike) -> int:
    while index < end:
        # const NAME = 1, or with a type in front of the name.
        while index < end and tokens.text(index + 1) != "=":
            index += 1
        item.constants.add(tokens.text(index))
        index = _skip_value(tokens, index, end)
        if tokens.text(index) != ",":
            break
        index += 1
    return index


def _read_traits(tokens: Tokens, index: int, end: int, item: ClassLike, scope: Scope) -> int:
    while index < end and tokens.text(index) not in (";", "{"):
        if tokens.kind(index) == "name":
            item.traits.append(scope.resolve(tokens.text(index)))
        index += 1
    if tokens.text(index) != "{":
        return index
    close = tokens.end(index)
    position = index
    while position < close:
        if tokens.text(position).lower() == "as":
            # `a as b;` and `a as protected b;` add a method.
            last = position + 1
            while tokens.kind(last + 1) == "name":
                last += 1
            item.methods.setdefault(tokens.text(last).lower(), Function(takes_any=True))
            position = last
        elif tokens.text(position).lower() == "insteadof":
            item.methods.setdefault(tokens.text(position - 1).lower(), Function(takes_any=True))
        position += 1
    return close


def _read_function(tokens: Tokens, index: int) -> Function:
    """Read the parameters, from the opening bracket at ``index``."""
    found = Function()
    position, end = index + 1, tokens.end(index)
    while position < end:
        text = tokens.text(position)
        if tokens.kind(position) == "variable":
            found.parameters.add(text[1:])
            found.takes_any |= tokens.text(position - 1) == "..."
            while position < end and tokens.text(position) != ",":
                if tokens.text(position) in ("(", "[", "{", "#["):
                    position = tokens.end(position)
                position += 1
        elif text in ("#[", "("):
            position = tokens.end(position)
        position += 1
    return found
