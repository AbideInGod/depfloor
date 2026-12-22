"""Read pubspec.yaml and find the source files."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from ..files import read_inside
from ..javascript.project import is_inside, without_links
from ..metadata import ProjectError, local
from ..project import excluded
from .pubspec import Hosted, Node, PubspecError, dependency, read_pubspec
from .version import Constraint

SOURCES = ("lib", "bin")


@dataclass
class DartDependency:
    name: str
    constraint: Constraint

    @property
    def declared(self) -> str:
        return self.constraint.text


@dataclass
class DartProject:
    root: Path
    name: str
    dependencies: list[DartDependency]
    sources: list[Path]
    sdk: Constraint | None = None  # the versions of Dart that it is for
    ignore: set[str] = field(default_factory=set)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def load_project(root: Path) -> DartProject:
    path = root / "pubspec.yaml"
    try:
        pubspec = read_pubspec(read_inside(root, path.name).decode("utf-8-sig"))
    except (OSError, PubspecError) as exc:
        raise ProjectError(f"cannot read {path}: {exc}") from exc
    except ValueError as exc:
        raise ProjectError(f"cannot read {path}: it is not UTF-8") from exc
    name = pubspec["name"].scalar if "name" in pubspec else None
    if not name:
        raise ProjectError(f"cannot read {path}: it has no name")
    config = pubspec.get("depfloor", Node()).mapping
    if config is None or set(config) - {"ignore", "source", "exclude"}:
        raise ProjectError('depfloor in pubspec.yaml may have "ignore", "source" and "exclude"')
    ignore, source, exclude = (_strings(config, k) for k in ("ignore", "source", "exclude"))
    declared = pubspec.get("dependencies", Node()).mapping
    if declared is None:
        raise ProjectError(f"cannot read {path}: its dependencies are not understood")
    found, skipped = [], []
    for package, node in declared.items():
        hosted = dependency(package, node)
        if not isinstance(hosted, Hosted):
            skipped.append((package, hosted))
            continue
        try:
            found.append(DartDependency(package, Constraint.parse(hosted.constraint)))
        except ValueError:
            skipped.append((package, "is declared with something that is not a range of versions"))
    sources, links = without_links(root, _sources(root, source, exclude))
    return DartProject(root, name, found, sources, _sdk(pubspec), set(ignore), skipped + links)


def _strings(config: dict[str, Node], key: str) -> list[str]:
    found = config[key].items if key in config else []
    if found is None:
        raise ProjectError(f"depfloor.{key} in pubspec.yaml must be a list of strings")
    return found


def _sdk(pubspec: dict[str, Node]) -> Constraint | None:
    environment = pubspec.get("environment", Node()).mapping or {}
    try:
        return Constraint.parse(environment.get("sdk", Node()).scalar or "")
    except ValueError:
        return None


def _sources(root: Path, configured: list[str], exclude: list[str]) -> list[Path]:
    bases = [root / local(c) for c in configured]
    for base in bases:
        if not base.exists():
            raise ProjectError(f"depfloor.source path does not exist: {base}")
    bases = bases or [root / name for name in SOURCES if (root / name).is_dir()]
    for base in bases:
        if not is_inside(base, root):
            raise ProjectError(f"the path of the source code is outside of the project: {base}")
    files = {base for base in bases if base.is_file()}
    for base in bases:
        for folder, folders, names in os.walk(base):
            if "pubspec.yaml" in names and Path(folder) not in (root, base):
                folders.clear()  # A package of its own.
                continue
            folders[:] = [f for f in folders if not f.startswith(".")]
            files.update(Path(folder) / n for n in names if n.endswith(".dart"))
    return sorted(
        f
        for f in files
        if not excluded((f.relative_to(root) if f.is_relative_to(root) else f).as_posix(), exclude)
    )
