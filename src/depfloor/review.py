"""Compare the versions that another commit had with those of now, such as in a pull request."""

from __future__ import annotations

import os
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
    # The versions, of which a lock file may have several, or what picks those that are allowed.
    before: dict[str, list[str] | Pick] = field(default_factory=dict)
    after: dict[str, list[str]] = field(default_factory=dict)  # if they are known
    changed: set[str] = field(default_factory=set)
    new: list[str] = field(default_factory=list)
    unclear: list[tuple[str, str]] = field(default_factory=list)  # changes that nobody can compare
    notes: list[str] = field(default_factory=list)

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
        before, after = self.before[key], self.after.get(key)
        if after:
            new = (_find(after, list(allowed)) or _find(after, every))[-1:]
            if not new:
                raise ValueError(f"version {after[-1]}, which is in use now, is not available")
        else:
            new = list(allowed[-1:])
        if isinstance(before, list):
            # If there are several, others are there because dependencies need them.
            gone = [v for v in before if v not in (after or ())]
            if not gone and new and _find(before, new):
                self.current[name], self.known[name] = new[0], [v for v in every if v >= new[0]]
                return new
            old = _find(gone or before, every)[-1:]
            if not old:
                raise ValueError(f"version {before[-1]}, which was in use, is not available")
        else:
            old = before(every)[-1:]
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
                if self.wants(each.name) and isinstance(before, list):
                    each.version = before[-1]


def _find(texts: list[str], every: list[Any]) -> list[Any]:
    wanted = {_normal(text) for text in texts}
    return [v for v in every if _normal(_plain(v)) in wanted]


def _is_wanted(path: PurePosixPath) -> bool:
    return path.name in MANIFESTS or path.suffix in SUFFIXES


def _is_safe(path: PurePosixPath) -> bool:
    """Git itself refuses such names, but somebody can make a commit that has them."""
    if path.is_absolute() or {"..", ".", ""} & set(path.parts):
        return False
    return os.name != "nt" or not re.search(r'[\\:*?"<>|]', str(path))


def _folder(root: Path, base: str) -> Path:
    """The directory of the project, as seen from the top of the repository."""
    top = _run_git(_git(base), root, ["rev-parse", "--show-toplevel"], b"", base)
    return root.resolve().relative_to(Path(top.decode().strip()).resolve())


def _old_folder(root: Path, base: str, folder: Path) -> Path | None:
    """Where the project was in ``base``, if it was moved since then."""
    given = ["diff", "--no-ext-diff", "--name-status", "-z", "-M", "--diff-filter=R", base]
    parts = _run_git(_git(base), root, given, b"", base).decode("utf-8", "replace").split("\0")
    for old, new in zip(parts[1::3], parts[2::3], strict=False):
        was = PurePosixPath(old)
        if PurePosixPath(new).parent.parts == folder.parts and _is_wanted(was) and _is_safe(was):
            return Path(*was.parent.parts)
    return None


def _write(root: Path, base: str, target: Path, folder: Path) -> tuple[Path, list[str]]:
    """Write the files of the project that may list dependencies as they were in ``base``.

    Also returns those that cannot be written.
    """
    left: list[str] = []
    git = _git(base)
    listed = _run_git(git, root, ["ls-tree", "-r", "-z", "-l", "--full-tree", base], b"", base)
    parts = folder.parts
    wanted: list[tuple[PurePosixPath, bytes, int]] = []
    for entry in listed.split(b"\0")[:-1]:
        about, _, raw = entry.partition(b"\t")
        mode, kind, digest, length = about.split()
        path = PurePosixPath(raw.decode("utf-8", "replace"))
        if kind != b"blob" or not _is_wanted(path):
            continue
        # Those above can be lock files of a workspace.
        above = path.parent.parts == parts[: len(path.parent.parts)]
        below = path.parts[: len(parts)] == parts and len(path.parts) - len(parts) <= DEPTH + 1
        if not (above or below) or {"node_modules", ".git"} & set(path.parts):
            continue
        if mode == b"120000" or int(length) > MAX_FILE or not _is_safe(path):
            left.append(str(path))
        else:
            wanted.append((path, digest, int(length)))
    if len(wanted) > MAX_FILES:
        raise ProjectError("the project has too many files to compare")
    asked = b"".join(digest + b"\n" for _, digest, _ in wanted)
    answer = _run_git(git, root, ["cat-file", "--batch"], asked, base)
    position = 0
    for path, _, size in wanted:
        start = answer.index(b"\n", position) + 1
        file = target.joinpath(*path.parts)
        if not file.resolve().is_relative_to(target):
            raise ProjectError(f"{base} has a file outside of the project")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(answer[start : start + size])
        position = start + size + 1
    (target / ".git").mkdir(exist_ok=True)  # Where the search for lock files ends.
    found = target / folder
    found.mkdir(parents=True, exist_ok=True)
    return found, left


