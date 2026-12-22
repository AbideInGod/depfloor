"""Decide whether code that holds an object could add members to it.

CommonJS modules export an ordinary object, which any code that gets hold of it may
change. Nothing changes it if every variable that holds it is only used in ways that are
known to be harmless, such as reading a member.
"""

from __future__ import annotations

import re
from bisect import bisect_left

from .tokens import Tokens, closing

ASSIGNS = {
    "=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "&&=", "||=", "??=", "++", "--",
}  # fmt: skip
# Functions that only read what they are given, or that wrap it for reading.
# Only the helpers of compilers: others may have any name that begins like theirs.
READERS = re.compile(
    r"_?_?(?:interop(?:(?:_?[Rr]equire_?)?(?:_?[Dd]efault|_?[Ww]ildcard)|Namespace)"
    r"(?:Legacy|Compat|Default)?|import(?:Star|Default)|toESM|exportStar|_?export_star|export"
    r"|reExport)(?:\$?\d+)?"
)
STATEMENTS = {"if", "for", "while", "switch", "catch", "with"}


def text_at(tokens: Tokens, index: int) -> str:
    return tokens[index].text if 0 <= index < len(tokens) else ""


def is_harmless(tokens: Tokens, start: int, end: int, is_default: bool = False) -> bool:
    """Whether an expression at ``start`` to ``end``, which gives the object, cannot change it.

    ``is_default`` tells that its member ``default`` may be the object as well.
    """
    before, after = text_at(tokens, start - 1), text_at(tokens, end + 1)
    if before == "delete":
        return False
    if after in (".", "?."):
        member = end + 2
        if is_default and text_at(tokens, member) == "default":
            return is_harmless(tokens, start, member)
        return text_at(tokens, member + 1) not in ASSIGNS and not _is_target(tokens, member)
    if after == "[":
        last = closing(tokens, end + 1)
        return text_at(tokens, last + 1) not in ASSIGNS and not _is_target(tokens, last)
    if after == "(" or before in ("typeof", "new", "instanceof", "..."):
        return True
    if before == "," and text_at(tokens, start - 2) == "0" and after == ")":
        return text_at(tokens, start - 3) == "("  # (0, lib)()
    if before == "(" and after in (")", ","):
        called = text_at(tokens, start - 2)
        if text_at(tokens, start - 3) == "." and called in ("keys", "getOwnPropertyNames"):
            return text_at(tokens, start - 4) == "Object"
        return bool(READERS.fullmatch(called))
    return False


def _is_target(tokens: Tokens, end: int) -> bool:
    """Whether a member is assigned to in a pattern or a loop, as in ``[a.b] = c``."""
    after = text_at(tokens, end + 1)
    if after in ("of", "in"):
        return True
    if after not in ("]", "}", ","):
        return False
    for position in range(end + 1, min(end + 200, len(tokens))):
        text = text_at(tokens, position)
        if text in ("]", "}") and text_at(tokens, position + 1) in ("=", "of"):
            return True
        if text in (";", ")"):
            return False
    return False


def only_read(tokens: Tokens, name: str, is_default: bool = False) -> bool:
    """Whether nothing in the file can change what the variable holds."""
    key = name, is_default
    if key not in tokens.only_read:
        tokens.only_read[key] = _only_read(tokens, name, is_default)
    return tokens.only_read[key]


def _only_read(tokens: Tokens, name: str, is_default: bool) -> bool:
    for index in tokens.names.get(name, ()):
        before, after = text_at(tokens, index - 1), text_at(tokens, index + 1)
        if before in (".", "?."):
            continue
        if after == "=" and (before in ("const", "let", "var", ",", ";", "}", "{", "")):
            continue  # The variable gets its value.
        if before in ("import", "as") or (after == ":" and before in ("{", ",")):
            continue
        if before in ("let", "var") and after in (";", ","):
            continue
        if not is_harmless(tokens, index, index, is_default):
            return False
    return True


def changes(tokens: Tokens, index: int, is_default: bool) -> bool:
    """Whether the module whose name is the string at ``index`` may be changed here."""
    before = text_at(tokens, index - 1)
    if before in ("from", "import"):
        statement = bisect_left(tokens.statements, index) - 1
        start = tokens.statements[statement] if statement >= 0 else 0
        if index - start > 2000:
            return True
        if text_at(tokens, start) == "export":
            return False
        names = [text_at(tokens, start + 1)]
        for position in range(start + 1, index - 1):
            if text_at(tokens, position) == "{":
                # import { default as lib } gives the object, too.
                words = [text_at(tokens, i) for i in range(position, index)]
                if "default" in words:
                    names.append(words[words.index("default") + 2])
                break
            if text_at(tokens, position) == "as":
                names.append(text_at(tokens, position + 1))
        return not all(only_read(tokens, n, True) for n in names if n not in ("{", "*", ""))
    if before != "(" or text_at(tokens, index - 2) != "require":
        if tokens[index].value in (".", "./", "..", "../"):
            return False  # Just a string.
        return before != "(" or text_at(tokens, index - 2) not in ("resolve", "URL")
    start, end = index - 2, index + 1
    if text_at(tokens, end) != ")":
        return True
    wrapped = False
    while (
        text_at(tokens, start - 1) == "("
        and text_at(tokens, end + 1) in (")", ",")
        and READERS.fullmatch(text_at(tokens, start - 2))
    ):
        end = closing(tokens, start - 1)
        start -= 2
        wrapped = True
        while text_at(tokens, start - 1) == ".":  # tslib.__importStar
            start -= 2
    before, after = text_at(tokens, start - 1), text_at(tokens, end + 1)
    if before == "=":
        target = text_at(tokens, start - 2)
        if after in (".", "?.", "(", "["):
            return not is_harmless(tokens, start, end, is_default)
        if target == "}":
            return False  # const { a } = require("x")
        if text_at(tokens, start - 3) == ".":
            # What `module.exports = require("x")` passes on is read elsewhere.
            return [text_at(tokens, i) for i in range(start - 4, start - 1)] != [
                "module", ".", "exports",
            ]  # fmt: skip
        return not only_read(tokens, target, is_default)
    if wrapped or before in (";", "}", "{", "") and after in (";", "", "}"):
        return False
    return not is_harmless(tokens, start, end, is_default)


