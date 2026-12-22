"""Lua: packages on LuaRocks, whose modules are tables with names."""

from __future__ import annotations

import io
import json
import re
import zipfile
import zlib
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..api import ArchiveError, State, open_zip
from ..check import Result
from ..index import MAX_ARCHIVE, MAX_INDEX, PackageIndexError, TooLargeError, cache_dir, get
from ..javascript.project import without_links
from ..metadata import ProjectError
from ..ruby.version import GemVersion, Requirement
from ..upgrade import Upgrade
from ..usage import Usage
from . import engine
from .engine import Dependency, Item, TextProject, TextReleases, closing, hide, unpack

DEFAULT_REGISTRY = "https://luarocks.org/"
NAME = re.compile(r"[A-Za-z0-9][\w.-]{0,100}")
SOURCES = (".lua", ".c", ".cpp", ".cc", ".h", ".moon", ".rockspec", ".tl", ".fnl", ".lua.in")
_LONG = r"\[(?P<level>=*)\[(?:(?!\](?P=level)\]).)*+(?:\](?P=level)\])?"
_SHORT = r'"(?:[^"\\\n]|\\.)*+"?|\'(?:[^\'\\\n]|\\.)*+\'?'
COMMENT = re.compile(
    rf"(?P<keep>{_SHORT})|--(?:{_LONG}|[^\n]*)|(?P<text>{_LONG.replace('level', 'other')})",
    re.DOTALL,
)
HIDDEN = re.compile(rf"{_SHORT}|--(?:{_LONG}|[^\n]*)|{_LONG.replace('level', 'other')}", re.DOTALL)
REQUIRE = re.compile(r"(?<![\w.:])require\s*+(?:\(\s*+)?([\"'])([\w.\-/]+)\1\s*\)?")
KEYWORDS = {"and", "or", "not", "then", "do", "end", "if", "while", "until", "return", "local"}


# -- rockspecs -------------------------------------------------------------


class _Reader:
    """Reads what a rockspec assigns, without running it. What is computed becomes None."""

    TOKEN = re.compile(
        rf"\s+|--(?:{_LONG}|[^\n]*)"
        rf"|(?P<long>\[(?P<other>=*)\[(?:(?!\](?P=other)\]).)*+(?:\](?P=other)\])?)"
        rf"|(?P<short>{_SHORT})|(?P<name>[A-Za-z_]\w*)|(?P<number>\d[\w.]*)|(?P<sign>\.\.|.)",
        re.DOTALL,
    )

    def __init__(self, text: str) -> None:
        self.tokens: list[tuple[str, str]] = []
        for match in self.TOKEN.finditer(text):
            kind = next((k for k in ("long", "short", "name", "number", "sign") if match[k]), "")
            if kind:
                self.tokens.append((kind, match[kind]))
        self.place = 0

    def peek(self, ahead: int = 0) -> tuple[str, str]:
        place = self.place + ahead
        return self.tokens[place] if place < len(self.tokens) else ("", "")

    def read(self) -> dict[str, Any]:
        found: dict[str, Any] = {}
        while self.peek()[0]:
            kind, text = self.peek()
            self.place += 1
            if kind == "name" and self.peek()[1] == "=" and self.peek(1)[1] != "=":
                self.place += 1
                found[text] = self.value(0)
        return found

    def value(self, depth: int) -> Any:
        if depth > 50:
            raise ProjectError("the rockspec is nested too deeply")
        kind, text = self.peek()
        self.place += 1
        result: Any = None
        if kind == "short":
            result = re.sub(r"\\(.)", r"\1", text[1:-1])
        elif kind == "long":
            result = re.sub(r"^\[=*\[\n?|\]=*\]$", "", text)
        elif text == "{":
            result = self.table(depth)
        if self.peek()[1] == ".." or kind in ("name", "sign") and text != "{":
            self.skip()
            return None
        return result

    def skip(self) -> None:
        """Go to the end of an expression that is not understood."""
        depth = 0
        while self.peek()[0]:
            text = self.peek()[1]
            if depth == 0 and (
                text in (",", ";", "}")
                or (self.peek()[0] == "name" and self.peek(1)[1] == "=" and self.peek(2)[1] != "=")
            ):
                return
            depth += (text in "({[") - (text in ")}]") if len(text) == 1 else 0
            self.place += 1

    def table(self, depth: int) -> dict[Any, Any]:
        found: dict[Any, Any] = {}
        count = 0
        while self.peek()[0] and self.peek()[1] != "}":
            kind, text = self.peek()
            if kind == "name" and self.peek(1)[1] == "=":
                self.place += 2
                found[text] = self.value(depth + 1)
            elif text == "[" and self.peek(2)[1] == "]":
                key = self.peek(1)[1]
                self.place += 4
                found[key.strip("\"'")] = self.value(depth + 1)
            elif text in (",", ";"):
                self.place += 1
            else:
                count += 1
                found[count] = self.value(depth + 1)
        self.place += 1
        return found


