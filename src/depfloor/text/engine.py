"""What the languages in this package share.

They all work alike: a name exists in a release if its source defines it, and is missing only
if nothing in the source could be it. Everything else is unknown.
"""

from __future__ import annotations

import hashlib
import os
import re
import tomllib
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from ..api import ArchiveError, State, read_tar, read_zip
from ..check import Loaded, Releases, Result, compare
from ..files import line_and_column, line_starts, read_inside, read_source
from ..index import MAX_ARCHIVE, PackageIndexError, TooLargeError, get, store
from ..javascript.project import is_inside, without_links
from ..metadata import ProjectError, local
from ..project import excluded
from ..ruby.version import GemVersion, Requirement
from ..upgrade import Upgrade
from ..usage import Usage

CONFIG = "depfloor.toml"
MAX_FILE = 4 * 1024 * 1024
MAX_SOURCES = 200 * 1024 * 1024
NOT_SOURCE = {
    "node_modules", "vendor", "deps", "_build", "build", "target", "dist", "out", "third_party",
    "third-party", "thirdparty", "3rdparty", "external", "externals", "extern", "renv", "packrat",
    "lua_modules", "Pods", "Carthage", "DerivedData", "bazel-out",
}  # fmt: skip
IGNORE = re.compile(r"\bdepfloor:[ \t]*ignore\b")


@dataclass(frozen=True)
class Item:
    """A public name of a package, such as a module, or a function in one."""

    package: str
    parts: tuple[str, ...]
    shown: str = field(default="", compare=False)  # as the language writes it
    keyword: str | None = None  # not used, but other languages have it

    @property
    def path(self) -> tuple[str, ...]:
        return (self.package, *self.parts)

    def __str__(self) -> str:
        return self.shown or ".".join(self.parts)


class Constraint(Protocol):
    @property
    def text(self) -> str: ...

    @property
    def has_floor(self) -> bool: ...

    def filter(self, versions: Iterable[Any], /) -> list[Any]: ...


@dataclass(frozen=True)
class Exactly:
    """A project that names one version, so that only upgrades can break it."""

    version: Any
    has_floor = True

    @property
    def text(self) -> str:
        return str(self.version)

    def filter(self, versions: Iterable[Any]) -> list[Any]:
        """The version, and the newer stable ones of the same major version."""
        every = sorted(versions)
        if self.version not in every:
            raise ValueError(f"version {self.version} is not in the registry")
        major = _major(self.version)
        return [
            v
            for v in every
            if v == self.version or (v > self.version and _major(v) == major and is_stable(v))
        ]


def _major(version: Any) -> tuple[int, ...]:
    """Before 1.0, each minor version may change everything."""
    release = version.release
    return tuple(release[:1] if release[0] else release[:2])


def is_stable(version: Any) -> bool:
    return bool(getattr(version, "is_stable", not getattr(version, "prerelease", None)))


@dataclass(frozen=True)
class AnyOf:
    """Requirements of which one must hold."""

    text: str
    parts: tuple[Requirement, ...] = field(hash=False)

    @property
    def has_floor(self) -> bool:
        return bool(self.parts) and all(p.has_floor for p in self.parts)

    def filter(self, versions: Iterable[GemVersion]) -> list[GemVersion]:
        return sorted({v for p in self.parts for v in p.filter(list(versions))})


def dotted(text: str) -> GemVersion:
    """A version in which a dash is only another dot: ``1.0-2`` comes after ``1.0``."""
    found = GemVersion.parse(text.strip().replace("-", ".").replace("_", "."))
    return GemVersion(found.segments, text.strip())


@dataclass
class Dependency:
    name: str  # as the registry calls it
    constraint: Constraint
    alias: str = ""  # as the sources call it, if that is something else


@dataclass
class TextProject:
    root: Path
    dependencies: list[Dependency]
    sources: list[Path]
    ignore: set[str] = field(default_factory=set)
    skipped: list[tuple[str, str]] = field(default_factory=list)


class TextPackage(Protocol):
    def state(self, symbol: Item, /) -> State: ...


class TextRegistry(Protocol):
    def releases(self, name: str, /) -> dict[Any, Any]:
        """All releases that can be installed, by version."""
        ...

    def package(self, name: str, version: Any, release: Any, /) -> TextPackage: ...


