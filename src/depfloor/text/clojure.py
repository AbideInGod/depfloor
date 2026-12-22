"""Clojure: packages on Clojars and Maven Central, which have their source in them.

Projects name one version of each, so this is about upgrades.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from ..api import State, read_zip
from ..check import Result
from ..index import MAX_ARCHIVE, TooLargeError
from ..java.pom import Coordinates
from ..java.registry import DEFAULT_REGISTRY as CENTRAL
from ..java.registry import MavenRegistry
from ..java.version import MavenVersion
from ..metadata import ProjectError
from ..pinned import Name, PinnedDependency, PinnedProject, PinnedReleases
from ..pinned import check as check_pinned
from ..upgrade import Upgrade
from ..usage import Usage
from . import engine
from .engine import closing, hide

CLOJARS = "https://repo.clojars.org/"
MANIFESTS = ("deps.edn", "project.clj")
# A character such as \" is not the beginning of a text.
HIDDEN = re.compile(r'(?P<keep>\\(?:[a-z]+|.))|"(?:[^"\\]|\\.)*+"?|;[^\n]*', re.DOTALL)
COMMENT = re.compile(r'(?P<keep>\\(?:[a-z]+|.)|"(?:[^"\\]|\\.)*+"?)|;[^\n]*', re.DOTALL)
CHARS = r"\w*+!?<>=.$%&|'-"
SYMBOL = rf"[A-Za-z_*+!?<>=$%&|-][{CHARS}]*"
WORD = re.compile(rf"[{CHARS}]+")
META = r"(?:\^(?:\{[^{}]*\}|:?[\w.\-/\"]+)\s*)*"
DEFINED = re.compile(rf"\((?:[\w.-]+/)?def[\w*!?-]*\s+{META}({SYMBOL})(?=[\s()\[\]{{}}\"]|$)")
METHOD = re.compile(rf"\(\s*{META}({SYMBOL})\s+(?:\"[^\"]*\"\s*)?\[")
NAMESPACE = re.compile(r"\(\s*(?:ns|in-ns)\s+'?(?:\^(?:\{[^{}]*\}|:?[\w-]+)\s*)*([\w.*+!?<>=-]+)")


def load_project(root: Path) -> PinnedProject:
    config = engine.read_config(root)
    found: dict[str, str] = {}
    skipped: list[tuple[str, str]] = []
    for name in MANIFESTS:
        if (root / name).is_file():
            text = hide(COMMENT, engine.read_manifest(root, name))
            (_deps if name == "deps.edn" else _lein)(text, found, skipped)
            break
    else:
        raise ProjectError("no deps.edn or project.clj found")
    sources, links = engine.find_sources(root, config, ["src"], (".clj", ".cljc"))
    dependencies = [PinnedDependency(name, version) for name, version in found.items()]
    return PinnedProject(root, dependencies, sources, config.ignore, skipped + links)


def _full(name: str) -> str:
    group, slash, artifact = name.partition("/")
    return f"{group}:{artifact.partition('$')[0]}" if slash else f"{name}:{name}"


def _deps(text: str, found: dict[str, str], skipped: list[tuple[str, str]]) -> None:
    shape = hide(HIDDEN, text)
    match = re.search(r"\A[\s,]*\{", shape)
    if not match:
        raise ProjectError("deps.edn is not a map")
    # Only those of the project, not of its aliases.
    depth, place = 0, None
    for token in re.finditer(r"[{\[(]|[}\])]|(?<![\w/:]):deps(?![\w/-])", shape):
        if token[0] == ":deps":
            if depth == 1:
                place = shape.find("{", token.end())
                break
        else:
            depth += 1 if token[0] in "{[(" else -1
    if place is None or place < 0:
        return
    end = closing(shape, place)
    at = place + 1
    entry = re.compile(r"([\w.\-/$]+)[\s,]*(?=\{)")
    while match := entry.search(shape, at, end):
        stop = closing(shape, match.end())
        inner = text[match.end() : stop]
        version = re.search(r':mvn/version\s+"([^"]*)"', inner)
        if version:
            found[_full(match[1])] = version[1]
        else:
            skipped.append((match[1], "is not from Maven Central or Clojars"))
        at = stop


def _lein(text: str, found: dict[str, str], skipped: list[tuple[str, str]]) -> None:
    shape = hide(HIDDEN, text)
    match = re.search(r"\(\s*defproject\b", shape)
    if not match:
        raise ProjectError("project.clj has no defproject")
    depth = 0
    for token in re.finditer(r"[{\[(]|[}\])]|(?<![\w/:]):dependencies\s*(?=\[)", shape):
        if token[0][0] != ":":
            depth += 1 if token[0] in "{[(" else -1
        elif depth == 1:  # Not those of a profile.
            end = closing(shape, token.end())
            for item in re.finditer(
                r'\[\s*([\w.\-/]+)\s+(?:"([^"]*)")?([^\[\]]*)', text[token.end() + 1 : end]
            ):
                if item[2]:
                    found[_full(item[1])] = item[2]
                else:
                    skipped.append((item[1], "has a version that is not written there"))
            return


def _without_ignored(code: str) -> str:
    """Without the forms after ``#_``, which are not read."""
    parts, place = [], 0
    for match in re.finditer(r"#_[\s,]*+", code):
        if match.start() < place:
            continue
        end = match.end()
        if code[end : end + 1] in ("(", "[", "{"):
            end = closing(code, end) + 1
        elif word := re.compile(r"[^\s()\[\]{}]+").match(code, end):
            end = word.end()
        parts += [code[place : match.start()], re.sub(r"[^\n]", " ", code[match.start() : end])]
        place = end
    return "".join([*parts, code[place:]])