def read_rockspec(text: str) -> dict[str, Any]:
    return _Reader(text).read()


def _strings(value: Any) -> list[str]:
    return [v for v in value.values() if isinstance(v, str)] if isinstance(value, dict) else []


def _needs(spec: dict[str, Any]) -> list[tuple[str, str]]:
    found = []
    for text in _strings(spec.get("dependencies")):
        match = re.fullmatch(r"\s*([\w./-]+)\s*(.*?)\s*", text, re.DOTALL)
        if match and match[1].lower() != "lua":
            found.append((match[1].rpartition("/")[2].lower(), match[2]))
    return found


def requirement(text: str) -> Requirement:
    """In LuaRocks, ``~> 1.2`` allows 1.2.5, but not 1.3."""
    parts = []
    for part in re.sub(r"@[\w-]+", "", text).split(","):
        match = re.fullmatch(r"\s*(~>|~=|[<>=]=?)?\s*v?([\w.]+)(?:-\d+)?\s*", part)
        if not match:
            if part.strip():
                raise ValueError(f"invalid requirement {text!r}")
            continue
        operator = {"==": "=", "~=": "!="}.get(match[1] or "=", match[1] or "=")
        if operator == "~>":
            numbers = [int(n) for n in match[2].split(".") if n.isdigit()]
            if len(numbers) != match[2].count(".") + 1:
                raise ValueError(f"invalid requirement {text!r}")
            after = ".".join(map(str, [*numbers[:-1], numbers[-1] + 1]))
            parts += [f">= {match[2]}", f"< {after}"]
        else:
            parts.append(f"{operator} {match[2]}")
    parsed = Requirement.parse(parts)
    return Requirement(text.strip() or "any version", parsed.conditions)


# -- projects --------------------------------------------------------------


def find_rockspec(root: Path) -> str | None:
    """Projects often keep those of old releases, so prefer the one for development."""
    names = sorted(p.name for p in root.glob("*.rockspec"))
    if not names:
        return None
    for start in ("scm", "dev", "master", "main", "git"):
        for name in names:
            if re.search(rf"-{start}\b", name):
                return name

    def order(name: str) -> tuple[int, ...]:
        return tuple(map(int, re.findall(r"\d+", name.rpartition("-")[0].rpartition("-")[2])))

    return max(names, key=order)


def load_project(root: Path) -> TextProject:
    config = engine.read_config(root)
    name = find_rockspec(root)
    if name is None:
        raise ProjectError("no .rockspec file found")
    spec = read_rockspec(engine.read_manifest(root, name))
    dependencies, skipped = [], []
    for package, declared in _needs(spec):
        try:
            wanted = requirement(declared)
            exact = wanted.exact
            constraint: engine.Constraint = engine.Exactly(exact) if exact else wanted
            dependencies.append(Dependency(package, constraint))
        except ValueError:
            skipped.append((package, "is declared with something that is not a range of versions"))
    sources, links = engine.find_sources(root, config, ["src", "lua", "lib"], (".lua",))
    if not config.source:
        listed = _module_files(spec)
        inside = [root / p for p in listed.values() if (root / p).is_file()]
        sources = sorted({*sources, *(p for p in inside if p.suffix == ".lua")})
        sources, more = without_links(root, sources)
        links += more
        tests = re.compile(r"(?:^|/)(?:spec|specs|test|tests|t|examples?|docs?)/|_spec\.lua$")
        sources = [s for s in sources if not tests.search(s.relative_to(root).as_posix())]
    return TextProject(root, dependencies, sources, config.ignore, skipped + links)


