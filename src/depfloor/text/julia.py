"""Julia: packages in the General registry, whose modules have no secrets.

Anyone can write ``Package.name`` for everything in a module, exported or not. That includes
what the module itself gets from others with ``using``.
"""

from __future__ import annotations

import hashlib
import io
import re
import tarfile
import tomllib
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..api import ArchiveError, State, _BoundedGzip
from ..check import Result
from ..index import MAX_INDEX, PackageIndexError, TooLargeError, cache_dir, get
from ..javascript.registry import Budget
from ..javascript.semver import Range, SemVer
from ..metadata import ProjectError
from ..upgrade import Upgrade
from ..usage import Usage
from . import engine
from .engine import Dependency, Item, TextProject, TextReleases, hide
from .julia_names import MODULES, NAMES

DEFAULT_REGISTRY = "https://raw.githubusercontent.com/JuliaRegistries/General/master/"
PACKAGES = "https://pkg.julialang.org/package/"
MANIFESTS = ("Project.toml", "JuliaProject.toml")
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,100}")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
COMMENT = r"#=(?:(?!=#).)*+(?:=#)?|#[^\n]*"
STRING = (
    r'"""(?:[^"\\]|\\.|"(?!""))*+(?:""")?|"(?:[^"\\]|\\.)*+"?|'
    r"(?<![\w)\]}'])'(?:[^'\\\n]|\\.[^'\n]*)'"
)
HIDDEN = re.compile(f"{STRING}|{COMMENT}", re.DOTALL)
# Documentation says a lot of names, but other strings may become some.
NOT_CODE = re.compile(
    r'"""(?:[^"\\]|\\.|"(?!""))*+(?:""")?|(?P<keep>"(?:[^"\\]|\\.)*+"?)|' + COMMENT, re.DOTALL
)
WORD = r"@?[^\W\d]\w*!*"
IMPORT = re.compile(r"(?<![\w.:@])(using|import)[ \t]+((?:,[ \t]*\n|[^\n;#])+)")
DEFINED = re.compile(
    rf"\b(?:function|macro|struct|abstract[ \t]+type|primitive[ \t]+type|module|baremodule"
    rf"|const|global|@enum|@kwdef[ \t]+(?:mutable[ \t]+)?struct)[ \t]+(?:\w+\.)*({WORD})"
)
# f(x) = 1, or a::Int = 1, or a = 1
ASSIGNED = re.compile(rf"^[ \t]*({WORD})[ \t]*+(?:\{{[^\n{{}}]*\}})?(?=[(:=])", re.MULTILINE)
NOT_READ = re.compile(r"(?:tests?|docs?|examples?|bench\w*|perf)/")
MAX_TOTAL = 200 * 1024 * 1024
MAX_MEMBERS = 50_000


def is_project(root: Path) -> bool:
    return any((root / name).is_file() for name in MANIFESTS)


def load_project(root: Path) -> TextProject:
    config = engine.read_config(root)
    name = next((n for n in MANIFESTS if (root / n).is_file()), MANIFESTS[0])
    try:
        content = tomllib.loads(engine.read_manifest(root, name))
    except (ValueError, RecursionError) as exc:
        raise ProjectError(f"cannot read {name}: {exc}") from exc
    compat = _table(content, "compat")
    dependencies, skipped = [], []
    for package, uuid in {**_table(content, "deps"), **_table(content, "weakdeps")}.items():
        if package in MODULES:
            continue  # They come with Julia.
        declared = compat.get(package)
        if isinstance(declared, list):
            declared = ", ".join(map(str, declared))
        try:
            constraint = compatible(declared) if isinstance(declared, str) else ANY
        except ValueError:
            skipped.append((package, "is declared with something that is not a range of versions"))
            continue
        dependencies.append(JuliaDependency(package, constraint, uuid=str(uuid).lower()))
    sources, links = engine.find_sources(root, config, ["src", "ext"], (".jl",))
    return TextProject(root, list(dependencies), sources, config.ignore, skipped + links)


def _table(content: dict[str, Any], name: str) -> dict[str, Any]:
    found = content.get(name, {})
    return found if isinstance(found, dict) else {}


