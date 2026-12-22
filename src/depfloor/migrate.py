"""Change Python code so that it works with a newer version of a dependency.

Only what has one sure replacement is changed: a name that the maker says to use instead, the
same code under another name or in another module, a keyword that got another name, and
arguments that have to be given by name now. Every changed file is read again: if it is not
what was meant, it stays as it was.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from difflib import unified_diff
from pathlib import Path

from .api import Call, Package, State, Symbol
from .check import Finding, Result, is_call
from .files import read_source
from .surface import _function
from .usage import Usage, find_in

NO_REPLACEMENT = "no replacement is known for sure"


@dataclass
class Done:
    finding: Finding
    usage: Usage
    text: str  # what is used now
    works_before: bool


@dataclass
class Left:
    finding: Finding
    usage: Usage
    reason: str


@dataclass
class Migration:
    files: dict[Path, tuple[bytes, bytes]] = field(default_factory=dict)  # before and after
    done: list[Done] = field(default_factory=list)
    left: list[Left] = field(default_factory=list)
    unsure: list[str] = field(default_factory=list)  # names that may or may not be gone


@dataclass
class _Edit:
    start: int
    end: int
    text: str


class _ByHandError(Exception):
    """It cannot be changed safely; the message says why."""


def plan(result: Result, flags: set[str]) -> Migration:
    """What to change. Nothing is written."""
    found = Migration()
    by_file: dict[Path, list[tuple[Finding, Usage]]] = defaultdict(list)
    for finding in result.findings:
        if finding.kind == "removed":
            for usage in finding.usages:
                by_file[usage.path].append((finding, usage))
    for path, entries in sorted(by_file.items()):
        _file(path, entries, result, flags, found)
    return found


def _file(
    path: Path,
    entries: list[tuple[Finding, Usage]],
    result: Result,
    flags: set[str],
    found: Migration,
) -> None:
    done: list[Done] = []
    left: list[Left] = []
    try:
        if path.suffix != ".py":
            raise _ByHandError("notebooks are not changed")
        source = _Source(path)
    except (_ByHandError, OSError, ValueError, SyntaxError) as exc:
        found.left += [Left(f, u, str(exc)) for f, u in entries]
        return
    for finding, usage in entries:
        try:
            text, before = source.change(finding, usage, result)
            done.append(Done(finding, usage, text, before))
        except _ByHandError as exc:
            left.append(Left(finding, usage, str(exc)))
    changed = source.result()
    if done and not _is_right(changed, path, done, left, flags):
        left += [Left(d.finding, d.usage, "it could not be changed safely") for d in done]
        done = []
    if done:
        found.files[path] = source.whole, source.mark + changed
    found.done += done
    found.left += left


def _is_right(
    changed: bytes, path: Path, done: list[Done], left: list[Left], flags: set[str]
) -> bool:
    try:
        usages = find_in(changed, path, flags)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    there = [str(u.symbol) for u in usages if not is_call(u.symbol)]
    kept = {str(entry.finding.symbol) for entry in left}
    for entry in done:
        symbol = entry.finding.symbol
        if is_call(symbol):
            continue
        if str(symbol) in there and str(symbol) not in kept:
            return False
        if entry.finding.instead and str(entry.finding.instead.symbol) not in there:
            return False
    return True


class _Source:
    def __init__(self, path: Path) -> None:
        self.whole = read_source(path)
        self.mark = b"\xef\xbb\xbf" if self.whole.startswith(b"\xef\xbb\xbf") else b""
        self.data = self.whole[len(self.mark) :]
        self.data.decode("utf-8")
        for line in self.data.split(b"\n", 2)[:2]:
            coding = re.match(rb"[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)", line)
            if coding and coding[1].lower().replace(b"_", b"-") not in (b"utf-8", b"utf8"):
                raise _ByHandError("the file is not in UTF-8")
        self.tree = ast.parse(self.data)
        self.starts = [0, *(m.end() for m in re.finditer(rb"\r\n|\r|\n", self.data))]
        self.edits: list[_Edit] = []
        # Imports that are written anew, with what each name comes from.
        self.imports: dict[ast.ImportFrom, dict[ast.alias, tuple[str, str]]] = {}

    def _at(self, line: int, column: int) -> int:
        return self.starts[line - 1] + column

    def _start(self, node: ast.expr | ast.stmt | ast.alias | ast.keyword) -> int:
        return self._at(node.lineno, node.col_offset)

    def _end(self, node: ast.expr | ast.stmt | ast.alias) -> int:
        return self._at(node.end_lineno or 0, node.end_col_offset or 0)

    def _nodes(self, usage: Usage) -> Iterator[ast.AST]:
        for node in ast.walk(self.tree):
            if (
                getattr(node, "lineno", 0) == usage.line
                and getattr(node, "col_offset", -1) == usage.column - 1
            ):
                yield node

    def change(self, finding: Finding, usage: Usage, result: Result) -> tuple[str, bool]:
        """What is used now, and whether that works with the older version, too."""
        symbol: Symbol = finding.symbol
        if is_call(symbol):
            return self._name_arguments(finding, usage, result)
        instead = finding.instead
        if instead is None or not instead.is_sure:
            raise _ByHandError(NO_REPLACEMENT)
        new: Symbol = instead.symbol
        if isinstance(symbol.keyword, str) and isinstance(new.keyword, str):
            self._keyword(symbol.keyword, new.keyword, usage)
        elif not symbol.attrs or not new.attrs:
            raise _ByHandError("a whole module is in another place")
        else:
            self._name(symbol, new, usage)
        return instead.text, instead.works_before

    def _keyword(self, old: str, new: str, usage: Usage) -> None:
        for call in ast.walk(self.tree):
            if not isinstance(call, ast.Call):
                continue
            for keyword in call.keywords:
                value = keyword.value
                place = value.lineno, value.col_offset
                if keyword.arg == old and place == (usage.line, usage.column - 1):
                    if any(k.arg == new for k in call.keywords):
                        raise _ByHandError(f"the call has {new}= already")
                    start = self._start(keyword)
                    self._replace(start, start + len(old.encode()), old, new)
                    return
        raise _ByHandError("it was not found in the file")

    def _replace(self, start: int, end: int, old: str, new: str) -> None:
        if self.data[start:end] != old.encode():
            raise _ByHandError("it is written in an unusual way")
        self.edits.append(_Edit(start, end, new))

    def _name(self, symbol: Symbol, new: Symbol, usage: Usage) -> None:
        old = symbol.attrs[-1]
        nodes = list(self._nodes(usage))
        for alias in nodes:
            if isinstance(alias, ast.alias):
                self._import(alias, symbol, new)
                return
        named = [n for n in nodes if isinstance(n, ast.Attribute) and n.attr == old]
        if len(named) != 1:
            raise _ByHandError("it is written in an unusual way")
        if new.module != symbol.module or new.attrs[:-1] != symbol.attrs[:-1]:
            raise _ByHandError(f"it is in another module now: {new}")
        end = self._end(named[0])
        self._replace(end - len(old.encode()), end, old, new.attrs[-1])

    def _import(self, alias: ast.alias, symbol: Symbol, new: Symbol) -> None:
        parents = [n for n in ast.walk(self.tree) if isinstance(n, ast.ImportFrom)]
        parent = next((n for n in parents if alias in n.names), None)
        if parent is None or len(new.attrs) != 1 or symbol.attrs != (alias.name,):
            raise _ByHandError(f"it is {new} now")
        self.imports.setdefault(parent, {})[alias] = ".".join(new.module), new.attrs[0]

    def _write_imports(self) -> None:
        """Keep the name that the rest of the file uses."""
        for node, changes in self.imports.items():
            module = node.module or ""
            if all(target == module for target, _ in changes.values()):
                for alias, (_, name) in changes.items():
                    start = self._start(alias)
                    text = name if alias.asname else f"{name} as {alias.name}"
                    self.edits.append(_Edit(start, start + len(alias.name.encode()), text))
                continue
            start, end = self._start(node), self._end(node)
            if b"#" in self.data[start:end]:
                raise _ByHandError("the import has comments")
            head = self.data[self.starts[node.lineno - 1] : start]
            indentation = head.decode() if not head.strip() else None
            if indentation is None or self._has_more(end):
                raise _ByHandError("the import shares its line")
            newline = "\r\n" if b"\r\n" in self.data else "\n"
            groups: dict[str, list[str]] = {}
            for alias in node.names:
                target, name = changes.get(alias, (module, alias.name))
                bound = alias.asname or alias.name
                is_same = name == bound and not alias.asname
                groups.setdefault(target, []).append(name if is_same else f"{name} as {bound}")
            lines = []
            for target, names in groups.items():
                line = f"from {target} import {', '.join(names)}"
                if len(indentation) + len(line) > 88 and len(names) > 1:
                    inner = "".join(f"{newline}{indentation}    {name}," for name in names)
                    line = f"from {target} import ({inner}{newline}{indentation})"
                lines.append(line)
            self.edits.append(_Edit(start, end, f"{newline}{indentation}".join(lines)))

    def _has_more(self, end: int) -> bool:
        rest = re.match(rb"[^\r\n]*", self.data[end:])
        return bool(rest and rest[0].strip() and not rest[0].strip().startswith(b"#"))

    def _name_arguments(self, finding: Finding, usage: Usage, result: Result) -> tuple[str, bool]:
        """``f(1, 2)`` becomes ``f(1, b=2)`` if ``b`` has to be given by name now."""
        symbol: Symbol = finding.symbol
        call = symbol.keyword
        releases = result.releases[finding.package]
        old, new = releases.package(finding.works), releases.package(finding.broken)
        if not isinstance(old, Package) or not isinstance(new, Package):
            raise _ByHandError(NO_REPLACEMENT)
        if not isinstance(call, Call):
            raise _ByHandError(NO_REPLACEMENT)
        plain = replace(symbol, keyword=None)
        before, after = _function(old, plain), _function(new, plain)
        if before is None or after is None:
            raise _ByHandError(NO_REPLACEMENT)
        was, now = (
            [a.arg for a in (*f.args.posonlyargs, *f.args.args) if a.arg not in ("self", "cls")]
            for f in (before, after)
        )
        given = was[len(now) : call.positional]
        only_named = {a.arg for a in after.args.kwonlyargs}
        fits = was[: len(now)] == now and len(was) >= call.positional > len(now)
        fixed = replace(symbol, keyword=Call(len(now), call.names | set(given)))
        if not fits or not only_named.issuperset(given) or new.state(fixed) is not State.EXISTS:
            raise _ByHandError(NO_REPLACEMENT)
        nodes = [
            n
            for n in self._nodes(usage)
            if isinstance(n, ast.Call)
            and len(n.args) == call.positional
            and {k.arg for k in n.keywords} == call.names
        ]
        if len(nodes) != 1:
            raise _ByHandError("it is written in an unusual way")
        edits = []
        for name, value in zip(given, nodes[0].args[len(now) :], strict=True):
            start = self._start(value)
            # In (a + b), the value starts after the bracket.
            is_first = value is nodes[0].args[0]
            in_brackets = self.data[:start].rstrip()[-1:] == b"(" and not is_first
            if isinstance(value, ast.GeneratorExp) or in_brackets:
                raise _ByHandError("an argument is in parentheses")
            edits.append(_Edit(start, start, f"{name}="))
        self.edits += edits
        works_before = old.state(fixed) is State.EXISTS
        return ", ".join(f"{name}=" for name in given), works_before

    def result(self) -> bytes:
        try:
            self._write_imports()
        except _ByHandError:
            return b"("  # Not Python, so that nothing is changed.
        data = self.data
        last = len(data) + 1
        for edit in sorted(self.edits, key=lambda e: (e.start, e.end), reverse=True):
            if edit.end > last:
                return b"("
            data = data[: edit.start] + edit.text.encode() + data[edit.end :]
            last = edit.start
        return data


def diff(found: Migration, root: Path) -> str:
    lines: list[str] = []
    for path, (before, after) in found.files.items():
        name = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix()
        old, new = (
            text.decode("utf-8-sig").replace("\r\n", "\n").splitlines() for text in (before, after)
        )
        lines += unified_diff(old, new, f"a/{name}", f"b/{name}", lineterm="")
    return "\n".join(lines)
