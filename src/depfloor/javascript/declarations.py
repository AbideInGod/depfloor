"""Read what the TypeScript declarations of a package say about its classes.

They may lag behind the code, so they alone never prove that something is missing.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..deprecated import shorten
from .tokens import Tokens, closing, names_in_braces, tokenize

MODIFIERS = {
    "public", "private", "protected", "static", "readonly", "abstract", "declare", "override",
    "async", "get", "set", "accessor",
}  # fmt: skip
BEFORE = {"export", "declare", "default", "abstract", "async"}
KINDS = {"class", "interface", "function", "const", "let", "var", "enum", "namespace", "type"}
NAMES_AFTER = {"(", ":", "?", "<", "!", ";", ",", "}"}
OPERATORS = {"|", "&", "=>", ":", "=", "?", "<", ",", "extends", "keyof", "typeof", "is"}
# At the start of a line, so not what is only said about others.
DEPRECATED = re.compile(r"(?:^|\n)[ \t*]*@deprecated\b([^\n]*(?:\n[ \t]*\*?[ \t]*[^\s@*][^\n]*)*)")
MAX_COMMENT = 5_000
# From Node.js or JavaScript itself. What they bring is in INHERITED in package.py.
OF_NODE = {"EventEmitter", "Error"}
MAX_FILE = 4 * 1024 * 1024
MAX_READ = 16 * 1024 * 1024  # of one package
MAX_DEPTH = 20
MAX_FILES = 300  # to look for one name


@dataclass
class Members:
    """What objects of a class have."""

    names: set[str] = field(default_factory=set)
    hidden: set[str] = field(default_factory=set)  # private or static ones
    notes: dict[str, list[str | None]] = field(default_factory=dict)  # for each declaration
    complete: bool = True

    def add(self, other: Members) -> None:
        for name, notes in other.notes.items():
            if name not in self.names:  # Else the class has its own.
                self.notes[name] = notes
        self.names |= other.names
        self.hidden |= other.hidden
        self.complete &= other.complete


@dataclass
class _File:
    tokens: Tokens
    declared: dict[str, list[int]] = field(default_factory=dict)  # where "class" etc. are
    exports: dict[str, tuple[str | None, str]] = field(default_factory=dict)  # file, name
    imports: dict[str, tuple[str, str]] = field(default_factory=dict)
    stars: list[str] = field(default_factory=list)


class Declarations:
    def __init__(self, files: dict[str, bytes | None]) -> None:
        self.files = files
        self._read: dict[str, _File | None] = {}
        self._size = 0
        self._members: dict[tuple[str, str], Members | None] = {}

    # -- questions ---------------------------------------------------------

    def members(self, entry: str, name: str) -> Members | None:
        """What an object of the class has that ``entry`` exports as ``name``."""
        key = entry, name
        if key not in self._members:
            place = self._exported(entry, name, set())
            self._members[key] = self._class(*place, 0) if place else None
        return self._members[key]

    def deprecated(self, entry: str, name: str) -> str | None:
        """The note, or None if it is not deprecated, or not in all of its declarations."""
        place = self._exported(entry, name, set())
        file = self._file(place[0]) if place else None
        if not place or not file:
            return None
        found = [self._note(file.tokens, i) for i in file.declared.get(place[1], [])]
        return found[-1] if found and None not in found else None

    # -- finding -----------------------------------------------------------

    def resolve(self, path: str, target: str) -> str | None:
        if not target.startswith("."):
            return None
        base = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        options = [base]
        for ending, types in ((".js", ".d.ts"), (".mjs", ".d.mts"), (".cjs", ".d.cts")):
            if base.endswith(ending):
                options.append(base.removesuffix(ending) + types)
        options += [base + e for e in (".d.ts", ".d.mts", ".d.cts", ".ts")]
        options += [f"{base}/index{e}" for e in (".d.ts", ".d.mts", ".d.cts")]
        return next((o for o in options if o in self.files and not o.endswith(".js")), None)

    def _exported(self, path: str, name: str, seen: set[tuple[str, str]]) -> tuple[str, str] | None:
        """The file that declares what this one exports, and its name there."""
        if (path, name) in seen or len(seen) > MAX_FILES:
            return None
        seen.add((path, name))
        file = self._file(path)
        if file is None:
            return None
        if name in file.exports:
            source, original = file.exports[name]
            if source is None:
                return self._local(path, original, seen)
            target = self.resolve(path, source)
            return self._exported(target, original, seen) if target else None
        if name == "default":
            return None
        for star in file.stars:
            target = self.resolve(path, star)
            found = self._exported(target, name, seen) if target else None
            if found:
                return found
        return None

    def _local(self, path: str, name: str, seen: set[tuple[str, str]]) -> tuple[str, str] | None:
        """Where a name is declared that is used in a file."""
        file = self._file(path)
        if file is None:
            return None
        if name in file.declared:
            return path, name
        if name in file.imports:
            source, original = file.imports[name]
            target = self.resolve(path, source)
            return self._exported(target, original, seen) if target else None
        return None

    # -- reading files -----------------------------------------------------

    def _file(self, path: str) -> _File | None:
        if path not in self._read:
            data = self.files.get(path) or b""
            self._size += len(data)
            self._read[path] = None
            if data and len(data) <= MAX_FILE and self._size <= MAX_READ:
                tokens = tokenize(data.decode("utf-8", "replace"))
                if tokens.reliable:
                    self._read[path] = _scan(tokens)
        return self._read[path]

    def _note(self, tokens: Tokens, index: int) -> str | None:
        """What the comment before a declaration says about its deprecation."""
        while index > 0 and tokens[index - 1].text in BEFORE:
            index -= 1
        return _comment(tokens, index)

    def _class(self, path: str, name: str, depth: int) -> Members | None:
        file = self._file(path)
        if file is None or depth > MAX_DEPTH:
            return None
        result = Members()
        above = []
        for index in file.declared.get(name, []):
            kind = file.tokens[index].text
            if kind == "namespace":
                continue  # Only adds to the class itself.
            if kind not in ("class", "interface"):
                return None
            brace, bases = _heading(file.tokens, index + 2)
            if brace < 0:
                return None
            _body(file.tokens, brace, result)
            above += bases
        for base in above:
            place = self._local(path, base, set()) if base else None
            found = self._class(*place, depth + 1) if place and place != (path, name) else None
            if found:
                result.add(found)
            elif place or base not in OF_NODE:
                result.complete = False
        return result


def _comment(tokens: Tokens, index: int) -> str | None:
    before = tokens[index - 1] if index else None
    start = before.position + len(before.text) if before else 0
    text = tokens.source[start : tokens[index].position]
    if "@deprecated" not in text:
        return None
    # Like TypeScript, only the last of these comments, and none on the line of what is before.
    opening = text.rfind("/**")
    if opening < 0 or (before and "\n" not in text[:opening]):
        return None
    inside = text[opening + 3 :].partition("*/")[0][:MAX_COMMENT]
    found = DEPRECATED.search(inside)
    if not found:
        return None
    note = re.sub(r"\n\s*\*?", " ", found[1])
    return shorten(re.sub(r"\{@link(?:code|plain)?\s+([^}|\s]+)[^}]*\}", r"\1", note))


def _scan(tokens: Tokens) -> _File:
    file = _File(tokens)
    index = 0
    while index < len(tokens):
        token = tokens[index]
        text = token.text
        if token.kind == "sign" and text in ("(", "[", "{"):
            index = closing(tokens, index) + 1
            continue
        after = tokens[index + 1].text if index + 1 < len(tokens) else ""
        if token.kind == "name" and text == "import":
            index = _import(tokens, index, file)
        elif token.kind == "name" and text == "export":
            index = _export(tokens, index, file)
        elif (
            token.kind == "name"
            and text in KINDS
            and index + 1 < len(tokens)
            and tokens[index + 1].kind == "name"
            and (not index or tokens[index - 1].text not in (":", ".", "=", "|", "&", "<", ","))
        ):
            file.declared.setdefault(after, []).append(index)
            index += 2
        else:
            index += 1
    return file


def _source(tokens: Tokens, index: int) -> str | None:
    """The string in ``from "..."`` at ``index``."""
    if index + 1 < len(tokens) and tokens[index].text == "from":
        return tokens[index + 1].value if tokens[index + 1].kind == "string" else None
    return None


def _import(tokens: Tokens, index: int, file: _File) -> int:
    """import type D, { a as b } from "x"; the index of what may follow."""
    start = index + 1
    index = start
    default = ""
    brace = -1
    while index < min(start + 8, len(tokens)) and tokens[index].text != "from":
        text = tokens[index].text
        if text == "{":
            brace = index
            index = closing(tokens, index)
        elif text == "*" or text in ("(", "=", ";"):
            return index + 1
        elif tokens[index].kind == "name" and text != "type":
            default = text
        index += 1
    source = _source(tokens, index)
    if source is None:
        return start
    if default:
        file.imports[default] = source, "default"
    if brace >= 0:
        for name, local, _ in _names(tokens, brace):
            file.imports[local] = source, name
    return index + 2


def _names(tokens: Tokens, brace: int) -> list[tuple[str, str, bool]]:
    """Also those of ``{ type a }``, which are left out where only values matter."""
    found = list(names_in_braces(tokens, brace))
    end = closing(tokens, brace)
    for index in range(brace + 1, end - 1):
        if tokens[index].text == "type" and tokens[index - 1].text in ("{", ","):
            name = tokens[index + 1].text
            if name in ("as", ","):
                continue
            is_renamed = index + 3 < end and tokens[index + 2].text == "as"
            found.append((name, tokens[index + 3].text if is_renamed else name, False))
    return found


def _export(tokens: Tokens, start: int, file: _File) -> int:
    index = start + 1
    if index >= len(tokens):
        return index
    if tokens[index].text == "type" and index + 1 < len(tokens) and tokens[index + 1].text in "{*":
        index += 1
    text = tokens[index].text
    if text == "{":
        end = closing(tokens, index)
        source = _source(tokens, end + 1)
        for name, exported, _ in _names(tokens, index):
            file.exports[exported] = source, name
        return end + (3 if source else 1)
    if text == "*":
        source = _source(tokens, index + 1)
        if source:
            file.stars.append(source)
        return index + 1
    if text == "=" and index + 1 < len(tokens):
        file.exports["default"] = None, tokens[index + 1].text
        return index + 2
    is_default = text == "default"
    while index < len(tokens) and tokens[index].text in BEFORE:
        index += 1
    if index + 1 >= len(tokens):
        return index
    if tokens[index].text in KINDS and tokens[index + 1].kind == "name":
        name = tokens[index + 1].text
        file.exports["default" if is_default else name] = None, name
    elif is_default and tokens[index].kind == "name":
        file.exports["default"] = None, tokens[index].text
    return index  # What is declared here is recorded next.


def _heading(tokens: Tokens, index: int) -> tuple[int, list[str]]:
    """Where the body starts, and the names of what the class extends ("" if unclear)."""
    angle = 0
    bases: list[str] = []
    is_base = wants_name = False
    while index < len(tokens):
        text = tokens[index].text
        if text == "{" and not angle:
            return index, bases
        if text in ("(", "[", "{"):
            if is_base and not angle:
                bases.append("")
            index = closing(tokens, index)
        elif text == "<":
            angle += 1
        elif text == ">":
            angle -= 1
        elif not angle:
            if text == "extends":
                is_base = wants_name = True
            elif text == "implements":
                is_base = False
            elif text == "," and is_base:
                wants_name = True
            elif is_base and text == ".":
                bases[-1:] = [""]
            elif is_base and wants_name:
                bases.append(text)
                wants_name = False
            elif text == ";":
                break
        index += 1
    return -1, []


def _body(tokens: Tokens, brace: int, result: Members) -> None:
    end = closing(tokens, brace)
    index = brace + 1
    found: dict[str, list[str | None]] = {}
    while index < end:
        start = index
        words = set()
        while tokens[index].text in MODIFIERS and tokens[index + 1].text not in NAMES_AFTER:
            words.add(tokens[index].text)
            index += 1
        token = tokens[index]
        name = ""
        if token.kind in ("name", "string") and token.text != "constructor":
            name = token.value if token.kind == "string" else token.text
        elif token.text == "[" and tokens[index + 2].text == ":":
            result.complete = False  # [name: string]: any
        if name and (words & {"private", "protected", "static"} or name.startswith("#")):
            result.hidden.add(name)
        elif name:
            found.setdefault(name, []).append(_comment(tokens, start))
        index = _next_member(tokens, index, end)
    for name, notes in found.items():
        result.names.add(name)
        result.notes.setdefault(name, []).extend(notes)


def _next_member(tokens: Tokens, index: int, end: int) -> int:
    angle = 0
    first = index
    while index < end:
        text = tokens[index].text
        if (
            index > first
            and not angle
            and tokens.on_new_line(index)
            and tokens[index - 1].text not in OPERATORS
            and tokens[index].kind in ("name", "string")
            and text not in OPERATORS
        ):
            return index
        if text in ("(", "[", "{"):
            index = closing(tokens, index)
        elif text == "<":
            angle += 1
        elif text == ">":
            angle -= 1
        elif not angle and text in (";", ","):
            return index + 1
        index += 1
    return end


def entry_of(
    manifest: dict[str, Any], select: Callable[[], Any], files: dict[str, bytes | None],
    subpath: str, scripts: list[str],
) -> str | None:  # fmt: skip
    """The declarations for what an import gives."""
    options = list(_types(select()))
    if not subpath:
        options += [v for k in ("types", "typings") if isinstance(v := manifest.get(k), str)]
    for script in scripts:
        for ending, types in ((".js", ".d.ts"), (".mjs", ".d.mts"), (".cjs", ".d.cts")):
            if script.endswith(ending):
                options.append(script.removesuffix(ending) + types)
                options.append(script.removesuffix(ending) + ".d.ts")
    for option in options:
        path = posixpath.normpath(option)
        for ending in ("", ".d.ts", "/index.d.ts"):
            if path + ending in files and (path + ending).endswith((".d.ts", ".d.mts", ".d.cts")):
                return path + ending
    return None


def _types(target: Any, depth: int = 0) -> list[str]:
    """What stands below a condition "types", or is a declaration file itself."""
    if depth > MAX_DEPTH:
        return []
    if isinstance(target, str):
        return [target] if target.endswith((".d.ts", ".d.mts", ".d.cts")) else []
    if isinstance(target, dict):
        return [t for inner in target.values() for t in _types(inner, depth + 1)]
    if isinstance(target, list):
        return [t for inner in target for t in _types(inner, depth + 1)]
    return []