class TextReleases(Loaded[Any, TextPackage]):
    """The versions of one dependency that its declared range allows."""

    def __init__(
        self, dependency: Dependency, registry: TextRegistry, upgrade: Upgrade | None = None
    ) -> None:
        super().__init__()
        self.name = dependency.name
        self.alias = dependency.alias or dependency.name
        self.declared = dependency.constraint.text
        self.pinned = upgrade is not None or isinstance(dependency.constraint, Exactly)
        self.registry = registry
        self.archives = registry.releases(dependency.name)
        self.versions = dependency.constraint.filter(self.archives)
        if upgrade and self.versions:
            if isinstance(dependency.constraint, Exactly):
                self.versions = self.versions[:1]
            self.versions = upgrade.choose(self.name, self.versions, self.archives)

    def load(self, version: Any) -> TextPackage:
        return self.registry.package(self.name, version, self.archives[version])

    def may_have(self, symbol: Item) -> bool:
        return symbol.package == self.name

    def ends_of(self) -> tuple[Any, Any]:
        """The packages at both ends."""
        return self.package(self.versions[0]), self.package(self.versions[-1])

    def exists(self, symbol: Item) -> bool:
        return any(p.state(symbol) is State.EXISTS for p in self.ends_of())


# Lists what the sources use of the dependencies that could be read.
Reader = Callable[[list[TextReleases], Result], Iterable[Usage]]


