"""Read Cargo.toml and find the source files."""

from __future__ import annotations

import os
import tomllib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..files import read_inside
from ..javascript.project import is_inside, without_links
from ..javascript.semver import Range
from ..metadata import ProjectError, is_remote, local, strings, table
from ..project import excluded
from .registry import parse_requirement

NOT_SOURCE = {"tests", "test", "benches", "examples", "target", "fuzz"}
NOT_SOURCE_FILES = {"tests.rs", "test.rs", "build.rs"}


@dataclass
class RustDependency:
    name: str  # in the code
    package: str
    ranges: list[Range]
    label: str  # in reports

    @property
    def has_floor(self) -> bool:
        return all(r.has_floor for r in self.ranges)

    @property
    def declared(self) -> str:
        return " or ".join(dict.fromkeys(r.text for r in self.ranges))


@dataclass
class RustProject:
    root: Path
    dependencies: list[RustDependency]
    sources: list[Path]
    ignore: set[str] = field(default_factory=set)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def read_cargo(root: Path) -> dict[str, Any]:
    path = root / "Cargo.toml"
    try:
        return tomllib.loads(read_inside(root, path.name).decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ProjectError(f"cannot read {path}: {exc}") from exc


def entries(manifest: dict[str, Any]) -> Iterator[tuple[str, Any]]:
    """The name and value of each dependency that the crate itself needs."""
    targets = table(manifest, "target")
    for owner in (manifest, *(t for t in targets.values() if isinstance(t, dict))):
        yield from table(owner, "dependencies").items()


def labels(manifest: dict[str, Any]) -> dict[str, str]:
    """How to call each dependency: the package, unless several names stand for it."""
    packages = {
        name: str(value.get("package", name)) if isinstance(value, dict) else name
        for name, value in entries(manifest)
    }
    shared = Counter(packages.values())
    return {n: p if shared[p] == 1 else f"{p} (as {n})" for n, p in packages.items()}


def _workspace(root: Path) -> dict[str, Any]:
    """The dependencies that members of the workspace can inherit."""
    for folder in (root, *root.parents):
        if (folder / "Cargo.toml").is_file():
            manifest = read_cargo(folder)
            if "workspace" in manifest:
                return table(manifest, "workspace", "dependencies")
    return {}


def load_project(root: Path) -> RustProject:
    manifest = read_cargo(root)
    if "package" not in manifest:
        raise ProjectError("this is a workspace; run depfloor in the directory of each crate")
    config = table(manifest, "package", "metadata", "depfloor")
    if set(config) - {"ignore", "source", "exclude"}:
        raise ProjectError('package.metadata.depfloor may have "ignore", "source" and "exclude"')
    ignore, source, exclude = (
        strings(config.get(key, []), f"depfloor.{key}") for key in ("ignore", "source", "exclude")
    )
    found: dict[str, RustDependency] = {}
    called = labels(manifest)
    skipped = []
    inherited: dict[str, Any] | None = None
    for name, value in entries(manifest):
        details = value if isinstance(value, dict) else {"version": value}
        if details.get("workspace"):
            inherited = _workspace(root) if inherited is None else inherited
            shared = inherited.get(name, {})
            details = shared if isinstance(shared, dict) else {"version": shared}
        version = details.get("version")
        if not isinstance(version, str) or "registry" in details:
            skipped.append((name, "does not come from crates.io, or has no version"))
            continue
        try:
            parsed = parse_requirement(version)
        except ValueError:
            skipped.append((name, f"{version} is not a range of versions"))
            continue
        local = name.replace("-", "_")
        package = str(details.get("package", name))
        known = found.setdefault(local, RustDependency(local, package, [], called[name]))
        if known.package == package:
            known.ranges.append(parsed)
        else:
            skipped.append((name, "stands for different packages on different platforms"))
    ambiguous = {name.replace("-", "_") for name, why in skipped if why.startswith("stands")}
    for name in ambiguous:
        del found[name]
    files = _sources(root, source or _targets(root, manifest), exclude)
    sources, links = without_links(root, files)
    skipped += links
    return RustProject(
        root,
        list(found.values()),
        sources,
        set(ignore),
        skipped,
    )


def _targets(root: Path, manifest: dict[str, Any]) -> list[str]:
    """``src``, and the directories of a library and programs that are elsewhere."""
    programs = manifest.get("bin", [])
    targets = [table(manifest, "lib"), *(programs if isinstance(programs, list) else [])]
    found = {"src"}
    for target in targets:
        path = target.get("path") if isinstance(target, dict) else None
        if not isinstance(path, str) or is_remote(path):
            continue
        if is_inside(root / path, root):
            found.add(Path(path).parent.as_posix())
    return sorted(f for f in found if (root / f).is_dir())


def _sources(root: Path, configured: list[str], exclude: list[str]) -> list[Path]:
    bases = [root / local(c) for c in configured]
    for base in bases:
        if not base.exists():
            raise ProjectError(f"depfloor.source path does not exist: {base}")
        if not is_inside(base, root):
            raise ProjectError(f"the path of the source code is outside of the project: {base}")
    files = {base for base in bases if base.is_file()}
    for base in bases:
        for folder, folders, names in os.walk(base):
            if "Cargo.toml" in names and Path(folder) not in (root, base):
                folders.clear()  # A crate of its own.
                continue
            folders[:] = [f for f in folders if f not in NOT_SOURCE and not f.startswith(".")]
            files.update(
                Path(folder) / n for n in names if n.endswith(".rs") and n not in NOT_SOURCE_FILES
            )
    return sorted(
        f
        for f in files
        if not excluded((f.relative_to(root) if f.is_relative_to(root) else f).as_posix(), exclude)
    )