class ClojureRegistry:
    def __init__(self, url: str | None = None, cache: Path | None = None) -> None:
        self.places = [MavenRegistry(u, cache) for u in ([url] if url else [CENTRAL, CLOJARS])]
        self._found: dict[str, MavenRegistry] = {}

    @property
    def any_major(self) -> bool:
        return self.places[0].any_major

    @any_major.setter
    def any_major(self, value: bool) -> None:
        for place in self.places:
            place.any_major = value

    def upgrades(self, dependency: PinnedDependency) -> list[MavenVersion]:
        for place in self.places:
            try:
                found = place.upgrades(dependency)
            except ValueError as exc:
                if place is self.places[-1] or str(exc) != "not in the registry":
                    raise
                continue
            self._found[dependency.name] = place
            return found
        raise ValueError("not in the registry")

    def package(self, name: str, version: MavenVersion) -> ClojurePackage:
        group, _, artifact = name.partition(":")
        place = self._found.get(name, self.places[0])
        jar = place._fetch(Coordinates(group, artifact, version.text), "jar", MAX_ARCHIVE)
        raw = read_zip(jar, (".clj", ".cljc", ".cljs"), engine.MAX_SOURCES)
        if all(path.endswith(".cljs") for path in raw):
            raise TooLargeError("has no source code of Clojure")
        files = {p: (d or b"").decode("utf-8", "replace") for p, d in raw.items()}
        return ClojurePackage(files, None not in raw.values())


