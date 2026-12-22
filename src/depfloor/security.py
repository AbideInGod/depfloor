"""Look for known security holes, and for versions without them that break nothing.

The holes are those in the database at osv.dev. It only gets the names of the packages, not
the versions, and nothing about the code.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from packaging.version import Version

from . import safest
from .api import ArchiveError
from .check import Result
from .csharp.version import NugetVersion
from .dart.version import DartVersion
from .golang.version import GoVersion
from .index import PackageIndexError, get
from .java.version import MavenVersion
from .javascript.semver import SemVer
from .php.version import PhpVersion
from .ruby.version import GemVersion
from .upgrade import Upgrade, canonical, is_stable

URL = "https://api.osv.dev/v1/query"
MAX_ANSWER = 100 * 1024 * 1024
MAX_PAGES = 20
MAX_TRIED = 8
# How the database calls the registry of a language, and what reads its versions.
ECOSYSTEMS: dict[str, tuple[str, Callable[[str], Any]]] = {
    "python": ("PyPI", Version),
    "javascript": ("npm", SemVer.parse),
    "rust": ("crates.io", SemVer.parse),
    "php": ("Packagist", PhpVersion.parse),
    "ruby": ("RubyGems", GemVersion.parse),
    "dart": ("Pub", DartVersion.parse),
    "go": ("Go", GoVersion.parse),
    "java": ("Maven", MavenVersion.parse),
    "csharp": ("NuGet", NugetVersion.parse),
}

Fetch = Callable[[dict[str, Any]], Any]


def _fetch(question: dict[str, Any]) -> Any:
    body, _, _ = get(
        URL, MAX_ANSWER, {"Content-Type": "application/json"}, json.dumps(question).encode()
    )
    try:
        return json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise PackageIndexError(f"{URL} sent an invalid answer") from exc


@dataclass
class Hole:
    name: str  # such as CVE-2024-1234
    aliases: set[str]  # with the name itself and the one in the database
    summary: str
    severity: str  # low, moderate, high, critical or ""
    affected: list[dict[str, Any]]

    @property
    def url(self) -> str:
        known = {self.name, *self.aliases}
        name = next((n for n in sorted(known) if n.startswith("GHSA-")), self.name)
        return f"https://osv.dev/vulnerability/{name}"


@dataclass
class Unsafe:
    package: str
    version: Any
    holes: list[Hole]
    fixed: Any | None = None  # the lowest version without them that breaks nothing
    needed: Any | None = None  # or, if there is none, the lowest without them
    lacks: safest.Used = field(default_factory=list)  # what that one does not have
    is_checked: bool = False  # whether it was compared with the code
    is_unused: bool = False  # by code that would fail without it


@dataclass
class Report:
    unsafe: list[Unsafe] = field(default_factory=list)
    fine: list[tuple[str, Any]] = field(default_factory=list)
    unknown: list[tuple[str, str]] = field(default_factory=list)  # and why


def holes_of(package: str, language: str, fetch: Fetch = _fetch) -> list[Hole]:
    """Every hole that some version of the package has, each only once."""
    ecosystem, _ = ECOSYSTEMS[language]
    question: dict[str, Any] = {"package": {"name": package, "ecosystem": ecosystem}}
    entries: list[Any] = []
    for _ in range(MAX_PAGES):
        answer = fetch(question)
        if not isinstance(answer, dict) or not isinstance(answer.get("vulns", []), list):
            raise PackageIndexError(f"{URL} sent an invalid answer for {package}")
        entries += answer.get("vulns", [])
        token = answer.get("next_page_token")
        if not token:
            break
        question["page_token"] = token
    else:
        raise PackageIndexError(f"{URL} sent too many answers for {package}")
    found: list[Hole] = []
    for entry in entries:
        if isinstance(entry, dict) and not entry.get("withdrawn"):
            hole = _hole(entry, package, ecosystem)
            # Several databases can have the same hole.
            same = next((h for h in found if h.aliases & hole.aliases), None)
            if same is None:
                found.append(hole)
                continue
            same.aliases |= hole.aliases | {hole.name}
            same.summary = same.summary or hole.summary
            same.severity = same.severity or hole.severity
            same.affected += hole.affected
            same.name = _best_name({same.name, *same.aliases})
    return found


def _best_name(names: Iterable[str]) -> str:
    order = ("CVE-", "GHSA-", "PYSEC-", "")
    return min(names, key=lambda n: (next(i for i, s in enumerate(order) if n.startswith(s)), n))


def _hole(entry: dict[str, Any], package: str, ecosystem: str) -> Hole:
    given = entry.get("aliases")
    aliases = {str(a) for a in given} if isinstance(given, list) else set()
    details = entry.get("database_specific")
    severity = str(details.get("severity") or "") if isinstance(details, dict) else ""
    text = str(entry.get("summary") or entry.get("details") or "").strip()
    affected = []
    listed = entry.get("affected")
    for part in listed if isinstance(listed, list) else []:
        about = part.get("package") if isinstance(part, dict) else None
        if not isinstance(about, dict) or about.get("ecosystem") != ecosystem:
            continue
        if canonical(str(about.get("name"))) == canonical(package):
            affected.append(part)
    return Hole(
        _best_name({str(entry.get("id")), *aliases}),
        aliases | {str(entry.get("id"))},
        (text.splitlines() or [""])[0][:200],
        severity.lower() if severity.isalpha() else "",
        affected,
    )


def is_affected(hole: Hole, version: Any, parse: Callable[[str], Any]) -> bool:
    """Whether the version has the hole. What is unclear counts as a yes."""
    return any(_is_in(part, version, parse) for part in hole.affected)


def _is_in(part: dict[str, Any], version: Any, parse: Callable[[str], Any]) -> bool:
    versions = part.get("versions")
    listed = [str(v) for v in versions] if isinstance(versions, list) else []
    plain = str(version).lower().lstrip("v")
    if any(plain == text.lower().lstrip("v") for text in listed):
        return True
    ranges = [r for r in part.get("ranges") or [] if isinstance(r, dict) and r.get("type") != "GIT"]
    for each in ranges:
        events = each.get("events")
        if _is_between(events if isinstance(events, list) else [], version, parse):
            return True
    return not listed and not ranges


def _is_between(events: list[Any], version: Any, parse: Callable[[str], Any]) -> bool:
    points: list[tuple[Any, str]] = []
    always = False
    for event in events:
        for kind, text in event.items() if isinstance(event, dict) else ():
            if kind == "introduced" and str(text) == "0":
                always = True
            elif kind in ("introduced", "fixed", "last_affected"):
                try:
                    points.append((_read(str(text), parse), kind))
                except ValueError:
                    return True
    inside = always
    for point, kind in sorted(points, key=lambda p: p[0]):
        if kind == "introduced" and point <= version:
            inside = True
        elif (kind == "fixed" and point <= version) or (
            kind == "last_affected" and point < version
        ):
            inside = False
    return inside


def _fixes(holes: list[Hole], parse: Callable[[str], Any]) -> list[Any]:
    found = set()
    for part in (part for hole in holes for part in hole.affected):
        for each in part.get("ranges") or []:
            events = each.get("events") if isinstance(each, dict) else None
            for event in events if isinstance(events, list) else []:
                if isinstance(event, dict) and "fixed" in event and each.get("type") != "GIT":
                    try:
                        found.add(_read(str(event["fixed"]), parse))
                    except ValueError:
                        continue
    return sorted(found)


def _read(text: str, parse: Callable[[str], Any]) -> Any:
    try:
        return parse(text)
    except ValueError:
        return parse(f"v{text}")


def check(result: Result, upgrade: Upgrade, language: str, fetch: Fetch = _fetch) -> Report:
    """``result`` compares the versions in use with the newest."""
    if language not in ECOSYSTEMS:
        raise ValueError(f"the database is only asked for {', '.join(ECOSYSTEMS)}")
    parse = ECOSYSTEMS[language][1]
    report = Report()
    reasons = {canonical(name): reason for name, reason in (*result.skipped, *result.failed)}
    current = {n: v for n, v in upgrade.current.items() if upgrade.wants(n)}
    for name in (*result.unused, *(name for name, _ in result.skipped)):
        texts = upgrade.locked.get(canonical(name), [])
        if name not in current and texts and upgrade.wants(name):
            try:
                current[name] = _read(texts[-1], parse)
            except ValueError:
                continue
    for name in dict.fromkeys((*result.unused, *(n for n, _ in (*result.skipped, *result.failed)))):
        if name not in current and " " not in name:
            why = reasons.get(canonical(name), "no lock file says which version is used")
            report.unknown.append((name, why))

    def ask(name: str) -> list[Hole] | str:
        try:
            return holes_of(name, language, fetch)
        except PackageIndexError as exc:
            return str(exc)

    names = sorted(current)
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(zip(names, pool.map(ask, names), strict=True))
    for name, holes in answers:
        version = current[name]
        if isinstance(holes, str):
            report.unknown.append((name, holes))
            continue
        mine = [h for h in holes if is_affected(h, version, parse)]
        if not mine:
            report.fine.append((name, version))
            continue
        entry = Unsafe(name, version, sorted(mine, key=_weight))
        if name in upgrade.known:
            newer = [v for v in upgrade.known[name] if v > version and is_stable(v)]
        else:  # Its releases were not read, but the database knows those with a fix.
            newer = [v for v in _fixes(mine, parse) if v > version and is_stable(v)]
        clean = [v for v in newer if not any(is_affected(h, v, parse) for h in holes)]
        _choose(entry, clean, result)
        report.unsafe.append(entry)
    return report


def _weight(hole: Hole) -> tuple[int, str]:
    order = ("critical", "high", "moderate", "low")
    return (order.index(hole.severity) if hole.severity in order else len(order), hole.name)


def _choose(entry: Unsafe, clean: list[Any], result: Result) -> None:
    """The lowest version without holes that has all that the code uses."""
    releases = result.releases.get(entry.package)
    if not clean:
        return
    if releases is None:
        entry.fixed = clean[0]
        entry.is_unused = entry.package in result.unused
        return
    known = [v for v in clean if v in releases.versions]
    names = safest.used(result, releases)
    # Later ones seldom have what an earlier one lacks.
    for version in [*known[:MAX_TRIED], *known[-1:]]:
        try:
            lacks = safest.lacking(releases, version, names)
        except (PackageIndexError, ArchiveError):
            continue
        if not lacks:
            entry.fixed, entry.is_checked = version, True
            return
        if entry.needed is None:
            entry.needed, entry.lacks, entry.is_checked = version, lacks, True
    if entry.needed is None:
        entry.fixed = clean[0]
