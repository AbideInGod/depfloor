"""Compare the oldest versions that a project allows with a rule about their age.

Such as: what a library requires must have been out for at least 12 months, so that others
need not have the newest of everything.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from packaging.utils import canonicalize_name

from .index import DEFAULT_INDEX, MAX_INDEX, Index, PackageIndexError, get
from .javascript.project import load_project as load_js
from .javascript.registry import DEFAULT_REGISTRY, NAME, Registry
from .javascript.semver import SemVer
from .metadata import ProjectError, read_pyproject, table
from .project import load_project
from .upgrade import is_stable

LANGUAGES = ("python", "javascript")
DEFAULT_MONTHS = 12
MAX_MONTHS = 1200


@dataclass
class Entry:
    package: str
    declared: str
    floor: Any  # the oldest version that is allowed
    released: date  # when the first version of its series came out, such as 2.1.0 for 2.1.4
    newest: Any | None  # the newest series that the rule allows, by its first version
    newest_date: date | None

    @property
    def is_too_new(self) -> bool:
        return self.newest is None or _series(self.floor) > _series(self.newest)


@dataclass
class Report:
    months: int
    since: date
    entries: list[Entry]
    skipped: list[tuple[str, str]]
    failed: list[tuple[str, str]]


def _series(version: Any) -> tuple[int, ...]:
    if isinstance(version, SemVer):
        return version.release[:2]
    release: tuple[int, ...] = version.release
    return (version.epoch, *(*release, 0)[:2])


def months_before(day: date, months: int) -> date:
    total = day.year * 12 + day.month - 1 - months
    year, month = divmod(total, 12)
    if year < 1:
        return date.min
    for last in range(day.day, 27, -1):
        try:
            return date(year, month + 1, last)
        except ValueError:
            continue
    return date(year, month + 1, min(day.day, 28))


def configured(root: Path) -> int:
    value = table(read_pyproject(root), "tool", "depfloor").get("min-age-months", DEFAULT_MONTHS)
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_MONTHS:
        raise ProjectError(f"tool.depfloor.min-age-months must be from 0 to {MAX_MONTHS}")
    return value


def _day(text: str) -> date:
    return datetime.fromisoformat(text).astimezone(UTC).date()


def check(
    root: Path, language: str, months: int, url: str | None = None, today: date | None = None
) -> Report:
    since = months_before(today or datetime.now(UTC).date(), months)
    report = Report(months, since, [], [], [])
    if language == "python":
        project = load_project(root)
        report.skipped += project.skipped
        index = Index(url or DEFAULT_INDEX)
        ignored = {canonicalize_name(name) for name in project.ignore}
        for dependency in project.dependencies:
            if dependency.name in ignored:
                continue
            if not dependency.has_floor:
                report.skipped.append((dependency.name, "no lower bound declared"))
                continue
            try:
                archives = index.releases(dependency.name, dependency.pythons)
            except PackageIndexError as exc:
                report.failed.append((dependency.name, str(exc)))
                continue
            dates = {v: _day(a.uploaded) for v, a in archives.items() if a.uploaded}
            allowed = dependency.allowed(archives)
            _add(report, dependency.name, dependency.declared, allowed, dates)
    elif language == "javascript":
        js = load_js(root)
        report.skipped += js.skipped
        registry = Registry(url or DEFAULT_REGISTRY)
        for each in js.dependencies:
            if each.name in js.ignore:
                continue
            if not each.has_floor:
                report.skipped.append((each.name, "no lower bound declared"))
                continue
            try:
                times = _npm_dates(registry, each.name)
            except PackageIndexError as exc:
                report.failed.append((each.name, str(exc)))
                continue
            known = sorted({v for r in each.ranges for v in r.filter(times)})
            _add(report, each.name, each.declared, known, times)
    else:
        raise ProjectError(f"this works for {' and '.join(LANGUAGES)}, not for {language}")
    report.entries.sort(key=lambda e: e.package)
    return report


def _npm_dates(registry: Registry, name: str) -> dict[SemVer, date]:
    if not NAME.fullmatch(name) or name.startswith("."):
        raise PackageIndexError(f"invalid package name {name!r}")
    # Only the long answer has them.
    body, _, _ = get(registry.url + quote(name, safe="@"), MAX_INDEX, {"Accept-Encoding": "gzip"})
    try:
        content = json.loads(body)
        times, versions = content["time"], content["versions"]
        found = {}
        for text in versions:
            if isinstance(times.get(text), str):
                try:
                    found[SemVer.parse(text)] = _day(times[text])
                except ValueError:
                    continue
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise PackageIndexError(f"{registry.url} sent an invalid answer for {name}") from exc
    return dict(sorted(found.items()))


def _add(
    report: Report, name: str, declared: str, allowed: list[Any], dates: dict[Any, date]
) -> None:
    if not allowed:
        report.failed.append((name, "no matching release"))
        return
    first: dict[tuple[int, ...], Any] = {}
    for version in sorted(dates):
        if is_stable(version):
            known = first.setdefault(_series(version), version)
            if dates[version] < dates[known]:
                first[_series(version)] = version
    start = first.get(_series(allowed[0]), allowed[0])
    if start not in dates:
        report.failed.append((name, "the index does not say when its releases came out"))
        return
    old = [v for v in first.values() if dates[v] <= report.since]
    newest = max(old) if old else None
    report.entries.append(
        Entry(name, declared, allowed[0], dates[start], newest, dates[newest] if newest else None)
    )
