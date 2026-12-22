"""Find the newest version of each dependency that still has everything the code uses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .api import ArchiveError, State
from .check import Finding, Releases, Result
from .index import PackageIndexError
from .usage import Usage

MAX_TRIED = 12

Used = list[tuple[Any, list[Usage]]]


@dataclass
class Safe:
    package: str
    current: Any
    newest: Any
    version: Any  # the newest one that breaks nothing, which may be the current one
    broken: Any | None = None  # the first version that does
    findings: list[Finding] = field(default_factory=list)
    unsure: int = 0  # names that may or may not be in the newest


def used(result: Result, releases: Releases) -> Used:
    """What the code uses of the version in use, without what is ignored."""
    current, newest = (releases.package(releases.versions[i]) for i in (0, -1))
    found = {str(f.symbol) for f in result.findings if f.package == releases.name}
    kept: Used = []
    for symbol, usages in result.symbols.items():
        guarded = {u.path for u in usages if u.guarded}
        places = [u for u in usages if u.path not in guarded]
        if not places or not releases.may_have(symbol):
            continue
        if current.state(symbol) is not State.EXISTS:
            continue
        # What the newest lacks without a finding is ignored, or part of something else.
        if newest.state(symbol) is not State.MISSING or str(symbol) in found:
            kept.append((symbol, places))
    return kept


def lacking(releases: Releases, version: Any, names: Used) -> Used:
    """Those that a version does not have. Raises an error if it cannot be read."""
    package = releases.package(version)
    return [(s, places) for s, places in names if package.state(s) is State.MISSING]


def find(result: Result) -> list[Safe]:
    answers = []
    for name, current, newest in result.checked:
        findings = [f for f in result.findings if f.package == name]
        unsure = sum(package == name for package, _ in result.unsure)
        releases = result.releases.get(name)
        if not findings or releases is None:
            answers.append(Safe(name, current, newest, newest, unsure=unsure))
            continue
        names = used(result, releases)
        ends = [f.boundary or f.broken for f in findings]
        broken = min(ends)
        found = current
        tried = 0
        for version in reversed([v for v in releases.versions if current < v < broken]):
            tried += 1
            if tried > MAX_TRIED:
                break
            try:
                if not lacking(releases, version, names):
                    found = version
                    break
            except (PackageIndexError, ArchiveError):
                continue
        first = [f for f in findings if (f.boundary or f.broken) == broken]
        answers.append(Safe(name, current, newest, found, broken, first, unsure))
    return answers
