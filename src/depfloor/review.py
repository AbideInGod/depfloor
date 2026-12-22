"""Compare the versions that another commit had with those of now, such as in a pull request."""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from .diff import _git, _run_git
from .javascript.project import JsDependency
from .javascript.project import load_project as load_js
from .metadata import ProjectError
from .pinned import PinnedProject
from .project import load_dependencies
from .text.engine import Exactly, TextProject
from .upgrade import Upgrade, _normal, _plain, canonical, is_stable, read_lock

MAX_FILE = 100 * 1024 * 1024
MAX_FILES = 5_000
DEPTH = 3  # directories below the project, for files that others include
MANIFESTS = {
    "Pipfile", "Pipfile.lock", "pixi.lock", "setup.py", "go.mod", "Gemfile", "Gemfile.lock",
    "Cargo.lock", "DESCRIPTION", "gradle.lockfile", "mix.exs", "Package.swift", "rebar.config",
}  # fmt: skip
SUFFIXES = {
    ".toml", ".cfg", ".txt", ".in", ".lock", ".yml", ".yaml", ".json", ".xml", ".gradle", ".kts",
    ".csproj", ".props", ".targets", ".sbt", ".edn", ".clj", ".properties", ".gemspec", ".scala",
}  # fmt: skip
# Without a lock file, these can still be compared, as the project says what it allows.
WITH_RANGES = ("python", "javascript")
PINNED = ("go", "java", "csharp", "scala", "clojure")

Pick = Callable[[Sequence[Any]], list[Any]]


@dataclass
class Review(Upgrade):
    """An upgrade of what has another version than before, to the version of now."""

    base: str = ""
    before: dict[str, str | Pick] = field(default_factory=dict)  # a version, or those allowed
    after: dict[str, str] = field(default_factory=dict)  # if it is one version
    changed: set[str] = field(default_factory=set)
    new: list[str] = field(default_factory=list)

    @property
    def origin(self) -> str:
        return f"compared with the versions in {self.base}"

    def wants(self, name: str) -> bool:
        return canonical(name) in self.changed

    def require(self, known: Iterable[str]) -> None:
        """Nobody named them, so nothing can be wrong."""

    def choose(self, name: str, allowed: Sequence[Any], known: Iterable[Any]) -> list[Any]:
        every = sorted(known)
        key = canonical(name)
        if key not in self.changed:
            return list(allowed[-1:])
        before = self.before[key]
        old = _find(before, every, "before") if isinstance(before, str) else before(every)[-1:]
        after = self.after.get(key)
        new = _find(after, every, "now") if after else list(allowed[-1:])
        if not old or not new:
            raise ValueError("no matching release")
        self.current[name], self.known[name] = old[0], [v for v in every if v >= old[0]]
        if new[0] < old[0]:
            raise ValueError(f"goes back from {old[0]} to {new[0]}, which is not compared")
        between = [v for v in every if old[0] < v < new[0] and is_stable(v)]
        return old if new == old else [*old, *between, *new]

    def adapt(self, project: Any) -> None:
        """Let a project that names one version of each dependency name those of before."""
        if isinstance(project, PinnedProject):
            for each in project.dependencies:
                before = self.before.get(canonical(each.name))
                if self.wants(each.name) and isinstance(before, str):
                    each.version = before


def _find(text: str, every: list[Any], when: str) -> list[Any]:
    found = [v for v in every if _normal(_plain(v)) == _normal(text)]
    if not found:
        raise ValueError(f"version {text}, which was in use {when}, is not available")
    return found[-1:]


def _is_wanted(path: PurePosixPath) -> bool:
    return path.name in MANIFESTS or path.suffix in SUFFIXES


