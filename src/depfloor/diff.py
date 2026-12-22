"""Compare all that a package offers in two versions, or a project with its last release."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .api import ArchiveError, Package, State, Symbol
from .check import PythonReleases
from .files import MAX_SOURCE, read_inside, read_source
from .history import _python_dependency
from .index import DEFAULT_INDEX, Index, PackageIndexError
from .java.package import JavaPackage
from .java.registry import DEFAULT_REGISTRY as DEFAULT_MAVEN
from .java.registry import MavenRegistry
from .javascript.package import SCRIPTS, JsPackage
from .javascript.project import read_manifest
from .javascript.registry import DEFAULT_REGISTRY as DEFAULT_NPM
from .javascript.registry import Registry
from .metadata import ProjectError, read_pyproject, table
from .pinned import Name
from .project import NOT_SOURCE, PYTHON_MINORS, load_project
from .rust.crate import Crate
from .rust.project import read_cargo
from .rust.registry import DEFAULT_REGISTRY as DEFAULT_CRATES
from .rust.registry import CrateRegistry
from .surface import Differences, differences, length, public, state
from .upgrade import Upgrade, canonical, is_stable

LANGUAGES = ("python", "javascript", "rust", "java")
OWN = LANGUAGES[:3]  # whose projects can be compared without building them
MAX_FILES = 50_000
MAX_TREE = 200 * 1024 * 1024
GIT_SECONDS = 120
NOT_READ = {"node_modules", ".git", ".venv", "__pycache__", ".tox", ".nox"}
# What tools leave in a directory that they made. Its name may be that of a package, too.
MADE = ("CACHEDIR.TAG", "pyvenv.cfg", ".rustc_info.json")
# These only copy the files of a project, so that what is not there will not be in a release.
PLAIN_BUILDS = ("hatchling", "flit_core", "poetry.core", "pdm.backend", "uv_build", "setuptools")
BUILDS_CODE = re.compile(
    rb"\b(?:ext_modules|cythonize|cffi_modules|rust_extensions|cmdclass)\b"
    rb"|\bpackage_dir\s*=\s*(?!\{\s*[\"']{2}\s*:[^,}]*,?\s*\})"
)
# Settings that put files elsewhere in a release, or make some.
MOVES_FILES = {
    "force-include", "hooks", "sources", "package-dir", "ext-modules", "cmdclass", "build",
    "custom-hook", "editable-backend",
}  # fmt: skip
Files = dict[str, bytes | None]


@dataclass(frozen=True)
class Change:
    name: str
    detail: str = ""


@dataclass
class Diff:
    package: str
    language: str
    old: str
    new: str
    names: int = 0  # that the old version offers
    removed: list[Change] = field(default_factory=list)
    changed: list[Change] = field(default_factory=list)
    added: list[Change] = field(default_factory=list)
    defaults: list[Change] = field(default_factory=list)
    extended: list[Change] = field(default_factory=list)  # what can be called in more ways
    unsure: list[str] = field(default_factory=list)
    is_open: bool = False  # The old version may offer more than the names that were read.
    is_own: bool = False  # the new one is a project, not a release
    version: str = ""  # that the project says it has

    @property
    def is_empty(self) -> bool:
        """Whether too little was compared to say anything."""
        return 2 * len(self.unsure) >= self.names

    @property
    def breaks(self) -> bool:
        return bool(self.removed or self.changed)

    @property
    def level(self) -> str:
        """What semantic versioning asks for."""
        if self.breaks:
            return "major"
        return "minor" if self.added or self.extended else "patch"

    @property
    def next(self) -> str:
        """The lowest version that says so, or nothing if the versions are years or unclear."""
        parts = _numbers(self.old)
        if parts is None or parts[0] >= 1000:
            return ""
        major, minor, patch = parts
        level = self.level
        if not major:  # Before 1.0, the second number is for what breaks.
            return f"0.{minor + 1}.0" if level == "major" else f"0.{minor}.{patch + 1}"
        if level == "major":
            return f"{major + 1}.0.0"
        return f"{major}.{minor + 1}.0" if level == "minor" else f"{major}.{minor}.{patch + 1}"

    @property
    def is_announced(self) -> bool:
        """Whether the new version number already says how much changes."""
        now, before = _numbers(self.version or self.new), _numbers(self.old)
        if now and before and before[0] >= 1000:
            return now > before  # The numbers are dates.
        needed = _numbers(self.next)
        return now is not None and needed is not None and now >= needed


def _numbers(version: str) -> tuple[int, int, int] | None:
    """Also of a tag such as "release-1.4.0", but not of a commit such as "5ca2797"."""
    match = re.match(
        r"(?:[A-Za-z][\w@/.-]*?[-@/_])?v?(\d{1,9})(?:\.(\d{1,9}))?(?:\.(\d{1,9}))?", version
    )
    if match and match[2] is None and (match.end() < len(version) or len(match[1]) > 4):
        return None
    return (int(match[1]), int(match[2] or 0), int(match[3] or 0)) if match else None


# -- two releases ----------------------------------------------------------


def between(package: str, old: str, new: str | None, language: str, url: str | None = None) -> Diff:
    """Raises ``ProjectError`` if one of the versions cannot be read."""
    try:
        name, versions, load = _open(package, language, url)
        first = _pick(name, versions, old)
        last = _pick(name, versions, new) if new else _newest_of(package, language, url)
        if first == last:
            raise ProjectError(f"both versions are {name} {first}")
        if last < first:
            raise ProjectError(f"{last} is older than {first}; name the older one first")
        result = Diff(name, language, str(first), str(last))
        compare(load(first), load(last), result)
        return result
    except (PackageIndexError, ArchiveError) as exc:
        raise ProjectError(str(exc)) from exc


def _open(
    package: str, language: str, url: str | None
) -> tuple[str, list[Any], Callable[[Any], Any]]:
    """The name, the sorted versions, and what reads one of them."""
    if language == "python":
        pythons = [f"3.{minor}.99" for minor in PYTHON_MINORS]
        index = Index(url or DEFAULT_INDEX)
        index.include_yanked = True
        releases = PythonReleases(_python_dependency(package, pythons), index)
        return releases.name, sorted(releases.archives), releases.package
    if language == "javascript":
        npm = Registry(url or DEFAULT_NPM)
        tarballs, _ = npm.releases(package)
        return package, list(tarballs), lambda v: npm.package(tarballs[v])
    if language == "rust":
        crates = CrateRegistry(url or DEFAULT_CRATES)
        archives = crates.releases(package)
        return package, list(archives), lambda v: crates.package(archives[v])
    if language == "java":
        if package.count(":") != 1:
            raise ProjectError("write a Java package as GROUP:NAME, such as com.google.guava:guava")
        maven = MavenRegistry(url or DEFAULT_MAVEN)
        return package, maven.versions(package), lambda v: maven.package(package, v)
    raise ProjectError(f"this works for {', '.join(LANGUAGES)}, not for {language}")


def _newest_of(package: str, language: str, url: str | None) -> Any:
    """Not one that was withdrawn."""
    if language != "python":
        name, versions, _ = _open(package, language, url)
        return _newest(name, versions)
    pythons = [f"3.{minor}.99" for minor in PYTHON_MINORS]
    dependency = _python_dependency(package, pythons)
    releases = Index(url or DEFAULT_INDEX).releases(dependency.name, pythons)
    return _newest(dependency.name, sorted(releases))


def _pick(name: str, versions: list[Any], text: str) -> Any:
    try:
        found = Upgrade({canonical(name): text})._target(name, versions)
    except ValueError as exc:
        raise ProjectError(f"{name}: {exc}") from exc
    if found is None:
        raise ProjectError(f"{name}: there is no release {text}")
    return found


def _newest(name: str, versions: list[Any]) -> Any:
    found = next((v for v in reversed(versions) if is_stable(v)), None)
    if found is None:
        raise ProjectError(f"{name} has no stable release")
    return found


# -- a project -------------------------------------------------------------


def own(
    root: Path,
    language: str,
    against: str | None = None,
    revision: str | None = None,
    url: str | None = None,
) -> Diff:
    """Compare a project with a release of it, or with what it was in a revision of git."""
    if language not in OWN:
        raise ProjectError(f"this works for projects in {', '.join(OWN)}, not in {language}")
    name, version = _identity(root, language)
    now = _build(root, language, _tree(root), name)
    if revision:
        files = _from_git(root, revision)
        before: Any = _build(root, language, files, name, is_old=True)
        base = _version_in(files, language) or revision
        result = Diff(name, language, base, "this project", is_own=True)
    else:
        try:
            _, versions, load = _open(name, language, url)
            newest = None if against else _newest_of(name, language, url)
            released = _pick(name, versions, against) if against else newest
            before = load(released)
        except PackageIndexError as exc:
            if str(exc).startswith("HTTP 404"):
                raise ProjectError(
                    f"{name} has no release yet; compare with a tag instead: --against-git v1.0.0"
                ) from exc
            raise ProjectError(str(exc)) from exc
        except ArchiveError as exc:
            raise ProjectError(str(exc)) from exc
        result = Diff(name, language, str(released), "this project", is_own=True)
    result.version = version
    compare(before, now, result, _generated(root) if language == "python" else b"")
    return result


def _identity(root: Path, language: str) -> tuple[str, str]:
    """The name, and the version if it is written down."""
    if language == "python":
        content = read_pyproject(root)
        project = table(content, "project") or table(content, "tool", "poetry")
        name = project.get("name") or load_project(root).name
    elif language == "javascript":
        project = read_manifest(root)
        name = project.get("name")
    else:
        project = table(read_cargo(root), "package")
        name = project.get("name")
    if not isinstance(name, str) or not name:
        raise ProjectError("the project has no name")
    version = project.get("version")
    if language == "rust" and isinstance(version, dict):
        version = _of_workspace(root)
    if language == "python" and not version:
        version = _in_source(root)
    return name, version if isinstance(version, str) else ""


def _of_workspace(root: Path) -> str:
    """The version in a Cargo.toml above, as in ``version.workspace = true``."""
    for folder in (root, *list(root.parents)[:5]):
        try:
            found = table(read_cargo(folder), "workspace", "package").get("version")
        except ProjectError:
            continue
        if isinstance(found, str):
            return found
        if (folder / ".git").exists():
            break
    return ""


IN_SOURCE = re.compile(
    rb"""^(?:__version__|VERSION|version)\s*(?::\s*[\w.\[\]]+\s*)?=\s*["'](\d[\w.+!-]{0,50})["']""",
    re.MULTILINE,
)
VERSION_FILES = ("__init__.py", "__about__.py", "_version.py", "version.py", "__version__.py")


