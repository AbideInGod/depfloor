"""Compare what a Go module uses with newer versions of its dependencies."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .. import pinned
from ..check import Result
from ..pinned import PinnedReleases
from ..upgrade import Upgrade
from ..usage import Usage
from .project import GoProject
from .registry import GoRegistry
from .usage import find_usages, read_file


def check(
    project: GoProject, registry: GoRegistry, locate: bool = True, upgrade: Upgrade | None = None
) -> Result:
    registry.excluded = project.excluded
    registry.sums = project.sums
    files, unparsed = [], []
    for path in project.sources:
        try:
            files.append(read_file(path))
        except (OSError, RecursionError, MemoryError) as exc:
            unparsed.append((path, str(exc)))
    # An import comes from the module with the longest name that fits.
    known = {project.module, *(d.name for d in project.dependencies)}
    owners: dict[str, str] = {}
    for path_ in {item.path for file in files for item in file.imports}:
        candidate = path_
        while candidate and candidate not in known:
            candidate = candidate.rpartition("/")[0]
        if candidate:
            owners[path_] = candidate
    used = set(owners.values()) - {project.module}

    def read(newer: list[PinnedReleases[Any, Any]], result: Result) -> Iterator[Usage]:
        result.unparsed += unparsed
        by_name = {releases.name: releases.current for releases in newer}

        def called(path: str) -> str | None:
            module = by_name.get(owners.get(path, ""))
            return module.called(path) if module else None

        for file in files:
            yield from find_usages(file, called)

    return pinned.check(project, registry, read, locate, used.__contains__, upgrade)
