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
NAME = re.compile(r"[a-z0-9](?:[_.-]?[a-z0-9]+)*/[a-z0-9](?:(?:[_.]|-{1,2})?[a-z0-9]+)*")
GITHUB = re.compile(r"https://api\.github\.com/repos/([\w.-]+/[\w.-]+)/zipball/([\w./-]+)")
MAX_TOTAL_SOURCE = 200 * 1024 * 1024
# What newer versions of PHP have, what other packages say they provide, and JavaScript.
NOTHING_TO_CHECK = re.compile(r"polyfill|-implementation$|^(?:bower|npm)-asset/")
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
            for entry in entries:
                try:
                    found[PhpVersion.parse(entry["version"])] = _release(entry, base)
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue  # A branch, or without an archive.
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}") from exc
        return dict(sorted(found.items()))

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
            try:
                releases = self.releases(pending.pop(0))
            except PackageIndexError:
                return True
            for release in releases.values():
                autoload = release.autoload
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
        # The address has the commit in it, and Packagist rarely has a checksum.
        key = hashlib.sha256(f"{release.url} {release.sha1}".encode()).hexdigest()
        path = self.cache / "composer" / key
        try:
            data = path.read_bytes()
            if data.startswith(b"PK"):
                return data
        except OSError:
            pass
        data = get(release.url, MAX_ARCHIVE)[0]
        if release.sha1 and hashlib.sha1(data, usedforsecurity=False).hexdigest() != release.sha1:
            raise PackageIndexError(f"checksum mismatch for {release.url}")
        store(path, data)
        return data


def _expand(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each entry of the answer only has what differs from the one before."""
    found: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for entry in entries:
        current = {k: v for k, v in (current | entry).items() if v != "__unset"}
        found.append(current)
    return found


def _release(entry: dict[str, Any], base: str) -> Release:
    dist = entry["dist"]
    if dist["type"] != "zip":
        raise ValueError("not a zip archive")
    url = urljoin(base, dist["url"])
    if match := GITHUB.fullmatch(url):
        # The same archive, but without the low limit of GitHub's API.
        url = f"https://codeload.github.com/{match[1]}/legacy.zip/{match[2]}"
    check_url(url, base)
    requires = entry.get("require") or {}
    packages = [name.lower() for name in requires if "/" in name]
    return Release(
        url,
        str(dist.get("shasum") or "").lower(),
        Autoload.read(entry.get("autoload")),
        tuple(name for name in packages if not NOTHING_TO_CHECK.search(name)),
        str(requires.get("php") or ""),
    )