@dataclass
class JuliaDependency(Dependency):
    uuid: str = ""  # two packages can have the same name


def compatible(text: str) -> Range:
    """A comma means "or", and ``1.2`` means ``^1.2``."""
    parts = []
    for part in text.replace("≥", ">=").replace("≤", "<=").split(","):
        part = part.strip()
        if not part or "*" in part or "x" in part.lower():
            raise ValueError(f"invalid range {text!r}")
        parts.append(f"^{part}" if part[0].isdigit() and " - " not in part else part)
    return Range(text, Range.parse(" || ".join(parts)).alternatives)


ANY = Range("any version", Range.parse(">=0.0.0").alternatives)


# -- releases --------------------------------------------------------------


@dataclass(frozen=True)
class Release:
    uuid: str
    tree: str  # what git calls the content


@dataclass
class JuliaRegistry:
    url: str = DEFAULT_REGISTRY
    cache: Path = field(default_factory=cache_dir)
    uuids: dict[str, str] = field(default_factory=dict)  # those that the project declares
    budget: Budget = field(default_factory=lambda: Budget(200))

    def __post_init__(self) -> None:
        self.url = self.url.rstrip("/") + "/"
        self._exports: dict[str, set[str] | None] = {}

    def _get(self, name: str, file: str) -> dict[str, Any]:
        if not NAME.fullmatch(name):
            raise PackageIndexError(f"invalid package name {name!r}")
        folder = f"{name[0].upper()}/{name}"
        try:
            body = get(f"{self.url}{folder}/{file}", MAX_INDEX)[0]
            return tomllib.loads(body.decode("utf-8"))
        except PackageIndexError as exc:
            if str(exc).startswith("HTTP 404"):
                raise ValueError("not in the General registry") from exc
            raise
        except (ValueError, RecursionError) as exc:
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}") from exc

    def releases(self, name: str) -> dict[SemVer, Release]:
        uuid = str(self._get(name, "Package.toml").get("uuid", "")).lower()
        if not UUID.fullmatch(uuid):
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}")
        if self.uuids.get(name, uuid) != uuid:
            raise ValueError("another package has this name in the General registry")
        found = {}
        for text, item in self._get(name, "Versions.toml").items():
            tree = str(item.get("git-tree-sha1", "")) if isinstance(item, dict) else ""
            if re.fullmatch(r"[0-9a-f]{40}", tree) and not item.get("yanked"):
                try:
                    found[SemVer.parse(text)] = Release(uuid, tree)
                except ValueError:
                    continue
        return dict(sorted(found.items()))

    def package(self, name: str, version: Any, release: Release) -> JuliaPackage:
        url = f"{PACKAGES}{release.uuid}/{release.tree}"
        files = read_tree(engine.fetch(url, self.cache), release.tree)
        return JuliaPackage(files, self.exports)

    def exports(self, name: str) -> set[str] | None:
        """What ``using`` brings from the newest release of a package, or None if unclear."""
        if name not in self._exports:
            self._exports[name] = None
            if self.budget.allows_another():
                try:
                    releases = {v: r for v, r in self.releases(name).items() if not v.prerelease}
                    if releases:
                        newest = max(releases)
                        package = self.package(name, newest, releases[newest])
                        self._exports[name] = package.exported
                except (PackageIndexError, ArchiveError, ValueError):
                    pass
        return self._exports[name]