def changes_unnamed(tokens: Tokens) -> bool:
    """Whether a module may be changed that is loaded by a name that code composes."""
    for index, token in enumerate(tokens):
        if token.kind != "name":
            continue
        before, after = text_at(tokens, index - 1), text_at(tokens, index + 1)
        inner = tokens[index + 2] if index + 2 < len(tokens) else None
        is_used = text_at(tokens, index + 3) in (".", "[", "?.")
        if token.text in ("createRequire", "_load") and after == "(":
            is_require = before == "=" and text_at(tokens, index - 2) == "require"
            if not is_require and before != "function":
                return True
        elif token.text == "require" and after == "." and inner:
            if inner.text in ("cache", "context", "main") and (is_used or inner.text != "main"):
                return True
        elif token.text == "module" and before not in (".", "?.") and after == "." and inner:
            if is_used and inner.text in ("parent", "children", "constructor"):
                return True
        elif token.text in ("require", "import") and after == "(" and inner:
            if inner.kind == "string" or before in (".", "?.", "function"):
                continue
            end = closing(tokens, index + 1)
            if text_at(tokens, end + 1) == "{":  # A method with this name.
                continue
            if token.text == "import":
                return True
            target = text_at(tokens, index - 2)
            is_variable = before == "=" and text_at(tokens, index - 3) != "."
            is_variable &= target.isidentifier() and text_at(tokens, end + 1) not in (".", "[", "(")
            if is_variable and only_read(tokens, target):
                continue
            alone = before in (";", "}", "{", "") and text_at(tokens, end + 1) in (";", "}")
            if before != "return" and not alone and not is_harmless(tokens, index, end):
                return True
    return False


def uses_this(tokens: Tokens) -> bool:
    """Whether code outside of functions uses ``this``, which is the same as ``exports``."""
    opened: list[tuple[bool, bool]] = []  # whether each brace is of a function, or of a class
    functions = classes = 0  # how many of them
    # Variables that hold `this`, as in `var self = this`.
    held = {"this"} | {
        text_at(tokens, i - 2)
        for i, t in enumerate(tokens)
        if t.text == "this" and text_at(tokens, i - 1) == "=" and text_at(tokens, i + 1) != "."
    }
    for index, token in enumerate(tokens):
        if token.kind == "sign" and token.text == "{":
            is_class = _opens_class(tokens, index) or _makes_objects(tokens, index)
            opened.append((_opens_function(tokens, index), is_class))
            functions += opened[-1][0]
            classes += opened[-1][1]
        elif token.kind == "sign" and token.text == "}" and opened:
            is_function, is_class = opened.pop()
            functions -= is_function
            classes -= is_class
        elif token.kind == "name" and token.text in held and functions:
            # In lib.f(), `this` is lib. Names that are written out are looked for elsewhere.
            if text_at(tokens, index - 1) in (".", "?.") or classes:
                continue
            after = text_at(tokens, index + 1)
            if after == "[" and text_at(tokens, closing(tokens, index + 1) + 1) in ASSIGNS:
                return True
            before, called = text_at(tokens, index - 1), text_at(tokens, index - 2)
            is_plain = before == "(" and called in ("call", "apply", "bind", "if", "return")
            if before in ("(", ",") and after in (",", ")") and not is_plain:
                return True  # Object.assign(this, ...)
        elif token.kind == "name" and token.text == "this" and not functions:
            before, after = text_at(tokens, index - 1), text_at(tokens, index + 1)
            helper = after == "&&" or (before == "&&" and after in (".", "?."))
            # (function (global, factory) { ... })(this, function (exports) { ... })
            helper |= (
                before == "("
                and after == ","
                and "function"
                in (
                    text_at(tokens, index + 2),
                    text_at(tokens, index + 3),
                )
            )
            if not helper and before != ".":
                return True
    return False


def _opens_class(tokens: Tokens, index: int) -> bool:
    """Whether this is the brace of ``class A {`` or ``class A extends B {``."""
    return "class" in (text_at(tokens, i) for i in range(index - 6, index))


def _makes_objects(tokens: Tokens, index: int) -> bool:
    """Whether this opens a constructor, such as ``function Client() {``, or a method of one.

    There, ``this`` is a new object and not the module.
    """
    start = tokens.opening.get(index - 1)
    if start is None or text_at(tokens, index - 1) != ")":
        return False
    name = text_at(tokens, start - 1)
    function = start - 1 if name == "function" else start - 2
    if text_at(tokens, function) != "function":
        return False
    if name != "function" and name[:1].isupper():
        return True
    if text_at(tokens, function - 1) != "=":
        return False
    assigned = [text_at(tokens, i) for i in range(function - 6, function - 1)]
    return "prototype" in assigned or assigned[-1][:1].isupper()


def _opens_function(tokens: Tokens, index: int) -> bool:
    if text_at(tokens, index - 1) != ")":
        return _opens_class(tokens, index)
    start = tokens.opening.get(index - 1, 0)
    before = text_at(tokens, start - 1)
    return before not in STATEMENTS and before != ""