OUTSIDE = re.compile(r"\.\.|^[/\\]|[:\\\0]")


def _module_files(spec: dict[str, Any]) -> dict[str, str]:
    """Where the code of each module is, or nothing if that is not in the project."""
    build = spec.get("build")
    if not isinstance(build, dict):
        return {}
    systems = build.get("platforms")
    parts = [build, *(systems.values() if isinstance(systems, dict) else ())]
    found: dict[str, str] = {}
    for part in parts:
        install = part.get("install") if isinstance(part, dict) else None
        for modules in (
            part.get("modules") if isinstance(part, dict) else None,
            install.get("lua") if isinstance(install, dict) else None,
        ):
            for name, place in modules.items() if isinstance(modules, dict) else ():
                if isinstance(name, str):
                    is_inside = isinstance(place, str) and not OUTSIDE.search(place)
                    found[name] = place if is_inside else ""
    return found


# -- releases --------------------------------------------------------------


@dataclass(frozen=True)
class Release:
    text: str  # with its revision
    has_source: bool


class RocksRegistry:
    def __init__(self, url: str = DEFAULT_REGISTRY, cache: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = cache or cache_dir()
        self._all: dict[str, Any] | None = None

    def _listed(self) -> dict[str, Any]:
        if self._all is None:
            try:
                content = json.loads(get(f"{self.url}manifest.json", MAX_INDEX)[0])
                self._all = {k.lower(): v for k, v in content["repository"].items()}
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
                raise PackageIndexError(f"{self.url} sent an invalid manifest") from exc
        return self._all

    def releases(self, name: str) -> dict[GemVersion, Release]:
        versions = self._listed().get(name)
        if not NAME.fullmatch(name) or not isinstance(versions, dict):
            raise ValueError("not on LuaRocks")
        found: dict[GemVersion, tuple[int, Release]] = {}
        for text, files in versions.items():
            match = re.fullmatch(r"v?(\d[\w.]*)-(\d{1,9})", text)
            if not match or not isinstance(files, list):
                continue  # Such as scm-1, which is whatever is newest.
            kinds = {f.get("arch") for f in files if isinstance(f, dict)}
            try:
                version = GemVersion.parse(match[1])
            except ValueError:
                continue
            if version not in found or found[version][0] < int(match[2]):
                found[version] = int(match[2]), Release(text, "src" in kinds)
        return {v: found[v][1] for v in sorted(found)}

    def package(self, name: str, version: Any, release: Release) -> LuaPackage:
        if not release.has_source:
            raise TooLargeError(f"{version} has no source archive")
        data = engine.fetch(f"{self.url}{name}-{release.text}.src.rock", self.cache)
        return LuaPackage(read_rock(data))


def read_rock(data: bytes) -> engine.Files:
    """A rock is an archive with a rockspec, and the source or an archive of it."""
    found = unpack(data, SOURCES, is_zip=True)
    try:
        with open_zip(data) as archive:
            for info in archive.infolist():
                is_zip = info.filename.endswith(".zip")
                if "/" in info.filename or not (
                    is_zip or info.filename.endswith((".tar.gz", ".tgz"))
                ):
                    if info.filename.endswith((".tar.bz2", ".tar.xz", ".tar")):
                        found.is_complete = False
                    continue
                if info.file_size > MAX_ARCHIVE:
                    raise TooLargeError("archive is too large")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ArchiveError(f"unreadable archive: {info.filename}")
                with archive.open(info) as handle:
                    content = handle.read(info.file_size)
                inner = unpack(content, SOURCES, is_zip)
                complete = found.is_complete and inner.is_complete
                found.update({p: t for p, t in inner.items() if p not in found})
                found.is_complete = complete
    except (zipfile.BadZipFile, zlib.error, OSError, RuntimeError, EOFError, ValueError) as exc:
        raise ArchiveError(f"unreadable archive: {io.StringIO(str(exc)).read(200)}") from exc
    return found


class LuaPackage:
    def __init__(self, files: engine.Files) -> None:
        self.size = files.size
        specs = [t for p, t in files.items() if p.endswith(".rockspec") and "/" not in p]
        try:
            spec = read_rockspec(specs[0]) if specs else {}
        except ProjectError as exc:
            raise ArchiveError(f"unreadable rockspec: {exc}") from exc
        self._needs = bool(_needs(spec)) or not specs
        code = {p: hide(COMMENT, t) for p, t in files.items() if not p.endswith(".rockspec")}
        self._code = {p: t for p, t in code.items() if not re.match(r"(?:spec|tests?)/", p)}
        self.is_clear = files.is_complete and bool(self._code)
        self._words: set[str] = set()
        for text in self._code.values():
            self._words |= set(re.findall(r"[^\W\d]\w*", text))
        listed = _module_files(spec)
        build = spec.get("build")
        self._listed = {name.replace("/", "."): self._find(place) for name, place in listed.items()}
        self._is_listed = bool(listed) and not (
            isinstance(build, dict) and (build.get("install") or build.get("platforms"))
        )
        kind = build.get("type") if isinstance(build, dict) else None
        self._is_simple = kind in (None, "builtin", "module", "none")

    def _find(self, place: str) -> str | None:
        place = place.removeprefix("./")
        if place in self._code:
            return place
        same = [p for p in self._code if p.endswith("/" + place)] if place else []
        return same[0] if len(same) == 1 else None

    def file_of(self, module: str) -> tuple[State, str | None]:
        """Whether there is such a module, and where its code is."""
        module = module.replace("/", ".")
        if module in self._listed:
            return State.EXISTS, self._listed[module]
        path = module.replace(".", "/")
        ends = (f"/{path}.lua", f"/{path}/init.lua")
        found = [p for p in self._code if ("/" + p).endswith(ends)]
        if found and not self._is_listed:
            return State.EXISTS, found[0] if len(found) == 1 else None
        if found or self._needs or not self.is_clear:
            return State.UNKNOWN, None
        last, opener = module.rpartition(".")[2], "luaopen_" + module.replace(".", "_")
        is_said = {last, opener} & self._words or not self._is_simple
        return (State.UNKNOWN if is_said else State.MISSING), None

    def state(self, symbol: Item) -> State:
        if not symbol.parts:
            return State.EXISTS
        known, path = self.file_of(symbol.parts[0])
        if known is not State.EXISTS or len(symbol.parts) == 1:
            return known
        name = symbol.parts[1]
        if name in self._words:
            files = [self._code[path]] if path else self._code.values()
            return State.EXISTS if any(_defines(t, name) for t in files) else State.UNKNOWN
        if not self.is_clear or path is None or _takes_others(self._code[path]):
            return State.UNKNOWN
        return State.MISSING


def _defines(code: str, name: str) -> bool:
    word = re.escape(name)
    return bool(
        re.search(
            rf"[.:]{word}\s*=(?!=)|\bfunction\s+[\w.:]*(?<=[.:]){word}\b"
            rf"|(?:^|[{{,;])\s*{word}\s*=(?!=)|\[[\"']{word}[\"']\]\s*=|\{{\s*\"{word}\"\s*,",
            code,
            re.MULTILINE,
        )
    )


def _takes_others(code: str) -> bool:
    """Whether the table can get names that its own code does not say.

    Only a table that is made here cannot, and only if nothing else is done with it.
    """
    code = code.rstrip().removesuffix(";").rstrip()
    unsafe = r"(?<![\w.:])(?:module|dofile|load(?:string|file)?|setfenv)\s*\("
    start = code.rfind("return")
    if start < 0 or re.search(unsafe, code):
        return True
    table = re.match(r"return\s*\{", code[start:])
    if table:
        return closing(code, start + table.end() - 1) != len(code) - 1
    given = re.fullmatch(r"return\s+([A-Za-z_]\w*)", code[start:])
    if not given:
        return True
    name, code = given[1], code[:start]
    return not re.search(rf"\blocal\s+{name}\s*=\s*\{{", code) or bool(
        re.search(
            rf"(?<![\w.:]){name}\s*\[(?!\s*[\"'])|[(,={{]\s*{name}\b(?!\s*[.:=\[])"
            rf"|\breturn\s+{name}\b(?!\s*[.:\[])|(?<![\w.:]){name}\s*=(?!\s*\{{)",
            code,
        )
    )


# -- usages ----------------------------------------------------------------


@dataclass
class Use:
    module: str
    name: str
    text: engine.Text
    position: int
    guarded: bool


def _given(plain: str) -> Counter[str]:
    """How often each name is given to something."""
    found = Counter(re.findall(r"(?<![\w.:])([A-Za-z_]\w*+)\s*+(?:<\w+>\s*+)?=(?!=)", plain))
    found.update(re.findall(r"\blocal\s+([A-Za-z_]\w*+)(?!\s*+[=<])", plain))
    for pattern in (
        r"^[ \t]*(?:local\s+)?([\w.\[\]]+[ \t]*+(?:,[ \t]*+[\w.\[\]]+[ \t]*+)+)=(?!=)",
        r"\bfunction\b[^()\n]{0,200}\(([^()\n]{0,1000})\)",
        r"\bfor\s+([\w\s,]{0,200}?)\bin\b",
        r"\blocal\s+function\s+(\w+)",
    ):
        for inner in re.findall(pattern, plain, re.MULTILINE):
            found.update(re.findall(r"(?<![\w.])[A-Za-z_]\w*", inner))
    return found


def find_uses(text: engine.Text) -> Iterator[Use]:
    code, plain = hide(COMMENT, text.raw), hide(HIDDEN, text.raw)
    asked = set(re.findall(r"\bpcall\s*\(\s*require\s*,\s*[\"']([\w.\-/]+)[\"']", code))
    variables: dict[str, str] = {}
    given = _given(plain)
    after = re.compile(r"\s*\.\s*([A-Za-z_]\w*)")
    before = re.compile(r"\blocal\s+([A-Za-z_]\w*)\s*(?:<const>\s*)?=\s*$")
    for match in REQUIRE.finditer(code):
        module = match[2]
        yield Use(module, "", text, match.start(), module in asked)
        if member := after.match(code, match.end()):
            yield Use(module, member[1], text, member.start(1), module in asked)
            continue
        variable = before.search(code[max(0, match.start() - 200) : match.start()])
        if variable and given[variable[1]] == 1:  # Or else it may stand for something else.
            variables[variable[1]] = module
    for match in re.finditer(r"(?<![\w.:])([A-Za-z_]\w*+)\s*+[.:]\s*+([A-Za-z_]\w*)", plain):
        used = variables.get(match[1])
        if used is None:
            continue
        rest = plain[match.end() : match.end() + 40]
        start = plain[max(0, match.start() - 20) : match.start()]
        is_asked = bool(
            re.match(r"\s*(?:and|or|then)\b|\s*(?:==|~=|=(?!=))", rest)
            or re.search(r"\bnot\s*$|\btype\s*\(\s*$", start)
        )
        yield Use(used, match[2], text, match.start(), used in asked or is_asked)


def check(
    project: TextProject,
    registry: RocksRegistry,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    def read(ready: list[TextReleases], result: Result) -> Iterable[Usage]:
        owners: dict[str, list[str]] = {}

        def owner(module: str) -> list[str]:
            if module not in owners:
                owners[module] = [
                    r.name
                    for r in ready
                    if any(
                        isinstance(p, LuaPackage) and p.file_of(module)[0] is State.EXISTS
                        for p in r.ends_of()
                    )
                ]
            return owners[module]

        # What is asked for once in a file is optional in all of it.
        found = [use for text in engine.read_all(project, result) for use in find_uses(text)]
        asked: dict[tuple[Path, str], set[str]] = defaultdict(set)
        for use in found:
            if use.guarded:
                asked[use.text.path, use.module].add(use.name)
        for use in found:
            packages = owner(use.module)
            if len(packages) != 1:
                continue
            parts = (use.module, use.name) if use.name else (use.module,)
            guarded = use.guarded or use.name in asked[use.text.path, use.module]
            yield use.text.usage(Item(packages[0], parts), use.position, guarded)

    return engine.check(project, registry, read, locate=locate, between=between, upgrade=upgrade)