def read_tree(data: bytes, expected: str) -> engine.Files:
    """The source code, after comparing everything with what git would call it."""
    found = engine.Files()
    tree: dict[str, Any] = {}
    total = 0
    try:
        with (
            _BoundedGzip(fileobj=io.BytesIO(data)) as stream,
            tarfile.open(fileobj=stream, mode="r:") as archive,
        ):
            for count, member in enumerate(archive):
                path = member.name.removeprefix("./").strip("/")
                total += member.size
                if count > MAX_MEMBERS or total > MAX_TOTAL or len(path) > 1000:
                    raise TooLargeError("archive is too large")
                if member.issym():
                    mode, content = "120000", member.linkname.encode()
                elif member.isfile():
                    handle = archive.extractfile(member)
                    content = handle.read() if handle else b""
                    mode = "100755" if member.mode & 0o100 else "100644"
                    if path.endswith(".jl") and not NOT_READ.match(path):
                        found[path] = content.decode("utf-8", "replace")
                else:
                    continue
                *folders, last = path.split("/")
                if len(folders) > 100:
                    raise TooLargeError("archive has too long paths")
                place = tree
                for folder in folders:
                    place = place.setdefault(folder, {})
                place[last] = mode, _git("blob", content)
        if _hash(tree) != expected:
            raise PackageIndexError(f"checksum mismatch for the tree {expected}")
    except (
        tarfile.TarError, zlib.error, OSError, EOFError, ValueError, AttributeError, TypeError
    ) as exc:  # fmt: skip
        raise ArchiveError(f"unreadable archive: {exc}") from exc
    return found


def _git(kind: str, content: bytes) -> bytes:
    head = f"{kind} {len(content)}\0".encode()
    return hashlib.sha1(head + content, usedforsecurity=False).digest()


def _hash(tree: dict[str, Any]) -> str:
    return _digest(tree).hex()


def _digest(tree: dict[str, Any]) -> bytes:
    entries = []
    for name, value in tree.items():
        if isinstance(value, dict):
            entries.append((name + "/", b"40000 " + name.encode() + b"\0" + _digest(value)))
        else:
            entries.append((name, value[0].encode() + b" " + name.encode() + b"\0" + value[1]))
    entries.sort(key=lambda e: e[0].encode())
    return _git("tree", b"".join(e[1] for e in entries))


class JuliaPackage:
    def __init__(self, files: engine.Files, exports: Any = lambda name: None) -> None:
        self.size = files.size
        self._foreign = exports
        self.is_clear = files.is_complete and bool(files)
        code = "\n".join(hide(NOT_CODE, text) for text in files.values())
        plain = hide(HIDDEN, "\n".join(files.values()))
        self.is_clear &= _has_all(files)
        self._words = set(re.findall(WORD, code)) | set(re.findall(r"\w+!*", code))
        self._defined = set(DEFINED.findall(plain)) | set(_assigned(plain))
        self._macros = {m for m in re.findall(r"\bmacro[ \t]+(\w+)", plain)}
        # Names that are put together while the package is loaded.
        self._pieces = set()
        for inner in re.findall(r"\b[Ss]ymbol\(([^\n]*)", code):
            self._pieces |= {p for p in re.findall(r"[^\W\d]\w*", inner) if len(p) > 1}
        self._evaluates = bool(re.search(r"@eval\b|\beval\(|\binclude_string\(", plain))
        self._whole: list[str] = []  # packages from which it takes everything
        for kind, _, targets, names in _imports(plain):
            if kind == "using" and names is None:
                self._whole += [t.split(".")[0] for t, _ in targets if not t.startswith(".")]
        self.exported: set[str] | None = {
            word
            for m in re.finditer(r"\b(?:export|public)\s+((?:,[ \t]*\n|[^\n;])+)", plain)
            for word in re.findall(WORD, m[1])
        }
        if re.search(r"@reexport|@autodocs|names\(", plain):
            self.exported = None

    def state(self, symbol: Item) -> State:
        if not symbol.parts:
            return State.EXISTS
        name = symbol.parts[0]
        plain = name.lstrip("@")
        if name in self._defined or (name[0] == "@" and plain in self._macros):
            return State.EXISTS
        if not self.is_clear or name in self._words or plain in self._words or name in NAMES:
            return State.UNKNOWN
        if self._evaluates and any(piece in plain for piece in self._pieces):
            return State.UNKNOWN
        for package in dict.fromkeys(self._whole):
            if package in MODULES or package in self._defined:
                continue
            exported = self._foreign(package)
            if exported is None or name in exported:
                return State.UNKNOWN
        return State.MISSING


def _assigned(plain: str) -> Iterable[str]:
    after = re.compile(r"[^\n=]*=(?!=)")
    for match in ASSIGNED.finditer(plain):
        place = match.end()
        if plain[place] == "(":
            place = engine.closing(plain, place) + 1
        if after.match(plain, place):
            yield match[1]


