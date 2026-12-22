"""Find the directives and declarations of a Dart file, without running or resolving anything."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

from .tokens import DartTokens, closing, tokenize, uri

MODIFIERS = {
    "abstract", "base", "final", "interface", "sealed", "external", "late", "covariant", "static",
    "const", "var", "mixin",
}  # fmt: skip
DIRECTIVES = {"import", "export", "part", "library"}
KINDS = {"class", "mixin", "enum", "extension", "typedef"}
MAX_DIRECTIVES = 1_000
MAX_COMBINATORS = 20
AFTER_TYPES = {"(", ")", "]", "}", "{", "[", ";", ",", ".", ":", "?", "==", "!=", "..", "=>"}


@dataclass(frozen=True)
class Combinator:
    shows: bool  # or hides
    names: frozenset[str]


def passes(name: str, combinators: tuple[Combinator, ...]) -> bool:
    return all((name in c.names) is c.shows for c in combinators)


@dataclass
class Directive:
    kind: str  # "import" or "export"
    uris: list[str | None]  # the default one, then those with a condition
    prefix: str = ""
    combinators: tuple[Combinator, ...] = ()
    position: int = 0  # the token of the first address
    shown: list[tuple[str, int]] = field(default_factory=list)  # with their tokens


@dataclass
class Member:
    kind: str  # "static", "constructor", "value" or "instance"
    named: frozenset[str] | None = None  # parameters, if they are known


@dataclass
class Declaration:
    kind: str  # one of KINDS, "function" or "variable"
    named: frozenset[str] | None = None  # parameters of a function, if they are known
    members: dict[str, Member] = field(default_factory=dict)  # "new" is the unnamed constructor
    closed: bool = True  # whether ``members`` are all that there are


@dataclass
class Unit:
    """A file."""

    names: dict[str, Declaration] = field(default_factory=dict)
    directives: list[Directive] = field(default_factory=list)
    parts: list[str | None] = field(default_factory=list)
    is_part: bool = False
    clear: bool = True  # whether ``names`` are all that there are
    start: int = 0  # the first token after the directives


def read_unit(source: str, tokens: DartTokens | None = None) -> Unit:
    tokens = tokenize(source) if tokens is None else tokens
    unit = Unit()
    if not tokens.reliable:
        unit.clear = False
        return unit
    in_directives = True
    for head, stop in statements(tokens, 0, len(tokens)):
        # `library`, `part`, `import` and `export` can be names, too: `export(x) {}`.
        if (
            in_directives
            and tokens.is_at(head, *DIRECTIVES)
            and (tokens[head + 1 : head + 2] and (tokens[head + 1].kind in ("string", "name")
                 or (tokens.is_at(head, "library") and tokens.is_at(head + 1, ";"))))
        ):  # fmt: skip
            unit.start = stop
            if len(unit.directives) < MAX_DIRECTIVES:
                _directive(tokens, head, stop, unit)
            else:
                unit.clear = False
            continue
        in_directives = False
        found = _declare(tokens, head, stop)
        if found is None:
            unit.clear = False
            continue
        for name, declaration in found:
            if name in unit.names:  # a getter and a setter
                declaration.named = None
            unit.names[name] = declaration
    return unit


def statements(tokens: DartTokens, start: int, end: int) -> Iterator[tuple[int, int]]:
    """The first token after the annotations, and the one after the last, of each declaration."""
    index = start
    while index < end:
        while tokens.is_at(index, "@") and index < end:
            index += 2
            while tokens.is_at(index, ".") and index < end:
                index += 2
            index = tokens.after_types(index)
            before = tokens[index - 1]
            # With a space, it is the start of a record type.
            if tokens.is_at(index, "(") and tokens[index].position == before.position + len(
                before.text
            ):
                index = closing(tokens, index) + 1
        head = index
        assigned = initializes = False
        while index < end:
            kind, text, _ = tokens[index]
            if kind != "sign":
                index += 1
            elif text == ";":
                index += 1
                break
            elif text in ("(", "["):
                index = closing(tokens, index) + 1
            elif text == "{":
                is_body = not assigned or (initializes and follows_value(tokens, index))
                index = closing(tokens, index) + 1
                if is_body:
                    break
            else:
                if text == ":" and not assigned:
                    initializes = True  # the fields, in a constructor
                    assigned = True
                elif text in ("=", "=>"):
                    assigned = True
                index += 1
        if index > head:
            yield head, min(index, end)


def follows_value(tokens: DartTokens, index: int) -> bool:
    """Whether a brace after the initializers of a constructor starts its body, not a map."""
    before = tokens[index - 1]
    if before.kind != "sign":
        return before.text != "const"
    if before.text == ")":
        return not tokens.is_at(tokens.opening.get(index - 1, 0) - 1, "switch")
    return before.text in ("]", "}")


def _directive(tokens: DartTokens, head: int, stop: int, unit: Unit) -> None:
    kind = tokens[head].text
    index = head + 1
    if kind == "library":
        return
    if tokens.is_at(index, "augment"):
        unit.clear = False
        return
    if kind == "part":
        if tokens.is_at(index, "of"):
            unit.is_part = True
        else:
            unit.parts.append(uri(tokens[index]))
        return
    found = Directive(kind, [uri(tokens[index])], position=index)
    combinators: list[Combinator] = []
    index += 1
    while index < stop - 1:
        if tokens[index].kind == "string":
            found.uris[0] = None  # Several strings in a row are one.
            index += 1
        elif tokens.is_at(index, "if") and tokens.is_at(index + 1, "("):
            index = closing(tokens, index + 1) + 1
            found.uris.append(uri(tokens[index]) if index < stop else None)
            index += 1
        elif tokens.is_at(index, "as") and tokens.is_name(index + 1):
            found.prefix = tokens[index + 1].text
            index += 2
        elif tokens.is_at(index, "show", "hide") and len(combinators) < MAX_COMBINATORS:
            shows = tokens[index].text == "show"
            names = []
            while index + 1 < stop and tokens.is_name(index + 1):
                names.append((tokens[index + 1].text, index + 1))
                index += 2
                if not tokens.is_at(index, ","):
                    break
            combinators.append(Combinator(shows, frozenset(n for n, _ in names)))
            if shows:
                found.shown += names
        elif tokens.is_at(index, "deferred"):
            index += 1
        else:
            unit.clear = False
            break
    found.combinators = tuple(combinators)
    unit.directives.append(found)


def _declare(tokens: DartTokens, head: int, stop: int) -> list[tuple[str, Declaration]] | None:
    """The names that a declaration at the top level adds, or None if that is not clear."""
    if tokens.is_at(head, ";") and stop == head + 1:
        return []
    index = head
    while tokens.is_at(index, *MODIFIERS) and _goes_on(tokens, index):
        index += 1
    if tokens.is_at(index, "augment", "macro") and tokens.is_name(index + 1):
        return None
    is_mixin = tokens.is_at(index - 1, "mixin") and not tokens.is_at(index, "class")
    if index > head and is_mixin and tokens.is_name(index):
        return _type(tokens, "mixin", index, stop)
    if tokens.is_at(index, *KINDS):
        kind = tokens[index].text
        if kind == "typedef":
            return _typedef(tokens, index + 1, stop)
        if kind == "extension":
            if tokens.is_at(index + 1, "type") and not tokens.is_at(index + 2, "on"):
                index += 2 + tokens.is_at(index + 2, "const")
                return _type(tokens, "extension", index, stop)
            following = tokens.after_types(index + 1)
            if tokens.is_at(following, "on") and not tokens.is_at(following + 1, "on"):
                return []  # It has no name.
        index += tokens.is_at(index + 1, "const") and tokens.is_name(index + 2)
        if tokens.is_name(index + 1):
            return _type(tokens, kind, index + 1, stop)
    found = _named(tokens, index, stop)
    if found is None:
        return None
    return [
        (name, Declaration("variable" if start is None else "function", _named_at(tokens, start)))
        for name, start in found
    ]


def _goes_on(tokens: DartTokens, index: int) -> bool:
    return tokens.is_name(index + 1) or (
        tokens.is_at(index + 1, "(") and tokens.is_at(index, "final", "const", "var", "late",
                                                     "static", "external", "covariant")
    )  # fmt: skip


def _named_at(tokens: DartTokens, start: int | None) -> frozenset[str] | None:
    return None if start is None else named_parameters(tokens, start)


def _typedef(tokens: DartTokens, index: int, stop: int) -> list[tuple[str, Declaration]] | None:
    after = tokens.after_types(index + 1)
    if tokens.is_name(index) and tokens.is_at(after, "="):
        return [(tokens[index].text, Declaration("typedef", closed=False))]
    found = _named(tokens, index, stop)
    return None if not found else [(found[0][0], Declaration("typedef", closed=False))]


def _named(tokens: DartTokens, index: int, stop: int) -> list[tuple[str, int | None]] | None:
    """The names of a function or of variables; with a function, where its parameters start."""
    last: str | None = None
    found: list[tuple[str, int | None]] = []
    while index < stop:
        kind, text, _ = tokens[index]
        if kind == "name":
            if text in ("get", "set") and tokens.is_name(index + 1):
                return [(tokens[index + 1].text, None)]
            if text == "operator" and not tokens.is_at(index + 1, "=", ";", ",", "(", "=>"):
                return []
            last = text
            index += 1
        elif kind != "sign":
            return None
        elif text == "<":
            if index not in tokens.angles:
                return None
            index = tokens.angles[index] + 1
        elif text == "(":
            if last == "Function" or last is None:  # a type
                index = closing(tokens, index) + 1
                last = None
            else:
                return [(last, index)]
        elif text in (";", ",", "="):
            if last is None:
                return None
            found.append((last, None))
            last = None
            if text == "=":
                index = _after_value(tokens, index + 1, stop)
            if index >= stop or tokens.is_at(index, ";"):
                return found
            index += 1
        elif text in ("?", "."):
            index += 1
        else:
            return None
    return None


def _after_value(tokens: DartTokens, index: int, stop: int) -> int:
    """The comma or semicolon after an expression."""
    while index < stop:
        kind, text, _ = tokens[index]
        if kind != "sign":
            index += 1
        elif text in (",", ";"):
            return index
        elif text in ("(", "[", "{"):
            index = closing(tokens, index) + 1
        elif index in tokens.angles and tokens.is_at(tokens.angles[index] + 1, *AFTER_TYPES):
            index = tokens.angles[index] + 1
        else:
            index += 1
    return index


def named_parameters(tokens: DartTokens, start: int) -> frozenset[str] | None:
    """Those in braces, in the parentheses that open at ``start``."""
    end = closing(tokens, start)
    index = start + 1
    while index < end and not tokens.is_at(index, "{"):
        if tokens.is_at(index, "(", "["):
            index = closing(tokens, index)
        elif index in tokens.angles:
            index = tokens.angles[index]
        index += 1
    if index >= end:
        return frozenset()
    if not tokens.is_at(index - 1, "(", ","):
        return None
    end = closing(tokens, index)
    found: set[str] = set()
    index += 1
    while index < end:
        last = None
        while index < end and not tokens.is_at(index, ",", "=", ":"):
            if tokens.is_at(index, "@"):
                index += 2
                while tokens.is_at(index, "."):
                    index += 2
                index = tokens.after_types(index)
                index = closing(tokens, index) + 1 if tokens.is_at(index, "(") else index
            elif index in tokens.angles:
                index = tokens.angles[index] + 1
            elif tokens.is_at(index, "("):
                is_type = last is None or last == "Function"
                index = closing(tokens, index) + 1
                if not is_type:  # The parameter is a function, in the old way to write it.
                    break
            elif tokens.is_name(index):
                last = tokens[index].text
                index += 1
            elif tokens.is_at(index, "?", "."):
                index += 1
            else:
                return None
        if last is None:
            return None
        found.add(last.removeprefix("_"))  # `this._a` is called `a` for callers.
        index = _after_value(tokens, index, end) + 1
    return frozenset(found)


def _type(
    tokens: DartTokens, kind: str, index: int, stop: int
) -> list[tuple[str, Declaration]] | None:
    """A class or something like it, whose name is at ``index``."""
    if not tokens.is_name(index):
        return None
    owner = tokens[index].text
    found = Declaration(kind)
    after = tokens.after_types(index + 1)
    if tokens.is_at(after, "="):  # It has the constructors of its superclass.
        found.closed = False
        return [(owner, found)]
    if tokens.is_at(after, ".") and tokens.is_name(after + 1):
        if tokens.is_at(after + 2, "("):
            found.members[tokens[after + 1].text] = Member(
                "constructor", named_parameters(tokens, after + 2)
            )
    elif tokens.is_at(after, "("):
        found.members["new"] = Member("constructor", named_parameters(tokens, after))
    body = after
    while body < stop and not tokens.is_at(body, "{", ";"):
        body = closing(tokens, body) + 1 if tokens.is_at(body, "(") else body + 1
    if body >= stop:
        return None
    if tokens.is_at(body, "{"):
        start, end = body + 1, closing(tokens, body)
        if kind == "enum":
            found.members["values"] = Member("static")
            start = _values(tokens, start, end, found)
        for head, last in statements(tokens, start, end):
            if not _member(tokens, head, last, owner, found.members):
                found.closed = False
    if kind == "class" and not any(m.kind == "constructor" for m in found.members.values()):
        found.members["new"] = Member("constructor")
    return [(owner, found)]


def _values(tokens: DartTokens, index: int, end: int, found: Declaration) -> int:
    """Add the values of an enum, and return where its other members start."""
    while index < end and not tokens.is_at(index, ";"):
        if tokens.is_at(index, ","):
            index += 1
            continue
        if tokens.is_at(index, "@"):
            index += 2
            while tokens.is_at(index, "."):
                index += 2
            index = tokens.after_types(index)
            index = closing(tokens, index) + 1 if tokens.is_at(index, "(") else index
            continue
        if not tokens.is_name(index):
            found.closed = False
            return end
        found.members[tokens[index].text] = Member("value")
        index = tokens.after_types(index + 1)
        if tokens.is_at(index, ".") and tokens.is_name(index + 1):
            index += 2
        if tokens.is_at(index, "("):
            index = closing(tokens, index) + 1
        if index < end and not tokens.is_at(index, ",", ";"):
            found.closed = False
            return end
    return index + 1


def _member(
    tokens: DartTokens, head: int, stop: int, owner: str, members: dict[str, Member]
) -> bool:
    """Add what a declaration in a class declares; False if that is not clear."""
    if tokens.is_at(head, ";") and stop == head + 1:
        return True
    index = head
    is_static = is_constructor = False
    while index < stop:
        if tokens.is_at(index, "factory", "new") and (
            tokens.is_name(index + 1) or tokens.is_at(index + 1, "(")
        ):
            is_constructor = True
        elif not (tokens.is_at(index, *MODIFIERS) and _goes_on(tokens, index)):
            break
        is_static |= tokens[index].text == "static"
        index += 1
    if tokens.is_at(index, "augment") and tokens.is_name(index + 1):
        return False
    if tokens.is_at(index, owner) or is_constructor:
        start, name = index + 1, "new"
        if tokens.is_at(index, "("):
            start = index
        elif not tokens.is_at(index, owner):
            name = tokens[index].text
        elif tokens.is_at(start, ".") and tokens.is_name(start + 1):
            name, start = tokens[start + 1].text, start + 2
        if tokens.is_at(start, "("):
            named = named_parameters(tokens, start)
            members[name] = Member("constructor", None if name in members else named)
            return True
        if is_constructor:
            return False
    found = _named(tokens, index, stop)
    if found is None:
        return False
    for name, opens in found:
        kind = "static" if is_static else "instance"
        if name in members and not is_static:
            continue  # a setter, or a constructor with the same name
        named = _named_at(tokens, opens) if is_static and name not in members else None
        members[name] = Member(kind, named)
    return True
