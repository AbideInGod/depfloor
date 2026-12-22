"""Compare the versions in use with newer ones, instead of the ends of each range."""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

from .files import read_inside
from .metadata import ProjectError
from .php.version import STABLE

MAX_LOCK = 64 * 1024 * 1024
MAX_PARENTS = 6  # directories above the project that may have its lock file
TOML_LOCKS = ("uv.lock", "poetry.lock", "pdm.lock", "Cargo.lock")
REQUEST = re.compile(r"(@?[^@=\s]+)(?:(?:@|==)([^@=\s]+))?")


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def is_stable(version: Any) -> bool:
    if isinstance(version, Version):
        return not version.is_prerelease
    if hasattr(version, "stability"):  # PHP
        return bool(version.stability >= STABLE)
    if hasattr(version, "is_stable"):
        return bool(version.is_stable)
    return not getattr(version, "prerelease", None)


def _plain(version: Any) -> str:
    return str(version).lower().lstrip("v")


@dataclass
class Upgrade:
    """What to compare: all dependencies, or those named, each with a version or None."""

    targets: dict[str, str | None] = field(default_factory=dict)
    locked: dict[str, list[str]] = field(default_factory=dict)
    lock: str = ""  # the name of the lock file

    @classmethod
    def parse(cls, requests: Iterable[str]) -> Upgrade:
        targets: dict[str, str | None] = {}
        for text in requests:
            match = REQUEST.fullmatch(text)
            if not match:
                raise ProjectError(f"cannot read {text!r}; write NAME or NAME@VERSION")
            targets[canonical(match[1])] = match[2]
        return cls(targets)

    def wants(self, name: str) -> bool:
        return not self.targets or canonical(name) in self.targets

    def require(self, known: Iterable[str]) -> None:
        """Do not take a name that the project does not have for a pass."""
        names = {canonical(name) for name in known}
        if absent := [name for name in self.targets if name not in names]:
            raise ProjectError(f"not a dependency of this project: {', '.join(absent)}")

    def choose(self, name: str, allowed: Sequence[Any], known: Iterable[Any]) -> list[Any]:
        """The version in use, the target, and what is in between, sorted.

        Raises ``ValueError`` with the reason if one of them is not known.
        """
        every = sorted(known)
        current = self._current(name, allowed)
        if current is None:
            raise ValueError("no matching release")
        if not self.wants(name):
            return [current]
        target = self._target(name, every)
        if target is None or target <= current:
            return [current]
        between = [v for v in every if current < v < target and is_stable(v)]
        return [current, *between, target]

    def _current(self, name: str, allowed: Sequence[Any]) -> Any | None:
        locked = {_normal(text) for text in self.locked.get(canonical(name), ())}
        used = [v for v in allowed if _normal(_plain(v)) in locked]
        return (used or list(allowed) or [None])[-1]

    def _target(self, name: str, every: list[Any]) -> Any | None:
        wanted = self.targets.get(canonical(name))
        if wanted is None:
            return next((v for v in reversed(every) if is_stable(v)), None)
        # 19 means the newest 19.x, but 19.0.0 only itself.
        plain = wanted.lower().lstrip("v").rstrip(".")
        for version in every:
            same = _normal(_plain(version)) == _normal(plain)
            if "." in plain and (_plain(version) == plain or (same and plain.count(".") > 1)):
                return version
        start = plain + "."
        series = [v for v in every if _plain(v).startswith(start)]
        stable = [v for v in series if is_stable(v)]
        if not series:
            raise ValueError(f"there is no release {wanted}")
        return (stable or series)[-1]


def _normal(text: str) -> str:
    """The same for 2.0 and v2.0.0."""
    try:
        found = Version(text)
    except InvalidVersion:
        return text.lower().lstrip("v")
    zeros = re.compile(r"(?:\.0)+$")
    return zeros.sub("", found.base_version) + str(found.public)[len(found.base_version) :]


def read_lock(root: Path) -> tuple[str, dict[str, list[str]]]:
    """The versions in the project's lock file, which may be that of a workspace above it."""
    for folder in [root, *root.parents][: MAX_PARENTS + 1]:
        for name in (*TOML_LOCKS, "package-lock.json", "npm-shrinkwrap.json", "composer.lock"):
            if not (folder / name).is_file():
                continue
            data = read_inside(folder, name, MAX_LOCK)
            try:
                text = data.decode("utf-8")
                content = tomllib.loads(text) if name in TOML_LOCKS else json.loads(text)
            except (ValueError, RecursionError) as exc:
                raise ProjectError(f"{name} cannot be read") from exc
            return name, _locked(name, content)
        if (folder / ".git").exists():
            break
    return "", {}


def _locked(name: str, content: Any) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}

    def add(package: Any, version: Any) -> None:
        if isinstance(package, str) and isinstance(version, str):
            found.setdefault(canonical(package), []).append(version)

    if not isinstance(content, dict):
        return found
    if name in TOML_LOCKS:
        entries = content.get("package")
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict):
                add(entry.get("name"), entry.get("version"))
        return found
    if name == "composer.lock":
        for part in ("packages", "packages-dev"):
            entries = content.get(part)
            for entry in entries if isinstance(entries, list) else []:
                if isinstance(entry, dict):
                    add(entry.get("name"), entry.get("version"))
        return found
    packages = content.get("packages")
    if isinstance(packages, dict):
        for path, entry in packages.items():
            # What is directly in node_modules, not the copies for other packages.
            folder, separator, package = path.rpartition("node_modules/")
            if separator and "node_modules/" not in folder and isinstance(entry, dict):
                add(package, entry.get("version"))
        return found
    old = content.get("dependencies")
    for package, entry in old.items() if isinstance(old, dict) else ():
        if isinstance(entry, dict):
            add(package, entry.get("version"))
    return found
