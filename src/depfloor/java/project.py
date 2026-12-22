"""Find the dependencies and the source files of a Maven or Gradle project."""

from __future__ import annotations

import os
import re
from pathlib import Path

from ..index import PackageIndexError
from ..metadata import ProjectError, local
from ..pinned import PinnedDependency, PinnedProject
from ..project import excluded
from .gradle import Gradle, find_build
from .pom import UNCLEAR as UNKNOWN_VERSION
from .pom import Coordinates, Managed, Required, UnreachableError
from .registry import NOT_NEEDED, MavenRegistry, as_coordinates

SETTINGS = ("ignore", "source", "exclude")
NO_VERSION = ""  # The reason follows later.
UNCLEAR = "its version cannot be told without running the build"
OWN = "belongs to this project"
SOURCES = (".java", ".kt")
# Parts of Kotlin projects that run elsewhere, and so do not use jar files.
NOT_JAVA = re.compile(
    r"(?:js|wasm|web|native|apple|ios|macos|tvos|watchos|linux|mingw)\w*Main", re.IGNORECASE
)
TESTS = re.compile(r"test|benchmark|example|jmh", re.IGNORECASE)


def load_project(root: Path, registry: MavenRegistry | None = None) -> PinnedProject:
    """``registry`` is asked for the parents and BOMs that are not in the project."""
    registry = registry or MavenRegistry()
    if (root / "pom.xml").is_file():
        return _maven(root, registry)
    if find_build(root):
        return _gradle(root, registry)
    raise ProjectError(f"there is no pom.xml or build.gradle in {root}")


def _maven(root: Path, registry: MavenRegistry) -> PinnedProject:
    try:
        pom = registry.poms.local(root / "pom.xml")
    except (OSError, ValueError, PackageIndexError) as exc:
        raise ProjectError(f"cannot read {root / 'pom.xml'}: {exc}") from exc
    settings = _settings(
        {k: pom.fill(v) for k, v in pom.properties.items() if k.startswith("depfloor.")}
    )
    folder = pom.fill(pom.node.value("build", "sourceDirectory"))
    folder = re.sub(r"^\$\{(?:project\.)?basedir\}[\\/]", "", folder)
    found = _project(root, pom.dependencies, settings, [folder] if folder else [], {})
    _give_reason(found, registry, pom.broken)
    if not found.sources and pom.node.all("modules"):
        raise ProjectError("this only has modules; run depfloor in the directory of each module")
    own = pom.coordinates
    siblings = {
        d.name
        for d in found.dependencies
        if d.version == own.version and d.name.startswith(own.group + ":")
    }
    found.dependencies = [d for d in found.dependencies if d.name not in siblings]
    found.skipped += [(name, OWN) for name in sorted(siblings)]
    return found


def _give_reason(found: PinnedProject, registry: MavenRegistry, broken: ValueError | None) -> None:
    """If the registry did not answer, that is why versions are not clear."""
    if isinstance(broken, UnreachableError):
        for name, reason in found.skipped:
            if reason == NO_VERSION:
                registry.unreachable[name] = str(broken)
                found.dependencies.append(PinnedDependency(name, UNKNOWN_VERSION))
    found.skipped = [
        (name, UNCLEAR if reason == NO_VERSION else reason)
        for name, reason in found.skipped
        if name not in registry.unreachable
    ]


def _gradle(root: Path, registry: MavenRegistry) -> PinnedProject:
    gradle = Gradle(root)
    managed: Managed = {}
    broken = None if gradle.knows_platforms else ValueError(UNCLEAR)
    for bom in gradle.platforms:
        try:
            pom = registry.poms.remote(Coordinates(bom.group, bom.artifact, bom.version))
        except ValueError as exc:
            broken = exc if broken is None or isinstance(exc, UnreachableError) else broken
            continue
        broken = broken or pom.broken
        for key, (version, scope) in pom.managed.items():
            if managed.setdefault(key, (version, scope))[0] != version:
                managed[key] = (UNKNOWN_VERSION, scope)
    if broken:
        managed = {}  # The one that is missing could have newer versions.
    boms = {(b.group, b.artifact) for b in gradle.platforms}
    dependencies = [d for d in gradle.dependencies if (d.group, d.artifact) not in boms]
    found = _project(root, dependencies, _settings(gradle.properties), [], managed)
    _give_reason(found, registry, broken)
    found.skipped += [(name, UNCLEAR) for name in gradle.unclear]
    if not found.dependencies and not found.skipped:
        # They can also be in the build file of a directory above.
        found.skipped.append(("the build file", "it names no dependencies with versions"))
    return found