def _in_source(root: Path) -> str:
    """``__version__ = "1.2"``, if all places that say so agree."""
    found = set()
    for source in load_project(root).sources:
        folders = source.relative_to(root).parts[:-1] if source.is_relative_to(root) else ()
        if len(folders) <= 3 and (source.name in VERSION_FILES or not folders):
            try:
                found |= {m[1] for m in IN_SOURCE.finditer(read_source(source))}
            except OSError:
                continue
    return found.pop().decode() if len(found) == 1 else ""


def _version_in(files: Files, language: str) -> str:
    file = {"python": "pyproject.toml", "javascript": "package.json", "rust": "Cargo.toml"}[
        language
    ]
    try:
        text = (files.get(file) or b"").decode("utf-8-sig")
        content = json.loads(text) if file.endswith(".json") else tomllib.loads(text)
        if language == "python":
            content = content.get("project") or content["tool"]["poetry"]
        elif language == "rust":
            content = content["package"]
        found = content.get("version")
    except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
        return ""
    return found if isinstance(found, str) else ""


WANTED = (".py", ".pyi", ".pyx", ".rs", *SCRIPTS)
MANIFESTS = ("pyproject.toml", "package.json", "Cargo.toml")


def _tree(root: Path) -> Files:
    """The source files of a project, by their path in it."""
    found: Files = {}
    left = MAX_TREE
    waiting = [root]
    while waiting:
        for path in waiting.pop().iterdir():
            # Links could lead to files that do not belong to the project.
            if path.is_symlink() or path.is_junction():
                continue
            if path.is_dir():
                if path.name not in NOT_READ and not any((path / m).exists() for m in MADE):
                    waiting.append(path)
                continue
            if not path.name.endswith(WANTED) and path.name not in MANIFESTS:
                continue
            size = path.stat().st_size
            left -= size
            if left < 0 or len(found) >= MAX_FILES:
                raise ProjectError("the project is too large to compare")
            data = path.read_bytes() if size <= MAX_SOURCE and path.is_file() else None
            found[path.relative_to(root).as_posix()] = data
    return found