def check(
    project: TextProject,
    registry: TextRegistry,
    read: Reader,
    is_used: Callable[[Dependency], bool] = lambda dependency: True,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    """``is_used`` may tell that a dependency need not be downloaded."""
    result = Result(skipped=list(project.skipped))
    dependencies = [d for d in project.dependencies if d.name not in project.ignore]

    def load(dependency: Dependency) -> TextReleases | Exception | str | None:
        if not is_used(dependency) or (upgrade and not upgrade.wants(dependency.name)):
            return None
        if not dependency.constraint.has_floor and not upgrade:
            return "no lower bound declared"
        try:
            releases = TextReleases(dependency, registry, upgrade)
            if not releases.versions:
                return "no matching release in the registry"
            releases.ends_of()
            return releases
        except (TooLargeError, ValueError) as exc:
            return str(exc)
        except (PackageIndexError, ArchiveError) as exc:
            return exc

    if upgrade:
        upgrade.require(d.name for d in dependencies)
    with ThreadPoolExecutor(max_workers=8) as pool:
        loaded = list(pool.map(load, dependencies))
    names = [d.name for d in dependencies]
    ready: list[Releases] = result.sort(zip(names, loaded, strict=True))
    by_symbol: dict[Item, list[Usage]] = defaultdict(list)
    for usage in read([r for r in ready if isinstance(r, TextReleases)], result):
        by_symbol[usage.symbol].append(usage)
    compare(by_symbol, ready, result, project.ignore, locate, between)
    result.only(upgrade)
    return result


# -- projects --------------------------------------------------------------


@dataclass
class Config:
    ignore: set[str]
    source: list[str]
    exclude: list[str]


def read_config(root: Path) -> Config:
    """The settings in ``depfloor.toml``, as these languages have no place for them."""
    found: dict[str, list[str]] = {"ignore": [], "source": [], "exclude": []}
    if (root / CONFIG).is_file():
        try:
            content = tomllib.loads(read_inside(root, CONFIG).decode("utf-8"))
        except (OSError, ValueError, RecursionError) as exc:
            raise ProjectError(f"cannot read {CONFIG}: {exc}") from exc
        for key, value in content.items():
            is_list = isinstance(value, list) and all(isinstance(v, str) for v in value)
            if key not in found or not is_list:
                raise ProjectError(f'{CONFIG} may have the lists "ignore", "source" and "exclude"')
            found[key] = value
    return Config(set(found["ignore"]), found["source"], found["exclude"])


def read_manifest(root: Path, name: str) -> str:
    try:
        return read_inside(root, name).decode("utf-8-sig", "replace")
    except OSError as exc:
        raise ProjectError(f"cannot read {name}: {exc.strerror or exc}") from exc


def find_sources(
    root: Path, config: Config, folders: Iterable[str], endings: tuple[str, ...]
) -> tuple[list[Path], list[tuple[str, str]]]:
    """The source files in the first of the folders, or where the settings say they are."""
    bases = [root / local(c) for c in config.source]
    for base in bases:
        if not base.exists():
            raise ProjectError(f"source path does not exist: {base}")
    bases = bases or [root / f for f in folders if (root / f).is_dir()] or [root]
    found = set()
    for base in bases:
        if not is_inside(base, root):
            raise ProjectError(f"the path of the source code is outside of the project: {base}")
        if base.is_file():
            found.add(base)
        for folder, inner, names in os.walk(base):
            inner[:] = [
                f for f in inner if not f.startswith(".") and (f not in NOT_SOURCE or config.source)
            ]
            found.update(Path(folder) / n for n in names if n.endswith(endings))
    kept = [
        f for f in sorted(found) if not excluded(f.relative_to(root).as_posix(), config.exclude)
    ]
    return without_links(root, kept)


# -- sources ---------------------------------------------------------------


class Text:
    """A source file of the project, in which comments and strings can be hidden."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.raw = read_source(path, MAX_FILE).decode("utf-8-sig", "replace")
        self.starts = line_starts(self.raw)
        self._ignored = {
            line_and_column(self.starts, m.start())[0] for m in IGNORE.finditer(self.raw)
        }

    def usage(self, symbol: Item, position: int, guarded: bool = False) -> Usage:
        line, column = line_and_column(self.starts, position)
        return Usage(symbol, self.path, line, column, guarded or line in self._ignored)


def read_all(project: TextProject, result: Result | None = None) -> list[Text]:
    found = []
    for path in project.sources:
        try:
            found.append(Text(path))
        except OSError as exc:
            if result is not None:
                result.unparsed.append((path, str(exc)))
    return found


def hide(pattern: re.Pattern[str], text: str, keep: str = "keep") -> str:
    """Put spaces in the place of what matches, unless it is in the group ``keep``.

    All positions stay the same.
    """

    def blank(match: re.Match[str]) -> str:
        if keep in pattern.groupindex and match[keep] is not None:
            return match[0]
        return re.sub(r"[^\n]", " ", match[0])

    return pattern.sub(blank, text)


@lru_cache(maxsize=6)
def _pairs(text: str) -> dict[int, int]:
    """Where each opening bracket is closed. Which kind it is does not matter."""
    found: dict[int, int] = {}
    waiting: list[int] = []
    for match in re.finditer(r"[()\[\]{}]", text):
        if match[0] in "([{":
            waiting.append(match.start())
        elif waiting:
            found[waiting.pop()] = match.start()
    return found


def closing(text: str, start: int) -> int:
    """The position of the bracket that closes the next one, or the end."""
    match = re.compile(r"[()\[\]{}]").search(text, max(start, 0))
    if not match:
        return len(text)
    return match.start() if match[0] in ")]}" else _pairs(text).get(match.start(), len(text))


def split_top(text: str, separator: str = ",", pairs: str = "()[]{}") -> Iterator[tuple[int, str]]:
    """The parts between separators that are not in brackets, with their positions."""
    depth = start = 0
    for match in re.finditer("[" + re.escape(pairs + separator) + "]", text):
        if match[0] == separator:
            if depth == 0:
                yield start, text[start : match.start()]
                start = match.end()
        else:
            depth += 1 if match[0] in pairs[::2] else -1
    yield start, text[start:]


def fetch(url: str, cache: Path, limit: int = MAX_ARCHIVE, sha256: str | None = None) -> bytes:
    """Get a file that never changes.

    If the registry has no checksum for it, the one in the cache only tells whether the file
    there is complete.
    """
    path = cache / "text" / hashlib.sha256(url.encode()).hexdigest()
    try:
        with path.open("rb") as handle:
            digest = handle.read(64).decode("ascii", "replace")
            data = handle.read()
        if hashlib.sha256(data).hexdigest() == digest and sha256 in (None, digest):
            return data
    except OSError:
        pass
    data = get(url, limit)[0]
    digest = hashlib.sha256(data).hexdigest()
    if sha256 is not None and digest != sha256.lower():
        raise PackageIndexError(f"checksum mismatch for {url}")
    store(path, digest.encode() + data)
    return data


class Files(dict[str, str]):
    """The text files of a release, by path."""

    is_complete = True  # False if one was too large to read

    @property
    def size(self) -> int:
        return sum(map(len, self.values()))


def unpack(data: bytes, endings: tuple[str, ...], is_zip: bool = False) -> Files:
    """The text files with these endings, without the directory that everything is in."""
    try:
        if is_zip:
            raw = read_zip(data, endings, MAX_SOURCES)
        else:
            raw = read_tar(data, endings, endings, MAX_SOURCES)
    except ArchiveError as exc:
        if "too " in str(exc):
            raise TooLargeError(str(exc)) from exc
        raise
    paths = {p.removeprefix("./"): d for p, d in raw.items()}
    tops = {p.partition("/")[0] for p in paths}
    is_wrapped = len(tops) == 1 and all("/" in p for p in paths)
    found = Files(
        {
            (p.partition("/")[2] if is_wrapped else p): (d or b"").decode("utf-8", "replace")
            for p, d in paths.items()
        }
    )
    found.is_complete = None not in paths.values()
    return found
