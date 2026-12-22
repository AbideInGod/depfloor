"""Download packages from pub.dev or a server like it. Nothing downloaded is ever executed."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from ..api import ArchiveError, read_tar
from ..index import MAX_ARCHIVE, MAX_INDEX, PackageIndexError, cache_dir, check_url, get, store
from ..javascript.registry import Budget
from .package import DartPackage, Resolver
from .version import Constraint, DartVersion

DEFAULT_REGISTRY = "https://pub.dev/"
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


@dataclass(frozen=True)
class Release:
    url: str
    sha256: str
    sdk: str | None  # the versions of Dart that it is for


class PubRegistry:
    def __init__(self, url: str = DEFAULT_REGISTRY, cache: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = cache or cache_dir()
        self.budget = Budget()
        self._resolved: dict[tuple[str, str], list[DartPackage]] = {}

    def releases(self, name: str) -> dict[DartVersion, Release]:
        """All that are not retracted."""
        if not NAME.fullmatch(name):
            raise PackageIndexError("invalid package name")
        body, _, _ = get(f"{self.url}api/packages/{name}", MAX_INDEX)
        try:
            versions = json.loads(body)["versions"]
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}") from exc
        if not isinstance(versions, list):
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}")
        found = {}
        for item in versions:
            try:
                version = DartVersion.parse(item["version"])
                url, digest = item["archive_url"], item["archive_sha256"].lower()
                pubspec = item["pubspec"]
                sdk = (pubspec.get("environment") or {}).get("sdk")
                if item.get("retracted") or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    continue
                check_url(url, self.url)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            found[version] = Release(url, digest, sdk if sdk is None else str(sdk))
        return dict(sorted(found.items()))

    def package(self, name: str, release: Release) -> DartPackage:
        return read_package(name, self.fetch(release), self.resolve)

    def resolve(self, name: str, declared: str) -> list[DartPackage]:
        """The newest and the oldest release that ``declared`` allows; empty if unclear."""
        key = name, declared
        if key not in self._resolved:
            self._resolved[key] = []
            try:
                constraint = Constraint.parse(declared)
                releases = self.releases(name)
                allowed = constraint.filter(releases)
                found = []
                for version in dict.fromkeys([*allowed[-1:], *allowed[:1]]):
                    if not self.budget.allows_another():
                        return []
                    found.append(self.package(name, releases[version]))
                    self.budget.size -= found[-1].size
                self._resolved[key] = found
            except (PackageIndexError, ArchiveError, ValueError):
                pass
        return self._resolved[key]

    def fetch(self, release: Release) -> bytes:
        path = self.cache / "pub" / release.sha256
        try:
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() == release.sha256:
                return data
        except OSError:
            pass
        data = get(release.url, MAX_ARCHIVE)[0]
        if hashlib.sha256(data).hexdigest() != release.sha256:
            raise PackageIndexError(f"checksum mismatch for {release.url}")
        store(path, data)
        return data


def read_package(
    name: str, data: bytes, resolver: Resolver = lambda name, constraint: []
) -> DartPackage:
    wanted = (".dart", "pubspec.yaml")
    raw = read_tar(data, wanted, wanted)
    return DartPackage(name, {p.removeprefix("./"): d for p, d in raw.items()}, resolver)