def _from_git(root: Path, revision: str) -> Files:
    git = _git(revision)
    # These run no filters, hooks or other programs that the repository may name.
    listed = _run_git(git, root, ["ls-tree", "-r", "-z", "-l", revision], b"", revision)
    wanted: list[tuple[str, bytes]] = []
    left = MAX_TREE
    for entry in listed.split(b"\0")[:-1]:
        about, _, raw = entry.partition(b"\t")
        mode, kind, digest, size = about.split()
        name = raw.decode("utf-8", "replace")
        is_wanted = name.endswith(WANTED) or name.rpartition("/")[2] in MANIFESTS
        if kind != b"blob" or mode == b"120000" or not is_wanted or NOT_READ & {*name.split("/")}:
            continue
        left -= int(size)
        if left < 0 or len(wanted) >= MAX_FILES:
            raise ProjectError("the project is too large to compare")
        wanted.append((name, digest))
    asked = b"".join(digest + b"\n" for _, digest in wanted)
    answer = _run_git(git, root, ["cat-file", "--batch"], asked, revision)
    found: Files = {}
    position = 0
    for name, _ in wanted:
        end = answer.index(b"\n", position)
        length_ = int(answer[position:end].split()[2])
        data = answer[end + 1 : end + 1 + length_]
        found[name] = data if length_ <= MAX_SOURCE else None
        position = end + length_ + 2
    return found