def _versions(
    root: Path, language: str, load: Callable[[Path], Any]
) -> tuple[dict[str, list[str] | Pick], dict[str, str]]:
    """The version of each dependency, or what picks those that are allowed.

    Also why others have none.
    """
    if language == "python":
        found, others = load_dependencies(root)
        return {canonical(d.name): _allowed(d.declared, d.allowed) for d in found}, others
    if language == "javascript":
        npm = load_js(root, with_sources=False)
        allowed = {canonical(d.name): _allowed(d.declared, _of_npm(d)) for d in npm.dependencies}
        return {**allowed}, dict(npm.skipped)
    project = load(root)
    if isinstance(project, PinnedProject):
        return {canonical(d.name): [d.version] for d in project.dependencies}, dict(project.skipped)
    if isinstance(project, TextProject):
        exact = {
            canonical(d.name): [d.constraint.text]
            for d in project.dependencies
            if isinstance(d.constraint, Exactly)
        }
        return {**exact}, dict(project.skipped)
    return {}, {}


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
    commit, is_exact = _start(root, base)
    lock, locked = read_lock(root, language)
    is_readable = language in (*WITH_RANGES, *PINNED)
    now: dict[str, Any] = {}
    others: dict[str, str] = {}
    others_before: dict[str, str] = {}
    review = Review(lock=lock, base=base)
    if is_readable:
        now, others = _versions(root, language, load)
    direct = {canonical(name) for name in now}
    with tempfile.TemporaryDirectory(prefix="depfloor-") as temporary:
        folder = _folder(root, base)
        old, left = _write(root, commit, Path(temporary).resolve(), folder)
        if not left and not any(p.is_file() for p in old.iterdir()):
            moved = _old_folder(root, commit, folder)
            if moved is not None:
                review.notes.append(f"the project was in {moved.as_posix()} before")
                old, left = _write(root, commit, Path(temporary).resolve(), moved)
        old_lock, old_locked = read_lock(old, language)
        if not is_readable and not (lock and old_lock):
            raise ProjectError(
                f"there is no lock file in both {base} and this directory, which is needed to "
                f"compare {language} projects"
            )
        if is_readable:
            try:
                review.before, others_before = _versions(old, language, load)
            except ProjectError as exc:
                if lock and old_lock:
                    others_before = others
                elif left or any(p.is_file() for p in old.iterdir()):
                    raise ProjectError(f"cannot read the project in {base}: {exc}") from exc
        if left and not review.before and not old_lock:
            raise ProjectError(f"cannot read {left[0]} in {base}: a link, too large, or misnamed")
    if lock and old_lock:
        review.before, review.after = dict(old_locked), locked
        now = dict(locked)
    elif lock:
        review.after = locked
        review.notes.append(f"{base} has no lock file, so only what declares versions is compared")
    else:
        review.after = {name: v for name, v in now.items() if isinstance(v, list)}
        if old_lock:
            name = Path(old_lock).name
            review.unclear.append((name, "it is gone, so other versions may be installed now"))
    for name, version in now.items():
        if language in WITH_RANGES and name not in direct:
            continue
        if name not in review.before:
            review.new.append(name)
        elif not _is_same(review.before[name], version):
            review.changed.add(name)
    for name, reason in others.items():
        was = others_before.get(name)
        if was is None and canonical(name) not in review.before:
            review.new.append(name)
        elif was != reason:
            review.unclear.append((name, f"it changed, but cannot be compared: {reason}"))
    if review.new:
        names = ", ".join(sorted(set(review.new)))
        review.notes.append(f"new, so there is nothing to compare: {names}")
    if left:
        review.notes.append(f"not read in {base}: {', '.join(left[:5])}")
    if not is_exact:
        review.notes.append(
            f"git does not know where this branch began, so what changed in {base} since then "
            "counts, too"
        )
    return review


def _start(root: Path, base: str) -> tuple[str, bool]:
    """Where the branch began, as what the other one got since then is no change of this one."""
    git = _git(base)
    try:
        return _run_git(git, root, ["merge-base", base, "HEAD"], b"", base).decode().strip(), True
    except ProjectError:  # Not everything was downloaded.
        commit = _run_git(git, root, ["rev-parse", "--verify", base + "^{commit}"], b"", base)
        about = _run_git(git, root, ["cat-file", "commit", "HEAD"], b"", base)
        parents = about.partition(b"\n\n")[0].splitlines()
        return base, b"parent " + commit.strip() in parents


def _is_same(before: list[str] | Pick, now: list[str] | Pick) -> bool:
    if isinstance(before, list) and isinstance(now, list):
        return set(before) == set(now)
    return before == now


def declared(root: Path, language: str) -> dict[str, list[str] | Pick]:
    """What picks the versions that a project allows."""
    return _versions(root, language, load_js)[0] if language in WITH_RANGES else {}