class ClojurePackage:
    def __init__(self, files: dict[str, str], is_complete: bool = True) -> None:
        self.size = sum(map(len, files.values()))
        self.is_complete = is_complete
        self._code: dict[str, list[str]] = {}
        self._words: set[str] = set()
        self._makes_names = False
        for path, text in files.items():
            code = hide(COMMENT, text)
            self._words |= {w for t in WORD.findall(code) for w in (t, t.strip("'"))}
            # A macro can put names together.
            self._makes_names |= bool(
                re.search(r"\(def[\w*!?-]*\s+(?:\^\S+\s+)?~+@?\(|~\(symbol\b", code)
            )
            match = NAMESPACE.search(code)
            if match and not path.endswith(".cljs"):
                self._code.setdefault(match[1], []).append(code)
        self._defined: dict[str, set[str]] = {}

    def names(self, namespace: str) -> set[str]:
        if namespace not in self._defined:
            found = set()
            for code in self._code.get(namespace, []):
                shape = hide(HIDDEN, code)
                end = 0
                for match in DEFINED.finditer(shape):
                    found.add(match[1])
                    kind = match[0][1:].split()[0].rpartition("/")[2]
                    if kind in ("defrecord", "deftype"):
                        found |= {f"->{match[1]}", f"map->{match[1]}"}
                    elif kind.startswith(("defprotocol", "definterface")) and match.start() >= end:
                        end = closing(shape, match.start())
                        body = shape[match.end() : end]
                        found |= set(METHOD.findall(body))
            self._defined[namespace] = found
        return self._defined[namespace]

    def state(self, symbol: Name) -> State:
        if symbol.owner not in self._code:
            return State.UNKNOWN  # Another package may have it.
        if not symbol.member:
            return State.EXISTS
        if symbol.member in self.names(symbol.owner):
            return State.EXISTS
        code = self._code[symbol.owner]
        is_open = self._makes_names or any(
            re.search(r"\((?:[\w.]+/)?(?:intern|eval|load-string)\b", c) for c in code
        )
        plain = symbol.member.removeprefix("map->").removeprefix("->")
        if not self.is_complete or is_open or {symbol.member, plain} & self._words:
            return State.UNKNOWN
        return State.MISSING


# -- usages ----------------------------------------------------------------


def find_usages(text: engine.Text) -> Iterator[Usage]:
    code = _without_ignored(hide(HIDDEN, text.raw))
    match = NAMESPACE.search(code)
    if not match:
        return
    head = closing(code, match.start())
    names: dict[str, str | None] = {}
    # [ring.util.response :as response :refer [redirect]]
    for item in re.finditer(rf"\[\s*([A-Za-z][{CHARS}]*)(?=[\s\]])", code[: head + 1]):
        namespace = item[1]
        stop = closing(code, item.start())
        inner = code[item.end() : min(stop, item.end() + 5000)]
        names.setdefault(namespace, namespace)
        for alias in re.findall(rf":as(?:-alias)?\s+({SYMBOL})", inner):
            names[alias] = namespace if names.get(alias, namespace) == namespace else None
        if refer := re.search(r":(?:refer|only)\s*(?=[\[(])", inner):
            start = item.end() + refer.end()
            for name in re.finditer(SYMBOL, code[start + 1 : closing(code, start)]):
                symbol = Name(namespace, name[0])
                yield _usage(text, symbol, start + 1 + name.start(), False)
    for used in re.finditer(rf"(?<![/:#@{CHARS}])(@|#?')?({SYMBOL})/({SYMBOL})", code):
        namespace_ = names.get(used[2])
        if namespace_:
            before = code[max(0, used.start() - 30) : used.start()]
            is_asked = used[1] == "'" and bool(re.search(r"resolve\s*$", before))
            yield _usage(text, Name(namespace_, used[3]), used.start(2), is_asked)


class _Var(Name):
    def __str__(self) -> str:
        return f"{self.owner}/{self.member}" if self.member else self.owner


def _usage(text: engine.Text, symbol: Name, position: int, guarded: bool) -> Usage:
    return text.usage(_Var(symbol.owner, symbol.member), position, guarded)  # type: ignore[arg-type]


def check(
    project: PinnedProject,
    registry: ClojureRegistry,
    locate: bool = True,
    upgrade: Upgrade | None = None,
) -> Result:
    def read(newer: list[PinnedReleases[Any, Any]], result: Result) -> Iterable[Usage]:
        for path in project.sources if newer else []:
            try:
                yield from find_usages(engine.Text(path))
            except OSError as exc:
                result.unparsed.append((path, str(exc)))

    return check_pinned(project, registry, read, locate, upgrade=upgrade)
