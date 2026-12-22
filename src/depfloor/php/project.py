"""Read composer.json and find the source files."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..files import read_inside
from ..javascript.project import is_inside, without_links
from ..metadata import ProjectError, local
from ..project import NOT_SOURCE, excluded
from .package import Autoload
from .registry import NOTHING_TO_CHECK, Release
from .version import Constraint, PhpVersion

# Folders such as Tools and Cache are namespaces, so only leave out what is never loaded.
NOT_LOADED = {"vendor", "node_modules", "tests", "test", "fixtures", "stubs"}
NOT_PHP_SOURCE = NOT_SOURCE | NOT_LOADED | {"var", "cache"}


@dataclass
class PhpDependency:
    name: str
    constraint: Constraint
    php: str = ""  # the versions of PHP that the project runs on
    conflict: Constraint | None = None  # what the project refuses

    def filter(self, releases: dict[PhpVersion, Release]) -> list[PhpVersion]:
        """The versions that Composer could install."""
        return sorted(
            version
            for version, release in releases.items()
            if self.constraint.allows(version)
            and release.runs_on(self.php)
            and not (self.conflict and self.conflict.matches(version))
        )

    @property
    def has_floor(self) -> bool:
        return self.constraint.has_floor

    @property
    def declared(self) -> str:
        return self.constraint.text


@dataclass
class PhpProject:
    root: Path
    dependencies: list[PhpDependency]
    sources: list[Path]
    ignore: set[str] = field(default_factory=set)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    unused: list[str] = field(default_factory=list)  # nothing to check in them


def read_manifest(root: Path) -> dict[str, Any]:
    path = root / "composer.json"
    try:
        content = json.loads(read_inside(root, path.name).decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ProjectError(f"cannot read {path}: {exc}") from exc
    if not isinstance(content, dict):
        raise ProjectError(f"{path} must contain an object")
    return content


def requirements(manifest: dict[str, Any]) -> dict[str, str]:
    """The packages that are required, without PHP itself and its extensions."""
    found = manifest.get("require") or {}
    if not isinstance(found, dict):
        raise ProjectError('"require" in composer.json must be an object')
    return {name: str(declared) for name, declared in found.items() if "/" in name}


def load_project(root: Path) -> PhpProject:
    manifest = read_manifest(root)
    extra = manifest.get("extra")
    config = extra.get("depfloor", {}) if isinstance(extra, dict) else {}
    if not isinstance(config, dict) or set(config) - {"ignore", "source", "exclude"}:
        raise ProjectError('"extra.depfloor" in composer.json may have ignore, source and exclude')
    for key, value in config.items():
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ProjectError(f'"extra.depfloor.{key}" in composer.json must be a list of strings')
    dependencies, skipped, unused = [], [], []
    for name, declared in requirements(manifest).items():
        if NOTHING_TO_CHECK.search(name):
            unused.append(name)
            continue
        try:
            constraint = Constraint.parse(declared)
        except ValueError:
            skipped.append((name, f"{declared} is not a range of versions"))
            continue
        php = str(manifest["require"].get("php") or "")
        dependencies.append(PhpDependency(name.lower(), constraint, php, _conflict(manifest, name)))
    source, exclude = config.get("source", []), config.get("exclude", [])
    sources, links = without_links(root, find_sources(root, manifest, source, exclude))
    skipped += links
    return PhpProject(
        root=root,
        dependencies=dependencies,
        sources=sources,
        ignore=set(config.get("ignore", [])),
        skipped=skipped,
        unused=unused,
    )


def _conflict(manifest: dict[str, Any], name: str) -> Constraint | None:
    declared = manifest.get("conflict")
    for key, versions in declared.items() if isinstance(declared, dict) else ():
        if key.lower() == name.lower():
            try:
                return Constraint.parse(str(versions))
            except ValueError:
                return None
    return None


def find_sources(
    root: Path, manifest: dict[str, Any], configured: list[str], exclude: list[str]
) -> list[Path]:
    bases = [root / local(c) for c in configured]
    for base in bases:
        if not base.exists():
            raise ProjectError(f"extra.depfloor.source path does not exist: {base}")
        if not is_inside(base, root):
            raise ProjectError(f"extra.depfloor.source path is outside of the project: {base}")
    left_out = NOT_LOADED
    if not bases:
        autoload = Autoload.read(manifest.get("autoload"))
        folders = [folder for _, folder in (*autoload.psr4, *autoload.psr0)]
        listed = {root / path for path in (*folders, *autoload.classmap, *autoload.files)}
        bases = sorted(b for b in listed if b.exists() and is_inside(b, root))
    if not bases:
        bases, left_out = [root], NOT_PHP_SOURCE
    files = {base for base in bases if base.is_file()}
    for base in bases:
        for folder, folders, names in os.walk(base):
            here = Path(folder)
            if here not in (base, root) and "composer.json" in names:
                folders.clear()  # A package of its own.
                continue
            folders[:] = [f for f in folders if f.lower() not in left_out and not f.startswith(".")]
            files.update(here / name for name in names if name.endswith(".php"))
    return sorted(f for f in files if not excluded(_shown(f, root), exclude))


def _shown(file: Path, root: Path) -> str:
    return (file.relative_to(root) if file.is_relative_to(root) else file).as_posix()