def _settings(properties: dict[str, str]) -> dict[str, list[str]]:
    """``depfloor.ignore`` and others, from the properties of the project."""
    found: dict[str, list[str]] = {key: [] for key in SETTINGS}
    for name, value in properties.items():
        prefix, _, key = name.partition(".")
        if prefix == "depfloor":
            if key not in SETTINGS:
                raise ProjectError(f"unknown property {name}; there are {', '.join(SETTINGS)}")
            found[key] = [part.strip() for part in value.split(",") if part.strip()]
    return found


def _project(
    root: Path,
    declared: list[Required],
    settings: dict[str, list[str]],
    folders: list[str],
    managed: Managed,
) -> PinnedProject:
    dependencies: dict[str, PinnedDependency] = {}
    skipped = []
    for item in declared:
        if item.scope in NOT_NEEDED:
            continue
        version = item.version
        if not version:
            version = managed.get(
                (item.group, item.artifact, item.type, item.classifier), ("", "")
            )[0]
        if item.type != "jar" or item.classifier:
            skipped.append((item.name, "is not an ordinary jar file"))
        elif version in ("", UNKNOWN_VERSION):
            skipped.append((item.name, NO_VERSION))
        elif re.search(r"[$?]", item.name + version):
            skipped.append((item.name, UNCLEAR))
        elif as_coordinates(item) is None and re.search(r"[\[(,+]|latest", version):
            skipped.append((item.name, f"{version} is not one version"))
        else:
            version = version.strip("[]").removesuffix("!!")
            dependencies.setdefault(item.name, PinnedDependency(item.name, version))
    return PinnedProject(
        root,
        list(dependencies.values()),
        find_sources(root, settings["source"], folders, settings["exclude"]),
        set(settings["ignore"]),
        sorted(set(skipped)),
    )


def find_sources(
    root: Path, configured: list[str], declared: list[str], exclude: list[str]
) -> list[Path]:
    inside = root.resolve()

    def is_inside(path: Path) -> bool:
        return path.resolve().is_relative_to(inside)

    for path in configured:
        if not is_inside(root / local(path)):
            raise ProjectError(f"depfloor.source path is outside of the project: {path}")
        if not (root / path).exists():
            raise ProjectError(f"depfloor.source path does not exist: {path}")
    bases = [root / path for path in configured]
    if not bases:
        bases = [root / local(path) for path in declared]
        bases = [base for base in bases if is_inside(base) and base.is_dir()]
    if not bases:
        # src/main/java, and what variants of Android apps have besides.
        bases = sorted(
            path
            for language in ("java", "kotlin")
            for path in root.glob(f"src/*/{language}")
            if not TESTS.search(path.parent.name) and not NOT_JAVA.fullmatch(path.parent.name)
        )
    if not bases and (root / "src").is_dir():
        bases = [root / "src"]
    bases = [base for base in bases if is_inside(base)]
    files = {base for base in bases if base.is_file()}
    for base in bases:
        for folder, folders, names in os.walk(base):
            if Path(folder) == root / "src":
                folders[:] = [f for f in folders if not TESTS.search(f)]
            # Links to directories are not followed, except for those of this kind.
            folders[:] = [
                f for f in folders if not f.startswith(".") and not Path(folder, f).is_junction()
            ]
            files.update(Path(folder) / name for name in names if name.endswith(SOURCES))
    return sorted(
        f
        for f in files
        if (not f.is_symlink() or is_inside(f))
        and not excluded((f.relative_to(root) if f.is_relative_to(root) else f).as_posix(), exclude)
    )