def _git(revision: str) -> str:
    if not re.fullmatch(r"[\w][\w./@^~+-]*", revision):
        raise ProjectError(f"not a revision of git: {revision}")
    git = shutil.which("git")
    if git is None:
        raise ProjectError("this needs git, which was not found")
    return git


def _run_git(git: str, root: Path, options: list[str], given: bytes, revision: str) -> bytes:
    try:
        done = subprocess.run(  # noqa: S603
            [git, "-C", str(root), "-c", "core.fsmonitor=false", *options],
            input=given,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1"},
            capture_output=True,
            timeout=GIT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProjectError(f"git did not work: {exc}") from exc
    if done.returncode:
        reason = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no reason"]
        raise ProjectError(f"git cannot read {revision}: {reason[0]}")
    return done.stdout


def _build(root: Path, language: str, files: Files, name: str, is_old: bool = False) -> Any:
    if language == "javascript":
        return JsPackage({p: d for p, d in files.items() if p.endswith((*SCRIPTS, "package.json"))})
    if language == "rust":
        return Crate({p: d for p, d in files.items() if p.endswith((".rs", "Cargo.toml"))})
    project = load_project(root)
    own = set(project.own_modules)
    if is_old and re.sub(r"[-.]", "_", project.name) not in own:
        # Every package at the top belongs to the project, also those that are gone now.
        tops = {p.split("/")[0] for p in files if p.count("/") == 1 and p.endswith("/__init__.py")}
        own |= {top for top in tops if top.lower() not in NOT_SOURCE}
    starts = set()
    for source in project.sources:
        if not source.is_relative_to(root):
            continue
        parts = source.relative_to(root).parts
        at = next((i for i, p in enumerate(parts) if Path(p).stem in own), None)
        if at is not None:
            starts.add("/".join(parts[:at]) + "/" if at else "")
    found: Files = {}
    for path, data in files.items():
        for start in starts:
            inner = path.removeprefix(start)
            top = inner.partition("/")[0]
            is_own = bool(start) or Path(top).stem in own
            if path.startswith(start) and is_own and path.endswith((".py", ".pyi", ".pyx")):
                found[inner] = None if path.endswith(".pyx") else data
    if not found:
        raise ProjectError("no source files found; set tool.depfloor.source")
    return Package(found, complete=not _builds_code(root))


def _builds_code(root: Path) -> bool:
    """Whether building the project may make modules that are not in its source."""
    content = read_pyproject(root)
    build = table(content, "build-system")
    backend = str(build.get("build-backend", "setuptools"))
    if not backend.startswith(PLAIN_BUILDS) or "backend-path" in build:
        return True
    for tool in ("hatch", "setuptools", "poetry", "pdm", "flit"):
        if _moves_files(table(content, "tool", tool)):
            return True
    try:
        return bool(BUILDS_CODE.search(read_inside(root, "setup.py")))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _moves_files(settings: Any, depth: int = 0) -> bool:
    if not isinstance(settings, dict) or depth > 8:
        return False
    for key, value in settings.items():
        if key == "build" and depth == 0 and isinstance(value, dict) and value.keys() & {"targets"}:
            pass  # Hatch lists there what to pack; only some of it matters.
        elif key == "package-dir" and isinstance(value, dict) and value.keys() == {""}:
            continue
        elif key == "packages" and isinstance(value, list):
            if any(isinstance(v, dict) and "to" in v for v in value):
                return True
        elif key in MOVES_FILES:
            return True
        if _moves_files(value, depth + 1):
            return True
    return False


def _generated(root: Path) -> bytes:
    """Where a project names the files that its build writes."""
    texts = []
    for name in ("pyproject.toml", "setup.py", "setup.cfg", ".gitignore", "MANIFEST.in"):
        try:
            texts.append(read_inside(root, name))
        except OSError:
            continue
    return b"\n".join(texts)


# -- comparing -------------------------------------------------------------


def compare(old: Any, new: Any, result: Diff, generated: bytes = b"") -> None:
    """Fill ``result``. What cannot be judged for sure is only counted."""
    before = _listed(old, result.package)
    result.names = len(before)
    if isinstance(old, (JsPackage, Crate)):
        result.is_open = old.is_open
    ask = _ask(new)
    answers = [(symbol, number, ask(symbol)) for symbol, number in before]
    there: dict[int, Any] = {}
    gone: dict[int, list[Any]] = {}
    for symbol, number, answer in answers:
        if answer is State.MISSING and _is_generated(symbol, generated):
            answer = State.UNKNOWN
        if answer is State.EXISTS:
            there.setdefault(number, symbol)
        elif answer is State.MISSING:
            gone.setdefault(number, []).append(symbol)
        else:
            result.unsure.append(str(symbol))
    paths = {_key(symbol) for symbols in gone.values() for symbol in symbols}
    for number, symbols in gone.items():
        symbol = min(symbols, key=_length)
        # What is in something that is gone is not worth its own line.
        if _is_inside(symbol, paths):
            continue
        still = f"still there as {there[number]}" if number in there else ""
        result.removed.append(Change(str(symbol), still))
    for symbol in there.values():
        found = _details(old, new, symbol)
        result.changed += [Change(str(symbol), text) for text in found.breaking]
        result.defaults += [Change(str(symbol), text) for text in found.defaults]
        result.extended += [Change(str(symbol), text) for text in found.added]
        if found.is_unclear:
            result.unsure.append(str(symbol))
    if isinstance(old, JsPackage) and (was := old.is_function()) is not False:
        now = new.is_function()
        if was and now is False:
            text = "the package itself can no longer be called, as it is no function any more"
            result.changed.append(Change(result.package, text))
        elif now is not True:
            result.unsure.append(result.package)
    earlier = _ask(old)
    known = {str(symbol) for symbol, _ in before}
    added: dict[int, list[Any]] = {}
    for symbol, number in _listed(new, result.package):
        if str(symbol) not in known and earlier(symbol) is State.MISSING:
            added.setdefault(number, []).append(symbol)
    paths = {_key(symbol) for symbols in added.values() for symbol in symbols}
    for symbols in added.values():
        symbol = min(symbols, key=_length)
        if not _is_inside(symbol, paths):
            result.added.append(Change(str(symbol)))
    every = (result.removed, result.changed, result.added, result.defaults, result.extended)
    for changes in every:
        changes.sort(key=lambda c: c.name)


def _listed(package: Any, name: str) -> list[tuple[Any, int]]:
    if isinstance(package, Package):
        return list(public(package))
    if isinstance(package, JsPackage):
        return [(symbol, hash(symbol)) for symbol in package.public(name)]
    if isinstance(package, Crate):
        return list(package.public(name.replace("-", "_")))
    return [(symbol, hash(symbol)) for symbol in package.public()]


def _ask(package: Any) -> Callable[[Any], State]:
    if isinstance(package, Package):
        return lambda symbol: state(package, symbol)
    if isinstance(package, Crate):
        return lambda symbol: (
            State.MISSING if package.is_private_now(symbol) else package.state(symbol)
        )
    return lambda symbol: package.state(symbol)


def _length(symbol: Any) -> tuple[int, tuple[str, ...]]:
    if isinstance(symbol, Symbol):
        return length(symbol)
    path = symbol.path
    return len(path), path


def _key(symbol: Any) -> tuple[str, ...]:
    return tuple(str(symbol).split(".")) if isinstance(symbol, Name) else symbol.path


def _is_inside(symbol: Any, others: set[tuple[str, ...]]) -> bool:
    key = _key(symbol)
    return any(key[:i] in others for i in range(1, len(key)))


def _is_generated(symbol: Any, generated: bytes) -> bool:
    if not generated or not isinstance(symbol, Symbol):
        return False
    return any(f"{part}.py".encode() in generated for part in symbol.path[1:])


def _details(old: Any, new: Any, symbol: Any) -> Differences:
    if isinstance(old, Package) and symbol.attrs:
        return differences(old, new, symbol)
    if isinstance(old, JavaPackage) and symbol.member:
        return _overloads(old, new, symbol)
    return Differences()


def _overloads(old: JavaPackage, new: JavaPackage, symbol: Name) -> Differences:
    """Which parameters of a Java method, or types of a field, nothing accepts any more."""
    before, after = old.types(symbol), new.types(symbol)
    if before is None or after is None:
        return Differences(is_unclear=old.own_types(symbol) != new.own_types(symbol))
    found = []
    accepted = {kind.partition(")")[0] for kind in after}
    for kind, usable in sorted(before.items()):
        if not usable or kind in after:
            continue
        start, _, returned = kind.partition(")")
        if not returned:
            found.append(f"has no longer the type {_types(kind)}")
        elif start not in accepted:
            found.append(f"no longer accepts ({_types(start[1:])})")
        else:
            found.append(f"({_types(start[1:])}) no longer returns {_types(returned)}")
    known = {kind.partition(")")[0] for kind in before}
    added = [
        f"now also accepts ({_types(kind.partition(')')[0][1:])})"
        for kind, usable in sorted(after.items())
        if usable and kind[0] == "(" and kind.partition(")")[0] not in known
    ]
    return Differences(found, added=[] if found else added)


PRIMITIVES = {
    "B": "byte", "C": "char", "D": "double", "F": "float", "I": "int", "J": "long",
    "S": "short", "Z": "boolean", "V": "void",
}  # fmt: skip
JAVA_TYPE = re.compile(r"(\[*)(?:L([^;]+);|([BCDFIJSZV]))")


def _types(text: str) -> str:
    """``ILjava/lang/String;`` as ``int, String``."""
    return ", ".join(
        (PRIMITIVES[m[3]] if m[3] else re.split(r"[/$]", m[2])[-1]) + "[]" * len(m[1])
        for m in JAVA_TYPE.finditer(text)
    )