def _write(root: Path, base: str, target: Path) -> Path:
    """Write the files of the project that may list dependencies as they were in ``base``."""
    git = _git(base)
    top = _run_git(git, root, ["rev-parse", "--show-toplevel"], b"", base)
    folder = root.resolve().relative_to(Path(top.decode().strip()).resolve())
    listed = _run_git(git, root, ["ls-tree", "-r", "-z", "-l", "--full-tree", base], b"", base)
    parts = folder.parts
    wanted: list[tuple[PurePosixPath, bytes, int]] = []
    for entry in listed.split(b"\0")[:-1]:
        about, _, raw = entry.partition(b"\t")
        mode, kind, digest, length = about.split()
        path = PurePosixPath(raw.decode("utf-8", "replace"))
        if kind != b"blob" or mode == b"120000" or not _is_wanted(path) or int(length) > MAX_FILE:
            continue
        # Those above can be lock files of a workspace.
        above = path.parent.parts == parts[: len(path.parent.parts)]
        below = path.parts[: len(parts)] == parts and len(path.parts) - len(parts) <= DEPTH + 1
        if (above or below) and not {"..", "node_modules", ".git"} & set(path.parts):
            wanted.append((path, digest, int(length)))
    if len(wanted) > MAX_FILES:
        raise ProjectError("the project has too many files to compare")
    asked = b"".join(digest + b"\n" for _, digest, _ in wanted)
    answer = _run_git(git, root, ["cat-file", "--batch"], asked, base)
    position = 0
    for path, _, size in wanted:
        start = answer.index(b"\n", position) + 1
        file = target.joinpath(*path.parts)
        if not re.search(r'[\\:*?"<>|]', str(path)):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(answer[start : start + size])
        position = start + size + 1
    (target / ".git").mkdir(exist_ok=True)  # Where the search for lock files ends.
    found = target / folder
    found.mkdir(parents=True, exist_ok=True)
    return found


def _versions(root: Path, language: str, load: Callable[[Path], Any]) -> dict[str, str | Pick]:
    """The version of each dependency, or what picks those that are allowed."""
    if language == "python":
        return {canonical(d.name): _allowed(d.declared, d.allowed) for d in load_dependencies(root)}
    if language == "javascript":
        found = load_js(root, with_sources=False).dependencies
        return {canonical(d.name): _allowed(d.declared, _of_npm(d)) for d in found}
    project = load(root)
    if isinstance(project, PinnedProject):
        return {canonical(d.name): d.version for d in project.dependencies}
    if isinstance(project, TextProject):
        return {
            canonical(d.name): d.constraint.text
            for d in project.dependencies
            if isinstance(d.constraint, Exactly)
        }
    return {}


def _of_npm(dependency: JsDependency) -> Pick:
    return lambda every: sorted({v for r in dependency.ranges for v in r.filter(every)})


class _Allowed:
    """What a project allows; two are the same if they are written the same."""

    def __init__(self, declared: str, pick: Pick) -> None:
        self.declared = declared
        self.pick = pick

    def __call__(self, every: Sequence[Any]) -> list[Any]:
        stable = [v for v in self.pick(every) if is_stable(v)]
        return stable or self.pick(every)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Allowed) and self.declared == other.declared

    def __hash__(self) -> int:
        return hash(self.declared)


def _allowed(declared: str, pick: Pick) -> Pick:
    return _Allowed(declared, pick)


def prepare(root: Path, language: str, base: str, load: Callable[[Path], Any]) -> Review:
    """What changed since ``base``. ``load`` reads projects of languages without ranges."""
    if not re.fullmatch(r"[\w][\w./@^~+-]*", base):
        raise ProjectError(f"not a revision of git: {base}")
    try:  # What the other branch got since then is not a change of this one.
        commit = (
            _run_git(_git(base), root, ["merge-base", base, "HEAD"], b"", base).decode().strip()
        )
    except ProjectError:
        commit = base  # Not everything was downloaded.
    lock, locked = read_lock(root, language)
    with tempfile.TemporaryDirectory(prefix="depfloor-") as temporary:
        old = _write(root, commit, Path(temporary).resolve())
        old_lock, old_locked = read_lock(old, language)
        review = Review(lock=lock, base=base)
        if lock and old_lock:
            review.before = {name: versions[-1] for name, versions in old_locked.items()}
            review.after = {name: versions[-1] for name, versions in locked.items()}
            now: dict[str, Any] = dict(review.after)
        elif language in (*WITH_RANGES, *PINNED):
            try:
                review.before = _versions(old, language, load)
            except ProjectError as exc:
                if any(p.is_file() for p in old.iterdir()):
                    raise ProjectError(f"cannot read the project in {base}: {exc}") from exc
            now = _versions(root, language, load)
            review.after = {name: v for name, v in now.items() if isinstance(v, str)}
        else:
            raise ProjectError(
                f"there is no lock file in both {base} and this directory, which is needed to "
                f"compare {language} projects"
            )
    for name, version in now.items():
        if name not in review.before:
            review.new.append(name)
        elif review.before[name] != version:
            review.changed.add(name)
    if lock and old_lock and language in WITH_RANGES:
        direct = {canonical(n) for n in _versions(root, language, load)}
        review.changed &= direct
        review.new = [name for name in review.new if name in direct]
    return review
