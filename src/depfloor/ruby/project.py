"""Read the dependencies in a gemspec or a Gemfile, without running it, and find the sources."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ..files import line_and_column, line_starts, read_inside
from ..javascript.project import without_links
from ..metadata import ProjectError
from .tokens import Tokens, tokenize
from .version import GemVersion, Requirement

IGNORE = re.compile(r"#[^\n]*\bdepfloor:\s*ignore\b")
ADD = {"add_dependency", "add_runtime_dependency"}
# Groups of a Gemfile that do not matter where the project runs.
NOT_RUN = {
    "development", "test", "tests", "ci", "doc", "docs", "documentation", "lint", "rubocop",
    "benchmark", "benchmarks", "debug", "tools", "danger", "local", "staging_tools",
}  # fmt: skip
ELSEWHERE = {"git", "github", "gist", "bitbucket", "path", "source"}
PUBLIC = re.compile(r"https?://(?:index\.)?rubygems\.org/?")
FOLDERS = ("lib", "app", "config", "exe", "bin")
NOT_LOADED = {
    "vendor", "spec", "specs", "test", "tests", "features", "node_modules", "bundle", "tmp",
    "log", "benchmark", "benchmarks", "example", "examples", "sample", "samples", "doc", "docs",
    "fixtures", "templates", "coverage", "pkg", "sorbet", "rbi", "sig",
}  # fmt: skip


@dataclass
class RubyDependency:
    name: str
    requirement: Requirement

    def filter(self, releases: Iterable[GemVersion]) -> list[GemVersion]:
        """The versions that Bundler could install."""
        return self.requirement.filter(releases)

    @property
    def has_floor(self) -> bool:
        return self.requirement.has_floor

    @property
    def declared(self) -> str:
        return self.requirement.text


@dataclass
class RubyProject:
    root: Path
    dependencies: list[RubyDependency]
    sources: list[Path]
    ignore: set[str] = field(default_factory=set)
    skipped: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class _Declared:
    """What one file says."""

    found: dict[str, RubyDependency] = field(default_factory=dict)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    ignore: set[str] = field(default_factory=set)

    def add(self, name: str, parts: list[str] | None) -> None:
        if parts is None:
            self.skip(name, "its versions are computed")
            return
        try:
            requirement = Requirement.parse(parts)
        except ValueError:
            self.skip(name, "not a requirement that RubyGems understands")
            return
        if name in self.found or any(n == name for n, _ in self.skipped):
            self.skip(name, "declared more than once")
            return
        self.found[name] = RubyDependency(name, requirement)

    def skip(self, name: str, reason: str) -> None:
        self.found.pop(name, None)
        if not any(n == name for n, _ in self.skipped):
            self.skipped.append((name, reason))


@dataclass
class _Call:
    """The arguments of ``gem`` or ``add_dependency``, as far as they are written out."""

    name: str | None = None
    parts: list[str] | None = field(default_factory=list)  # None if computed
    options: dict[str, set[str]] = field(default_factory=dict)
    clear: bool = True


def is_project(root: Path) -> bool:
    return (root / "Gemfile").is_file() or any(root.glob("*.gemspec"))


def load_project(root: Path) -> RubyProject:
    manifests = sorted(p.name for p in root.glob("*.gemspec") if p.is_file())
    if not manifests and not (root / "Gemfile").is_file():
        raise ProjectError(f"there is no gemspec and no Gemfile in {root}")
    declared = _Declared()
    for name in manifests or ["Gemfile"]:
        try:
            text = read_inside(root, name).decode("utf-8-sig", "replace")
        except OSError as exc:
            raise ProjectError(f"cannot read {name}: {exc}") from exc
        tokens = tokenize(text)
        if not tokens.reliable:
            raise ProjectError(f"{name} cannot be read reliably")
        _Manifest(name, text, tokens, declared, not manifests).read()
    sources, links = without_links(root, find_sources(root))
    return RubyProject(
        root, list(declared.found.values()), sources, declared.ignore, declared.skipped + links
    )


def find_sources(root: Path) -> list[Path]:
    bases = [root / f for f in FOLDERS if (root / f).is_dir() and not (root / f).is_symlink()]
    files = {p for p in root.glob("*.rb") if p.is_file()}
    if not any((root / f).is_dir() for f in ("lib", "app")):
        bases = [root]
    for base in bases:
        for folder, folders, names in os.walk(base):
            here = Path(folder)
            if here != root and any(n == "Gemfile" or n.endswith(".gemspec") for n in names):
                folders.clear()  # A project of its own.
                continue
            folders[:] = [f for f in folders if f.lower() not in NOT_LOADED and f[0] != "."]
            files.update(here / name for name in names if name.endswith(".rb"))
    return sorted(files)


class _Manifest:
    def __init__(
        self, name: str, text: str, tokens: Tokens, declared: _Declared, is_gemfile: bool
    ) -> None:
        self.name = name
        self.tokens = tokens
        self.declared = declared
        self.is_gemfile = is_gemfile
        self.starts = line_starts(text)
        self.lines = text.split("\n")
        self.private = False  # a source other than rubygems.org is for all gems

    def read(self) -> None:
        tokens = self.tokens
        blocks: list[tuple[int, str]] = []  # where they end, and why gems in them are left out
        for index, token in enumerate(tokens.items):
            while blocks and index > blocks[-1][0]:
                blocks.pop()
            if token.kind not in ("name", "method"):
                continue
            if not self.is_gemfile:
                if token.text in ADD and tokens.is_sign(index - 1, ".", "&."):
                    self._add(index, "")
            elif token.kind == "method":
                continue
            elif token.text in (
                "group",
                "path",
                "git",
                "github",
                "source",
                "platforms",
                "install_if",
            ):
                block = self._block(index)
                if block is not None:
                    blocks.append((block, self._reason(index, token.text)))
                elif token.text == "source":
                    where = tokens.items[index + 1 + tokens.is_sign(index + 1, "(")]
                    self.private |= not (
                        (where.kind == "string" and PUBLIC.fullmatch(where.text))
                        or where.text == "rubygems"
                    )
            elif token.text == "gem":
                reasons = [reason for _, reason in blocks if reason]
                self._add(index, "group" if "group" in reasons else "".join(reasons[:1]))
            elif token.text == "eval_gemfile":
                self.declared.skip("eval_gemfile", "gems in other files are not read")

    def _block(self, index: int) -> int | None:
        """Where the block that belongs to this call ends."""
        tokens = self.tokens
        index += 1
        while index < len(tokens.items) and tokens.kind(index) != "line":
            if tokens.is_key(index, "do") or tokens.is_sign(index, "{"):
                return tokens.end(index)
            index = tokens.end(index) + 1 if tokens.is_sign(index, "(", "[") else index + 1
        return None

    def _reason(self, index: int, word: str) -> str:
        if word in ("platforms", "install_if"):
            return ""
        if word == "group":
            names = set()
            while self.tokens.kind(index) != "line" and not self.tokens.is_key(index, "do"):
                if self.tokens.kind(index) in ("symbol", "string"):
                    names.add(self.tokens.items[index].text)
                index += 1
            return "group" if names and names <= NOT_RUN else ""
        if word == "source":
            where = self.tokens.items[index + 1 + self.tokens.is_sign(index + 1, "(")]
            if where.kind == "string" and PUBLIC.fullmatch(where.text):
                return ""
        return "comes from another source than rubygems.org"

    def _add(self, index: int, reason: str) -> None:
        call = self._arguments(index)
        line, _ = line_and_column(self.starts, self.tokens.items[index].position)
        declared = self.declared
        groups = call.options.get("group", set()) | call.options.get("groups", set())
        if reason == "group" or (groups and groups <= NOT_RUN):
            return
        if call.name is None:
            declared.skip(f"line {line} of {self.name}", "the name of the gem is computed")
        elif IGNORE.search(self.lines[line - 1]):
            declared.ignore.add(call.name)
        elif reason or self.private or ELSEWHERE & call.options.keys():
            declared.skip(call.name, reason or "comes from another source than rubygems.org")
        else:
            declared.add(call.name, call.parts if call.clear else None)

    def _arguments(self, index: int) -> _Call:
        tokens, call = self.tokens, _Call()
        index += 1
        end = tokens.end(index) if tokens.is_sign(index, "(") else len(tokens.items)
        index += tokens.is_sign(index, "(")
        option: str | None = None
        first = True
        while index < end:
            token = tokens.items[index]
            if token.kind == "line":
                if end == len(tokens.items):
                    break
            elif token.kind == "label" or (
                token.kind in ("symbol", "string") and tokens.is_sign(index + 1, "=>")
            ):
                option = token.text
                call.options[option] = set()
                index += token.kind != "label"
            elif option is not None:
                if token.kind in ("symbol", "string"):
                    call.options[option].add(token.text)
            elif token.kind == "key" and token.text in ("if", "unless"):
                if end == len(tokens.items):
                    break  # What follows is about when it is needed, not about versions.
                call.clear = False
            elif token.kind == "string" and not token.dynamic:
                if first:
                    call.name = token.text
                elif call.parts is not None:
                    call.parts.append(token.text)
                first = False
            elif token.kind == "method" and token.text == "freeze":
                pass
            elif not (token.kind == "sign" and token.text in (",", "[", "]", ".")):
                call.clear = False
                first = False
            index += 1
        if call.name is not None and not re.fullmatch(r"[\w.-]{1,150}", call.name):
            call.name = None
        return call
