"""Compare what a Java project imports with the newest releases of the same major version."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ..check import Result
from ..pinned import PinnedProject, PinnedReleases
from ..pinned import check as check_pinned
from ..upgrade import Upgrade
from ..usage import Usage
from . import kotlin
from .pom import Coordinates
from .project import OWN
from .registry import MavenRegistry
from .usage import read_file


def check(
    project: PinnedProject,
    registry: MavenRegistry,
    locate: bool = True,
    upgrade: Upgrade | None = None,
) -> Result:
    for dependency in project.dependencies:
        group, _, artifact = dependency.name.partition(":")
        registry.direct.append(Coordinates(group, artifact, dependency.version))
    for name, reason in project.skipped:
        group, _, artifact = name.partition(":")
        if artifact and reason != OWN:
            registry.unclear.append(Coordinates(group, artifact, ""))

    def read(newer: list[PinnedReleases[Any, Any]], result: Result) -> Iterable[Usage]:
        found = []
        for path in project.sources if newer else []:
            try:
                found += (kotlin.read_file if path.suffix == ".kt" else read_file)(path)
            except (OSError, RecursionError, MemoryError) as exc:
                result.unparsed.append((path, str(exc)))
        return found

    return check_pinned(project, registry, read, locate, upgrade=upgrade)
