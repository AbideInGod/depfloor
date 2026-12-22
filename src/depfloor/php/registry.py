"""Download packages that Packagist lists. Nothing downloaded is ever executed."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from ..api import ArchiveError, read_zip
from ..index import (
    MAX_ARCHIVE,
    MAX_INDEX,
    PackageIndexError,
    TooLargeError,
    cache_dir,
    check_url,
    get,
    store,
)
from .package import Autoload, PhpPackage
from .version import Constraint, PhpVersion

DEFAULT_REGISTRY = "https://repo.packagist.org/"
NAME = re.compile(r"[a-z0-9]+(?:[_.-][a-z0-9]+)*/[a-z0-9]+(?:(?:[_.]|-{1,2})[a-z0-9]+)*")
GITHUB = re.compile(r"https://api\.github\.com/repos/([\w.-]+/[\w.-]+)/zipball/([\w./-]+)")
MAX_TOTAL_SOURCE = 200 * 1024 * 1024
# What newer versions of PHP have, what other packages say they provide, and JavaScript.
NOTHING_TO_CHECK = re.compile(r"polyfill|-implementation$|^(?:bower|npm)-asset/")
NEEDED = ("version", "dist", "autoload", "require")  # of what is known about a release
MAX_REQUIRED = 60  # packages to ask who has a class


@dataclass(frozen=True)
class Release:
    url: str
    sha1: str
    autoload: Autoload = field(compare=False)
    requires: tuple[str, ...] = ()
    php: str = ""  # the versions of PHP that it can be installed on

    def runs_on(self, php: str) -> bool:
        """Whether it can be installed on one of these versions; if unclear, it can."""
        return not self.php or not php or _overlap(self.php, php)


@cache
def _overlap(one: str, other: str) -> bool:
    try:
        return Constraint.parse(one).overlaps(Constraint.parse(other))
    except ValueError:
        return True


class PhpRegistry:
    def __init__(self, url: str = DEFAULT_REGISTRY, folder: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = folder or cache_dir()
        self._autoloads: dict[str, list[Autoload]] = {}  # the different ones of all releases
        self._releases: dict[str, dict[PhpVersion, Release] | PackageIndexError] = {}

    def releases(self, name: str) -> dict[PhpVersion, Release]:
        name = name.lower()
        if name not in self._releases:
            try:
                self._releases[name] = self._fetch_releases(name)
            except PackageIndexError as exc:
                self._releases[name] = exc
        found = self._releases[name]
        if isinstance(found, PackageIndexError):
            raise found
        return found

    def _fetch_releases(self, name: str) -> dict[PhpVersion, Release]:
        if not NAME.fullmatch(name):
            raise PackageIndexError(f"invalid package name {name!r}")
        body, _, base = get(f"{self.url}p2/{name}.json", MAX_INDEX, {"Accept-Encoding": "gzip"})
        found: dict[PhpVersion, Release] = {}
        try:
            content = json.loads(body)
            entries = content["packages"][name]
            if content.get("minified"):
                entries = _expand(entries)
            # Most releases share these with the one before.
            autoloads: dict[int, Autoload] = {}
            requires: dict[int, tuple[str, ...]] = {}
            for entry in entries:
                try:
                    autoload, required = entry.get("autoload"), entry.get("require") or {}
                    if id(autoload) not in autoloads:
                        autoloads[id(autoload)] = Autoload.read(autoload)
                    if not required or id(required) not in requires:
                        requires[id(required)] = _packages(required)
                    version = PhpVersion.parse(entry["version"])
                    found[version] = _release(
                        entry, base, autoloads[id(autoload)], requires[id(required)]
                    )
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue  # A branch, or without an archive.
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}") from exc
        return dict(sorted(found.items()))

    def autoloads(self, name: str) -> list[Autoload]:
        """Every way in which the releases of a package load classes."""
        if name not in self._autoloads:
            every = {id(r.autoload): r.autoload for r in self.releases(name).values()}
            self._autoloads[name] = list(every.values())
        return self._autoloads[name]

    def package(self, release: Release) -> PhpPackage:
        try:
            source = (".php", ".inc", *filter(None, release.autoload.files))
            raw = read_zip(self.fetch(release), source, MAX_TOTAL_SOURCE)
        except ArchiveError as exc:
            if "too much source" in str(exc):
                raise TooLargeError(str(exc)) from exc
            raise
        # Everything is in one directory, named after the commit.
        tops = {path.split("/", 1)[0] for path in raw}
        single = len(tops) == 1 and all("/" in path for path in raw)
        files = {p.split("/", 1)[1]: d for p, d in raw.items()} if single else raw
        return PhpPackage(files, release.autoload, list(release.requires), self.elsewhere)

    def elsewhere(self, names: list[str], wanted: str) -> bool:
        """Whether one of these packages, or what they require, may have a class or function."""
        pending, seen = list(names), set(names)
        while pending:
            if len(seen) > MAX_REQUIRED:
                return True
            name = pending.pop(0)
            try:
                releases = self.releases(name)
            except PackageIndexError:
                return True
            for autoload in self.autoloads(name):
                # A function can be in any of the files, but rarely in a namespace of others.
                if autoload.may_have(wanted) or autoload.classmap:
                    return True
                if "\\" not in wanted and autoload.files:
                    return True
            if releases:
                newest = list(releases.values())[-1]
                pending += [r for r in newest.requires if r not in seen]
                seen.update(newest.requires)
        return False

    def fetch(self, release: Release) -> bytes:
        # Packagist rarely has a checksum. Then the only one is that of the first download.
        key = hashlib.sha256(f"{release.url} {release.sha1}".encode()).hexdigest()
        path = self.cache / "composer" / key
        checksum = path.with_suffix(".sha256")
        try:
            data = path.read_bytes()
            if release.sha1:
                is_same = _sha1(data) == release.sha1
            else:
                is_same = checksum.read_bytes() == hashlib.sha256(data).hexdigest().encode()
            if is_same:
                return data
        except OSError:
            pass
        data = get(release.url, MAX_ARCHIVE)[0]
        if release.sha1 and _sha1(data) != release.sha1:
            raise PackageIndexError(f"checksum mismatch for {release.url}")
        store(path, data)
        if not release.sha1:
            store(checksum, hashlib.sha256(data).hexdigest().encode())
        return data


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


def _expand(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each entry of the answer only has what differs from the one before."""
    found: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for entry in entries:
        changed = {key: entry[key] for key in NEEDED if key in entry}
        current = {k: v for k, v in (current | changed).items() if v != "__unset"}
        found.append(current)
    return found


def _packages(required: dict[str, Any]) -> tuple[str, ...]:
    names = [name.lower() for name in required if "/" in name]
    return tuple(name for name in names if not NOTHING_TO_CHECK.search(name))


def _release(
    entry: dict[str, Any], base: str, autoload: Autoload, requires: tuple[str, ...]
) -> Release:
    dist = entry["dist"]
    if dist["type"] != "zip":
        raise ValueError("not a zip archive")
    url = urljoin(base, dist["url"])
    if match := GITHUB.fullmatch(url):
        # The same archive, but without the low limit of GitHub's API.
        url = f"https://codeload.github.com/{match[1]}/legacy.zip/{match[2]}"
    check_url(url, base)
    return Release(
        url,
        str(dist.get("shasum") or "").lower(),
        autoload,
        requires,
        str((entry.get("require") or {}).get("php") or ""),
    )
