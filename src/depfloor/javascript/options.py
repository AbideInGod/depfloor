"""Tell which options an exported function reads from an object that it is given.

JavaScript ignores options that it does not know, so nothing fails when one is missing.
An option is only missing for sure if the function takes the object apart itself and never
hands it to other code.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator

from ..api import State
from .holders import is_harmless, text_at
from .tokens import Tokens, closing, names_in_braces

MAX_CALLS = 3  # functions that hand the object on to each other
MAX_STEPS = 50  # files and variables to go through for one function
MAX_WORK = 200  # functions to read for one option
MAX_TOKENS = 2_000_000  # in all of these functions

CONDITIONS = {"if", "while", "Boolean"}
COMPARES = {"&&", "===", "!==", "==", "!="}

Place = tuple[str, Tokens, int]  # a file, and where the parameters of a function start


class Functions:
    """Finds the functions behind the names that files export."""

    def __init__(
        self,
        tokens_of: Callable[[str], Tokens | None],
        resolve: Callable[[str, str], str | None],
        stars_of: Callable[[str], list[str]],
    ) -> None:
        self.tokens_of = tokens_of
        self.resolve = resolve
        self.stars_of = stars_of
        self.work = 0
        self.tokens = 0

    def state(self, path: str, name: str, position: int, option: str) -> State:
        return self._all_read(self._exported(path, name, MAX_STEPS), position, option, MAX_CALLS)

    def _all_read(self, places: list[Place], position: int, option: str, calls: int) -> State:
        states = {self._reads(*place, position, option, calls) for place in places}
        return states.pop() if len(states) == 1 else State.UNKNOWN

    def _exported(self, path: str, name: str, steps: int) -> list[Place]:
        """The functions that the name may stand for, or nothing if that is unclear."""
        tokens = self.tokens_of(path)
        if tokens is None or steps <= 0:
            return []
        found = set(_exports(tokens, name))
        if len(found) > 1:
            return []
        if found:
            kind, value = found.pop()
            if kind == "at":
                return self._value(path, tokens, int(value), steps - 1)
            if kind == "local":
                return self._local(path, tokens, value, steps - 1)
            source, _, other = value.partition("\n")
            target = self.resolve(path, source)
            return self._exported(target, other, steps - 1) if target else []
        places = []
        stars = self.stars_of(path)
        for source in stars:
            target = self.resolve(path, source)
            if target:
                # There may be several, such as those for development and production.
                places += self._exported(target, name, steps // len(stars) - 1)
        return places

    def _local(self, path: str, tokens: Tokens, name: str, steps: int) -> list[Place]:
        """The function that a variable of the file holds, if it always holds the same."""
        if steps <= 0:
            return []
        declared = []
        for index in tokens.names.get(name, ()):
            before, after = text_at(tokens, index - 1), text_at(tokens, index + 1)
            if before in ("function", "class") or (
                before == "*" and text_at(tokens, index - 2) == "function"
            ):
                declared.append(index - 1)
            elif after == "=" and before not in (".", "?."):
                declared.append(index + 2)
        imported = list(_imports(tokens, name))
        if len(declared) + len(imported) != 1:
            return []
        if declared:
            return self._value(path, tokens, declared[0], steps - 1)
        source, other = imported[0]
        target = self.resolve(path, source)
        return self._exported(target, other, steps - 1) if target else []

    def _value(self, path: str, tokens: Tokens, index: int, steps: int) -> list[Place]:
        """The function that an expression gives."""
        index += text_at(tokens, index) == "async"
        text = text_at(tokens, index)
        if text == "function":
            start = index + 1
            while text_at(tokens, start) not in ("(", "") and start < index + 4:
                start += 1
            return [(path, tokens, start)] if text_at(tokens, start) == "(" else []
        if text == "class":
            start = _constructor(tokens, index)
            return [(path, tokens, start)] if start else []
        if text == "(":
            end = closing(tokens, index)
            return [(path, tokens, index)] if text_at(tokens, end + 1) == "=>" else []
        if index >= len(tokens) or tokens[index].kind != "name":
            return []
        after = text_at(tokens, index + 1)
        if index + 1 < len(tokens) and after != "." and tokens.on_new_line(index + 1):
            after = after if after in ("=>", "(", "[", "||", "&&", "??", "?") else ";"
        if after == "=>":
            return [(path, tokens, index)]
        if after in (";", ",", "}", "", ")"):
            return self._local(path, tokens, text, steps - 1)
        if after == "." and text_at(tokens, index + 3) in (";", ",", "}", "", ")"):
            source = _required(tokens, text)  # lib_1.name
            target = self.resolve(path, source) if source else None
            if target:
                return self._exported(target, text_at(tokens, index + 2), steps - 1)
        return []

    def _reads(
        self, path: str, tokens: Tokens, start: int, position: int, option: str, calls: int
    ) -> State:
        """Whether the function whose parameters begin at ``start`` reads the option."""
        self.work += 1
        if self.work > MAX_WORK:
            return State.UNKNOWN
        end = closing(tokens, start) if text_at(tokens, start) == "(" else start
        body = end + 1 + (text_at(tokens, end + 1) == "=>")
        if text_at(tokens, body) == "{":
            last = closing(tokens, body)
        else:
            last = body
            while last < len(tokens) and text_at(tokens, last) not in (";", ",", ")", "}", "]"):
                last = closing(tokens, last) if text_at(tokens, last) in ("(", "[", "{") else last
                last += 1
        self.tokens += last - start
        if self.tokens > MAX_TOKENS:
            return State.UNKNOWN
        inside = [text_at(tokens, i) for i in range(start, last + 1)]
        unclear = "arguments" in inside or "eval" in inside
        first = _parameter(tokens, start, position)
        if first is None or text_at(tokens, first) == "...":
            return State.UNKNOWN
        if text_at(tokens, first) == "{":
            state = _taken(tokens, first, option)
            return State.UNKNOWN if unclear and state is State.MISSING else state
        if tokens[first].kind != "name":
            return State.UNKNOWN
        name = tokens[first].text
        for index in range(first + 1, min(last + 1, len(tokens))):
            if tokens[index].kind != "name" or tokens[index].text != name:
                continue
            before, after = text_at(tokens, index - 1), text_at(tokens, index + 1)
            if before in (".", "?.") or (after == ":" and before in ("{", ",")):
                continue
            in_condition = after == ")" and text_at(tokens, index - 2) in CONDITIONS
            if (before == "(" and in_condition) or after in COMPARES:
                continue
            if after in (".", "?.") and text_at(tokens, index + 2) == option:
                if text_at(tokens, index + 3) != "=":
                    return State.EXISTS
            elif before == "=" and text_at(tokens, index - 2) == "}" and after in (";", ","):
                opening = tokens.opening.get(index - 2, index)
                state = _taken(tokens, opening, option)
                if state is State.EXISTS:
                    return state
                unclear |= state is State.UNKNOWN
                continue
            elif before in ("(", ",") and after in (",", ")") and calls:
                # helper(options)
                state = self._handed_on(path, tokens, index, option, calls - 1)
                if state is State.EXISTS:
                    return state
                unclear |= state is State.UNKNOWN
                continue
            # `new`, a call or typeof cannot be meant for an object with options.
            is_member = after in (".", "?.") and is_harmless(tokens, index, index)
            unclear |= not is_member and (before not in ("!", "typeof") or after in ("[", "("))
        return State.UNKNOWN if unclear else State.MISSING

    def _handed_on(self, path: str, tokens: Tokens, index: int, option: str, calls: int) -> State:
        """Whether the function that gets the object at ``index`` reads the option."""
        position = 0
        index -= 1
        while index > 0 and text_at(tokens, index) != "(":
            position += text_at(tokens, index) == ","
            text = text_at(tokens, index)
            if text == "...":
                return State.UNKNOWN  # It stands for any number of arguments.
            index = tokens.opening.get(index, 0) if text in (")", "]", "}") else index
            index -= 1
        name = index - 1
        if name < 0 or tokens[name].kind != "name" or text_at(tokens, name - 1) in (".", "?."):
            return State.UNKNOWN
        places = self._local(path, tokens, tokens[name].text, MAX_STEPS)
        return self._all_read(places, position, option, calls)


def _exports(tokens: Tokens, name: str) -> Iterator[tuple[str, str]]:
    """Where the file exports ``name``: "at" a token, a "local" variable or "from" a file."""
    for index, token in enumerate(tokens):
        if token.kind != "name":
            continue
        before = text_at(tokens, index - 1)
        is_list = text_at(tokens, index - 4) == "&&"
        if token.text == "export" and before not in (".", "?."):
            yield from _exported_by(tokens, index + 1, name)
        elif token.text == "exports" and before not in ("?.",):
            after = text_at(tokens, index + 1)
            if after == "." and text_at(tokens, index + 2) == name:
                is_set = text_at(tokens, index + 3) == "="
                if is_set and not _is_placeholder(tokens, index + 4):
                    yield "at", str(index + 4)
            elif after == "," and index + 2 < len(tokens):
                yield from _defined_by(tokens, index + 2, name)
            elif after == "=" and text_at(tokens, index + 2) == "{" and before == ".":
                # But not in esbuild's list of names: 0 && (module.exports = { ... })
                yield from () if is_list else _listed(tokens, index + 2, name)
        elif token.text in ("__export", "_export") and text_at(tokens, index + 1) == "(":
            brace = index + 4
            is_other = text_at(tokens, index + 2) != "exports"  # That was handled above.
            if text_at(tokens, brace) == "{" and is_other:
                yield from _listed(tokens, brace, name)


def _is_placeholder(tokens: Tokens, index: int) -> bool:
    """Whether this is ``exports.a = void 0`` or ``exports.a = exports.b = ...``."""
    return text_at(tokens, index) in ("void", "exports", "undefined")


def _exported_by(tokens: Tokens, index: int, name: str) -> Iterator[tuple[str, str]]:
    text = text_at(tokens, index)
    if text == "async":
        index += 1
        text = text_at(tokens, index)
    if text in ("function", "class") and text_at(tokens, index + 1) == name:
        yield "at", str(index)
    elif text in ("const", "let", "var") and text_at(tokens, index + 1) == name:
        if text_at(tokens, index + 2) == "=":
            # Others may change later.
            yield ("at", str(index + 3)) if text == "const" else ("local", name)
    elif text == "{":
        end = closing(tokens, index)
        is_from = text_at(tokens, end + 1) == "from" and end + 2 < len(tokens)
        for local, exported, _ in names_in_braces(tokens, index):
            if exported == name:
                yield ("from", f"{tokens[end + 2].value}\n{local}") if is_from else ("local", local)


def _defined_by(tokens: Tokens, index: int, name: str) -> Iterator[tuple[str, str]]:
    """In defineProperty(exports, "name", { get: function () { return value; } })"""
    if text_at(tokens, index) == "{":
        yield from _listed(tokens, index, name)
        return
    if tokens[index].kind != "string" or tokens[index].value != name:
        return
    end = closing(tokens, tokens.opening.get(index, index))
    for position in range(index, min(index + 25, len(tokens))):
        text = text_at(tokens, position)
        if text == "return" or (text == "=>" and text_at(tokens, position + 1) != "{"):
            yield "at", str(position + 1)
            return
        if text == ";" or position > end > index:
            break
    yield "at", str(len(tokens))  # It is there, but not understood.


def _listed(tokens: Tokens, brace: int, name: str) -> Iterator[tuple[str, str]]:
    """In { name, name: value, name: () => value, name: function () { return value; } }"""
    end = closing(tokens, brace)
    index = brace + 1
    while index < end:
        token = tokens[index]
        value = token.value if token.kind == "string" else token.text
        after = text_at(tokens, index + 1)
        if value == name and after in (",", "}"):
            yield "local", name
        elif value == name and after == ":":
            start = index + 2
            if [text_at(tokens, i) for i in range(start, start + 3)] == ["(", ")", "=>"]:
                start += 3
            elif text_at(tokens, start) == "function" and text_at(tokens, start + 4) == "return":
                start += 5
            yield "at", str(start)
        while index < end and text_at(tokens, index) != ",":
            index = closing(tokens, index) if text_at(tokens, index) in ("(", "[", "{") else index
            index += 1
        index += 1


def _imports(tokens: Tokens, name: str) -> Iterator[tuple[str, str]]:
    """The file and the name there, for a name that an import statement binds."""
    for index in tokens.names.get("import", ()):
        if text_at(tokens, index + 1) != "{":
            continue
        end = closing(tokens, index + 1)
        if text_at(tokens, end + 1) == "from" and end + 2 < len(tokens):
            for original, local, _ in names_in_braces(tokens, index + 1):
                if local == name:
                    yield tokens[end + 2].value, original


def _required(tokens: Tokens, name: str) -> str | None:
    """The file in ``const name = require("./file")``."""
    found = []
    for index in tokens.names.get(name, ()):
        if index < len(tokens) - 5 and text_at(tokens, index + 1) == "=":
            is_call = [text_at(tokens, i) for i in (index + 2, index + 3)] == ["require", "("]
            found.append(tokens[index + 4].value if is_call else "")
    return found[0] or None if len(found) == 1 else None


def _constructor(tokens: Tokens, index: int) -> int:
    """Where the parameters of a class start, or 0 if it has no constructor."""
    while index < len(tokens) and text_at(tokens, index) != "{":
        index += 1
    end = closing(tokens, index)
    index += 1
    while index < end:
        text = text_at(tokens, index)
        if text == "constructor" and text_at(tokens, index + 1) == "(":
            return index + 1
        index = closing(tokens, index) + 1 if text in ("(", "[", "{") else index + 1
    return 0


def _parameter(tokens: Tokens, start: int, position: int) -> int | None:
    """The first token of a parameter, or None if there is no such parameter."""
    if text_at(tokens, start) != "(":
        return start if position == 0 else None  # x => ...
    end = closing(tokens, start)
    index = start + 1
    while index < end and position:
        if text_at(tokens, index) == ",":
            position -= 1
        elif text_at(tokens, index) in ("(", "[", "{"):
            index = closing(tokens, index)
        index += 1
    return index if index < end else None


def _taken(tokens: Tokens, brace: int, option: str) -> State:
    """Whether ``{ a, b: c, d = 1 }`` takes the option out of an object."""
    if any(name == option for name, _, _ in names_in_braces(tokens, brace)):
        return State.EXISTS
    index, end = brace + 1, closing(tokens, brace)
    while index < end:
        text = text_at(tokens, index)
        if text == "..." or (text == "[" and text_at(tokens, index - 1) in ("{", ",")):
            return State.UNKNOWN
        index = closing(tokens, index) + 1 if text in ("(", "[", "{") else index + 1
    return State.MISSING