def _has_all(files: engine.Files) -> bool:
    """Whether each file that is included is there. Some are made when a package is installed."""
    names = {path.rpartition("/")[2] for path in files}
    for path, text in files.items():
        if path.startswith("src/"):
            for inner in re.findall(r"\binclude\(([^\n]*)", hide(NOT_CODE, text)):
                said = re.findall(r'"([^"\n]*)"', inner)
                if not said or said[-1].rpartition("/")[2] not in names:
                    return False
    return True


# -- usages ----------------------------------------------------------------


def _imports(
    code: str,
) -> Iterable[tuple[str, int, list[tuple[str, str]], list[tuple[str, int]] | None]]:
    """Each statement: its kind and position, (module, its name here), and names after a colon."""
    for match in IMPORT.finditer(code):
        body, start = match[2], match.start(2)
        head, colon, tail = body.partition(":")
        targets = []
        for part in head.split(","):
            path, _, alias = part.strip().partition(" as ")
            if re.fullmatch(r"\.*@?[^\W\d][\w.!@]*", path.strip()):
                targets.append((path.strip(), alias.strip() or path.strip().split(".")[-1]))
        names = None
        if colon:
            offset = start + len(head) + 1
            names = [
                (m[1], offset + m.start(1))
                for m in re.finditer(rf"(?:^|,)\s*({WORD})(?=\s*(?:,|$|\bas\b))", tail)
            ]
        yield match[1], start, targets, names


def find_usages(texts: list[engine.Text], known: set[str]) -> Iterable[Usage]:
    codes = [(text, hide(HIDDEN, text.raw)) for text in texts]
    here: dict[str, str] = {}  # as modules are called in the project
    for _, code in codes:
        for _, _, targets, names in _imports(code):
            for path, alias in targets if names is None else ():
                if path in known:
                    here[alias] = path
            if names is not None and len(targets) == 1 and targets[0][0] in known:
                here.setdefault(targets[0][0], targets[0][0])
    own = {n for _, code in codes for n in re.findall(r"\bmodule[ \t]+(\w+)", code)}
    called = re.compile(rf"(?<![\w.:@])(@?)([^\W\d]\w*)\.({WORD})")
    for text, code in codes:
        asked = set(re.findall(r"\b(?:isdefined|pkgversion|hasproperty)\(\s*(\w+)", code))
        for _, _, targets, names in _imports(code):
            for path, _ in targets:
                first, _, rest = path.partition(".")
                if first in known and names is None and rest:
                    # import Package.name
                    name = rest.split(".")[0]
                    at = text.raw.find(path)
                    yield text.usage(_item(first, name), max(at, 0), first in asked)
            if names and len(targets) == 1 and targets[0][0] in known:
                for name, at in names:
                    yield text.usage(_item(targets[0][0], name), at, targets[0][0] in asked)
        for match in called.finditer(code):
            package = here.get(match[2])
            if package and match[2] not in own:
                name = match[1] + match[3]
                is_asked = match[2] in asked or bool(
                    re.match(r"[ \t]*=(?!=)", code[match.end() : match.end() + 20])
                )
                yield text.usage(_item(package, name), match.start(), is_asked)


def _item(package: str, name: str) -> Item:
    return Item(package, (name,), f"{package}.{name}")


def check(
    project: TextProject,
    registry: JuliaRegistry,
    locate: bool = True,
    between: bool = False,
    upgrade: Upgrade | None = None,
) -> Result:
    texts = engine.read_all(project)
    registry.uuids = {
        d.name: d.uuid for d in project.dependencies if isinstance(d, JuliaDependency) and d.uuid
    }
    names = {d.name for d in project.dependencies}
    used = {u.symbol.package for u in find_usages(texts, names) if not u.guarded}

    def read(ready: list[TextReleases], result: Result) -> Iterable[Usage]:
        return find_usages(engine.read_all(project, result), {r.name for r in ready})

    return engine.check(project, registry, read, lambda d: d.name in used, locate, between, upgrade)
