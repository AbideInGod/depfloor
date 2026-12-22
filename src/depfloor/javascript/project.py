"""Read package.json and find the source files."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..files import read_inside
from ..metadata import ProjectError, local
from ..project import NOT_SOURCE, excluded
from .package import SCRIPTS, TYPES
from .semver import Range

SECTIONS = ("dependencies", "peerDependencies", "optionalDependencies")
NOT_JS_SOURCE = NOT_SOURCE | {
    "__tests__", "__mocks__", "__fixtures__", "fixtures", "e2e", "cypress", "coverage",
    "bower_components", "vendor", "out", "storybook", "stories",
}  # fmt: skip
NOT_SOURCE_PARTS = {"test", "spec", "stories", "story", "config", "min", "bench", "test-d"}


@dataclass
class JsDependency:
    name: str
    ranges: list[Range]

    @property
    def has_floor(self) -> bool:
        return all(r.has_floor for r in self.ranges)

    @property
    def declared(self) -> str:
        return " or ".join(dict.fromkeys(r.text for r in self.ranges))


class WorkspaceError(ProjectError):
    """The packages below it are the projects."""


@dataclass
class JsProject:
    root: Path
    name: str
    dependencies: list[JsDependency]
    sources: list[Path]
    ignore: set[str] = field(default_factory=set)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    manifest: dict[str, Any] = field(default_factory=dict)


def _strings(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ProjectError(f"{where} in package.json must be a list of strings")
    return value


def read_manifest(root: Path) -> dict[str, Any]:
    path = root / "package.json"
    try:
        content = json.loads(read_inside(root, path.name).decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ProjectError(f"cannot read {path}: {exc}") from exc
    if not isinstance(content, dict):
        raise ProjectError(f"{path} must contain an object")
    return content


def load_project(root: Path, with_sources: bool = True) -> JsProject:
    manifest = read_manifest(root)
    config = manifest.get("depfloor", {})
    if not isinstance(config, dict) or set(config) - {"ignore", "source", "exclude"}:
        raise ProjectError('"depfloor" in package.json may have "ignore", "source" and "exclude"')
    ignore, source, exclude = (
        _strings(config.get(key, []), f'"depfloor.{key}"')
        for key in ("ignore", "source", "exclude")
    )
    dependencies: dict[str, JsDependency] = {}
    skipped = []
    for section in SECTIONS:
        entries = manifest.get(section, {})
        if not isinstance(entries, dict):
            raise ProjectError(f'"{section}" in package.json must be an object')
        for name, declared in entries.items():
            try:
                parsed = Range.parse(str(declared))
            except ValueError:
                skipped.append((name, f"{declared} is not a range of versions"))
                continue
            dependencies.setdefault(name, JsDependency(name, [])).ranges.append(parsed)
    if not dependencies and not skipped and manifest.get("workspaces"):
        raise WorkspaceError("this is a workspace; run depfloor in the directory of each package")
    found = find_sources(root, source, exclude) if with_sources else []
    sources, links = without_links(root, found)
    skipped += links
    return JsProject(
        root=root,
        name=str(manifest.get("name") or root.name),
        dependencies=list(dependencies.values()),
        sources=sources,
        ignore=set(ignore),
        skipped=skipped,
        manifest=manifest,
    )


def is_inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def without_links(root: Path, files: list[Path]) -> tuple[list[Path], list[tuple[str, str]]]:
    """The files without links that lead out of the project, and what to say about those."""
    outside = {f for f in files if f.is_symlink() and not is_inside(f, root)}
    reason = "is a link to a file outside of the project"
    return [f for f in files if f not in outside], [
        (f.relative_to(root).as_posix(), reason) for f in sorted(outside)
    ]


def _is_source(name: str) -> bool:
    if not name.endswith(SCRIPTS) or name.endswith(TYPES):
        return False
    return not NOT_SOURCE_PARTS & set(name.lower().split(".")[1:-1])


def find_sources(root: Path, configured: list[str], exclude: list[str]) -> list[Path]:
    bases = [root / local(c) for c in configured]
    for base in bases:
        if not base.exists():
            raise ProjectError(f"depfloor.source path does not exist: {base}")
    if not bases:
        bases = [root / "src"] if (root / "src").is_dir() else [root]
    for base in bases:
        if not is_inside(base, root):
            raise ProjectError(f"the path of the source code is outside of the project: {base}")
    files = {base for base in bases if base.is_file()}
    for base in bases:
        for folder, folders, names in os.walk(base):
            here = Path(folder)
            if here != base and "package.json" in names and here != root:
                folders.clear()  # A package of its own, in a workspace.
                continue
            folders[:] = [
                f for f in folders if f.lower() not in NOT_JS_SOURCE and not f.startswith(".")
            ]
            files.update(here / name for name in names if _is_source(name))
    return sorted(f for f in files if not excluded(_shown(f, root), exclude))


def _shown(file: Path, root: Path) -> str:
    return (file.relative_to(root) if file.is_relative_to(root) else file).as_posix()
