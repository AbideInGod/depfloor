"""Find what a Rust file uses from other crates."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Set
from pathlib import Path

from ..usage import IGNORE_COMMENT, Usage
from .crate import KINDS, RustSymbol
from .tokens import closing, tokenize, use_tree

IGNORE = re.compile(IGNORE_COMMENT.pattern.replace("#", "(?://|/\\*)", 1))
# Conditions that say nothing about the version of a dependency.
PLAIN_CONDITIONS = {
    "cfg", "cfg_attr", "not", "any", "all", "feature", "unix", "windows", "debug_assertions",
    "doc", "docsrs", "miri", "panic", "wasm", "loom", "proc_macro",
}  # fmt: skip


def test_files(path: Path) -> set[Path]:
    """The files and directories of modules that ``path`` only has for tests."""
    folder = path.parent if path.stem in ("lib", "main", "mod") else path.with_suffix("")
    finder = _Finder(path, path.read_bytes().decode("utf-8", "replace"), set())
    found = set()
    for _, last in finder.tests:
        if finder.texts[last] == ";" and finder.texts[last - 2] == "mod":
            name = finder.texts[last - 1]
            found |= {folder / f"{name}.rs", folder / name}
    return found


def trait_functions(path: Path) -> set[str]:
    """What the traits of a file may add to types of other crates."""
    tokens = tokenize(path.read_bytes().decode("utf-8", "replace"))
    found = set()
    for index, token in enumerate(tokens):
        if token.kind != "name" or token.text != "trait":
            continue
        while index < len(tokens) and tokens[index].text not in ("{", ";"):
            index += 1
        last = closing(tokens, index) if index < len(tokens) else index
        for position in range(index, min(last, len(tokens) - 1)):
            if tokens[position].text in ("fn", "const", "type"):
                found.add(tokens[position + 1].text)
    return found


def find_usages(path: Path, crates: Set[str]) -> list[Usage]:
    """``crates`` are the names of dependencies in the code."""
    return _Finder(path, path.read_bytes().decode("utf-8", "replace"), crates).usages


class _Finder:
    def __init__(self, path: Path, source: str, crates: Set[str]) -> None:
        self.path = path
        self.lines = [0, *(m.end() for m in re.finditer(r"\n", source))]
        self.ignored = {
            number for number, line in enumerate(source.split("\n"), 1) if IGNORE.search(line)
        }
        self.tokens = tokenize(source)
        self.texts = [t.text for t in self.tokens] + [""] * 4
        self.usages: list[Usage] = []
        self.guarded: list[tuple[int, int]] = []
        self.tests: list[tuple[int, int]] = []
        self._conditions()
        declared = self._declared()
        self.crates = set(crates) - declared
        self.bindings: dict[str, tuple[str, ...] | None] = {}
        imports: list[tuple[int, int]] = []
        self.imported: list[tuple[tuple[str, ...], str]] = []
        for index, token in enumerate(self.tokens):
            if token.text == "use" and token.kind == "name" and not self._in(self.tests, index):
                found, end = use_tree(self.tokens, index + 1)
                if self.texts[index + 1] == "<" or not found:
                    continue
                imports.append((index, end))
                for full, name, position in found:
                    self._import(full, name, position)
        # Traits are often only imported, as `D::make()` does not mention them.
        words = Counter(self.texts)
        self.with_traits = {
            full[0]
            for full, name in self.imported
            if name in ("*", "_") or (name[:1].isupper() and words[name] == 1)
        }
        for name in declared & self.bindings.keys():
            self.bindings[name] = None
        self._paths(imports)
        self.usages = [u for u in self.usages if not self._may_be_of_trait(u.symbol.path)]

    @staticmethod
    def _in(ranges: list[tuple[int, int]], index: int) -> bool:
        return any(a <= index <= b for a, b in ranges)

    def _record(self, path: tuple[str, ...], index: int) -> None:
        position = self.tokens[index].position
        line = bisect_right(self.lines, position)
        column = position - self.lines[line - 1] + 1
        guarded = line in self.ignored or self._in(self.guarded, index)
        self.usages.append(Usage(RustSymbol(path), self.path, line, column, guarded))

    def _may_be_of_trait(self, path: tuple[str, ...]) -> bool:
        """Whether a trait of another crate may provide ``Type::function``."""
        is_function = len(path) > 2 and path[-2][:1].isupper() and path[-1][:1].islower()
        return is_function and bool(self.with_traits - {path[0]})

    def _conditions(self) -> None:
        """Find what ``#[cfg(...)]`` applies to."""
        for index, text in enumerate(self.texts):
            whole = text == "#" and self.texts[index + 1] == "!"  # #![cfg(...)], for the file
            bracket = index + 1 + whole
            if text != "#" or self.texts[bracket] != "[" or self.texts[bracket + 1] != "cfg":
                continue
            end = closing(self.tokens, bracket)
            names = {t.text for t in self.tokens[bracket + 1 : end] if t.kind == "name"}
            last = len(self.tokens) if whole else end + 1
            while last < len(self.tokens) and self.texts[last] not in (";", ","):
                if self.texts[last] in ("(", "[", "{"):
                    is_block = self.texts[last] == "{"
                    last = closing(self.tokens, last)
                    if is_block and self.texts[last + 1] != ";":
                        break
                elif self.texts[last] in (")", "]", "}"):
                    break
                last += 1
            if "test" in names and "not" not in names:
                self.tests.append((index, last))
            elif any(n not in PLAIN_CONDITIONS and not n.startswith("target_") for n in names):
                self.guarded.append((index, last))

    def _declared(self) -> set[str]:
        """Names that the file defines itself."""
        found = set()
        for index, token in enumerate(self.tokens):
            if token.kind == "name" and token.text in KINDS | {"mod", "macro_rules"}:
                offset = 2 if self.texts[index + 1] in ("!", "mut") else 1
                found.add(self.texts[index + offset])
        return found

    def _import(self, full: tuple[str, ...], name: str, index: int) -> None:
        full = full[1:] if full[:1] == ("::",) else full
        head = full[0] if full else ""
        if head not in self.crates:
            if name != "*":
                self.bindings[name] = None
            return
        self._record(full, index)
        self.imported.append((full, name))
        if name not in ("*", "_"):
            known = self.bindings.setdefault(name, full)
            if known != full:
                self.bindings[name] = None

    def _paths(self, imports: list[tuple[int, int]]) -> None:
        index = -1
        ends = dict(imports)
        while (index := index + 1) < len(self.tokens):
            if index in ends:
                index = ends[index]
                continue
            token = self.tokens[index]
            if token.kind != "name" or self.texts[index + 1] != "::":
                continue
            before = self.texts[index - 1] if index else ""
            inside = before == "::" and index > 1 and self.tokens[index - 2].kind == "name"
            if inside or before in (".", "$"):
                continue
            path = [token.text]
            last = index
            while self.texts[last + 1] == "::" and self.tokens[last + 2].kind == "name":
                last += 2
                path.append(self.texts[last])
            if token.text in self.bindings:
                base = self.bindings[token.text]
            else:
                base = (token.text,) if token.text in self.crates else None
            if base and len(path) > 1 and not self._in(self.tests, index):
                self._record((*base, *path[1:]), last)
            index = last
