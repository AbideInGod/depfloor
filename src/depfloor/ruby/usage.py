"""List the constants and class methods that Ruby code uses, and what it asks about."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path

from ..files import line_and_column, line_starts, read_source
from .package import Names, Reader, Used
from .package import Path as Names_
from .tokens import tokenize

MAX_FILE = 2 * 1024 * 1024
IGNORE = re.compile(r"#[^\n]*\bdepfloor:\s*ignore\b")
ASKS = {
    "respond_to?", "method_defined?", "const_defined?", "instance_method", "method",
    "instance_methods", "public_method_defined?", "private_method_defined?", "constants",
    "public_instance_methods", "methods", "singleton_methods", "const_source_location",
    "const_get", "safe_constantize", "autoload?",
}  # fmt: skip
VERSIONS = {"version", "gem_version", "release", "version_string"}
ERRORS = {"NameError", "NoMethodError", "LoadError", "ScriptError", "Exception"}
CONDITIONS = {"if", "unless", "case", "def", "begin", "while", "until"}
LOADS = {"require", "require_relative", "load", "autoload", "require_dependency"}


@dataclass(frozen=True)
class Place:
    used: Used
    line: int
    column: int
    guarded: bool


@dataclass
class Found:
    places: list[Place] = field(default_factory=list)
    declared: set[Names_] = field(default_factory=set)
    asked: set[str] = field(default_factory=set)  # the first names; "" is for any gem
    exact: set[Names_] = field(default_factory=set)  # what ``defined?`` asks about
    # What a question decides about: names of files and constants, by what it asks about.
    choices: list[tuple[str, set[str], set[Names_]]] = field(default_factory=list)


def read_file(path: Path) -> Found:
    text = read_source(path, MAX_FILE).decode("utf-8", "replace").removeprefix("\ufeff")
    tokens = tokenize(text)
    if not tokens.reliable:
        raise OSError("cannot be read reliably")
    reader = Reader(tokens, Names(), collect=True)
    reader.read()
    used = reader.used or []
    found = Found(declared={path for path, _ in reader.declared})
    items = tokens.items
    lines_at = [i for i, token in enumerate(items) if token.kind == "line"]
    # The conditions and methods around each token, and what ``rescue`` belongs to.
    around: list[int] = [-1] * (len(items) + 1)
    stack: list[int] = []
    openers = {start for start in tokens.closing if items[start].kind == "key"}
    caught: list[tuple[int, int]] = []
    for index, token in enumerate(items):
        if stack and index == tokens.closing[stack[-1]]:
            stack.pop()
        if index in openers:
            stack.append(index)
        conditions = stack[-1] if stack and items[stack[-1]].text in CONDITIONS else -1
        around[index] = conditions
        if token.kind == "key" and token.text == "rescue":
            end = _next(lines_at, index, len(items))
            named = {t.text for t in items[index:end] if t.kind == "const"}
            if named & ERRORS and stack:
                caught.append((stack[-1], tokens.closing[stack[-1]]))
    caught.sort()

    def span(index: int) -> tuple[int, int]:
        start = around[index]
        if start >= 0:
            return start, tokens.closing[start]
        before = bisect_right(lines_at, index)
        return (lines_at[before - 1] if before else 0), _next(lines_at, index, len(items))

    questions: list[tuple[str, int]] = []
    for use in used:
        names, index = use.reference.names, use.index
        before = index - 1 - tokens.is_sign(index - 1, "::")
        before -= tokens.is_sign(before, "(")
        if tokens.text(before) == "defined?":
            found.exact.add(names)
            questions.append((names[0], index))
        elif names[0] == "Gem" and (
            len(names) == 1 or names[1] in ("Version", "Requirement", "Dependency", "Specification")
        ):
            questions.append(("", index))
        elif any("VERSION" in name for name in names[1:]) or use.member in VERSIONS | ASKS:
            if use.member in ("const_get", "const_defined?") and names in (
                ("Object",),
                ("Kernel",),
            ):
                argument = index + 2 * len(names) + 1
                argument += tokens.is_sign(argument, "(")
                name = items[argument].text if argument < len(items) else ""
                first = re.match(r"(?:::)?([A-Z]\w*)", name)
                questions.append((first[1] if first else "", index))
                if first:
                    found.exact.add(tuple(name.strip(":").split("::")))
            elif names[0] != "RUBY_VERSION":
                questions.append((names[0], index))
    for index, token in enumerate(items):
        if token.kind == "method" and token.text in ("const_defined?", "safe_constantize"):
            receiver = items[index - 2] if index > 1 else None
            if receiver and receiver.kind == "string":
                first = re.match(r"(?:::)?([A-Z]\w*)", receiver.text)
                questions.append((first[1] if first else "", index))
            elif not receiver or receiver.kind != "const":
                questions.append(("", index))
    done: set[tuple[str, int]] = set()
    positions = [use.index for use in used]
    for name, index in questions:
        found.asked.add(name)
        start, end = span(index)
        if (name, start) in done:
            continue
        done.add((name, start))
        files = {
            _plain(items[i].text)
            for i in range(start, min(end, len(items)))
            if items[i].kind == "string"
            and any(tokens.text(i - back) in LOADS for back in (1, 2, 3, 4))
        }
        low, high = bisect_right(positions, start), bisect_right(positions, end)
        found.choices.append((name, files, {u.reference.names for u in used[low:high]}))
    starts, lines = line_starts(text), text.split("\n")
    furthest = 0
    ends: list[int] = []
    for _, end in caught:
        furthest = max(furthest, end)
        ends.append(furthest)
    opened = [start for start, _ in caught]
    for use in used:
        line, column = line_and_column(starts, items[use.index].position)
        before = bisect_right(opened, use.index)
        handled = before > 0 and use.index < ends[before - 1]
        ignored = bool(IGNORE.search(lines[line - 1]))
        found.places.append(Place(use, line, column, handled or ignored))
    return found


def _next(positions: list[int], index: int, last: int) -> int:
    after = bisect_right(positions, index)
    return positions[after] if after < len(positions) else last


def _plain(path: str) -> str:
    return path.removesuffix(".rb").lstrip("./")
