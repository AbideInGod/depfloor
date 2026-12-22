"""Download packages from an npm registry. Nothing downloaded is ever executed."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

from ..api import ArchiveError, read_tar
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
from .package import SCRIPTS, JsPackage, Resolver
from .semver import Range, SemVer

DEFAULT_REGISTRY = "https://registry.npmjs.org/"
HEADERS = {"Accept": "application/vnd.npm.install-v1+json", "Accept-Encoding": "gzip"}
NAME = re.compile(r"(@[A-Za-z0-9~_.-]+/)?[A-Za-z0-9~_.-]+")
MAX_TOTAL_SOURCE = 200 * 1024 * 1024
STRONG = {"sha512": 128, "sha384": 96, "sha256": 64}  # how long they are; the best comes first


class Budget:
    """How many packages to get that only other packages name, and how large they can be."""

    def __init__(self, packages: int = 1_000, size: int = 1024 * 1024 * 1024) -> None:
        self.packages = packages
        self.size = size

    def allows_another(self) -> bool:
        self.packages -= 1
        return self.packages >= 0 and self.size > 0


@dataclass(frozen=True)
class Tarball:
    url: str
    algorithm: str
    digest: str  # hexadecimal, or empty if it cannot be used


class Registry:
    def __init__(self, url: str = DEFAULT_REGISTRY, cache: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = cache or cache_dir()
        self._resolved: dict[tuple[str, str], JsPackage | None] = {}
        self.budget = Budget()

    def releases(self, name: str) -> tuple[dict[SemVer, Tarball], SemVer | None]:
        """All releases, and the one that npm prefers to install."""
        if not NAME.fullmatch(name) or name.startswith("."):
            raise PackageIndexError(f"invalid package name {name!r}")
        body, _, base = get(self.url + quote(name, safe="@"), MAX_INDEX, HEADERS)
        try:
            content = json.loads(body)
            versions = content["versions"].items()
            latest = content.get("dist-tags", {}).get("latest")
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}") from exc
        found = {}
        for text, item in versions:
            try:
                version = SemVer.parse(text)
                found[version] = _tarball(item["dist"], base)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        try:
            preferred = SemVer.parse(str(latest))
        except ValueError:
            preferred = None
        return dict(sorted(found.items())), preferred

    def package(self, tarball: Tarball) -> JsPackage:
        return read_package(self.fetch(tarball), self.resolve)

    def resolve(self, name: str, declared: str) -> JsPackage | None:
        """The newest release that ``declared`` allows, or None if that is unclear."""
        key = name, declared
        if key not in self._resolved:
            self._resolved[key] = None
            if not self.budget.allows_another():
                return None
            try:
                releases, latest = self.releases(name)
                allowed = Range.parse(declared).filter(releases)
                if allowed:
                    newest = latest if latest in allowed else allowed[-1]
                    package = self.package(releases[newest])
                    self.budget.size -= package.size
                    self._resolved[key] = package
            except (PackageIndexError, ArchiveError, ValueError):
                pass
        return self._resolved[key]

    def fetch(self, tarball: Tarball) -> bytes:
        if not tarball.digest:
            raise PackageIndexError(f"no usable checksum for {tarball.url}")
        path = self.cache / "npm" / tarball.digest
        try:
            data = path.read_bytes()
            if hashlib.new(tarball.algorithm, data).hexdigest() == tarball.digest:
                return data
        except OSError:
            pass
        data = get(tarball.url, MAX_ARCHIVE)[0]
        if hashlib.new(tarball.algorithm, data).hexdigest() != tarball.digest:
            raise PackageIndexError(f"checksum mismatch for {tarball.url}")
        store(path, data)
        return data


def _tarball(dist: dict[str, Any], base: str) -> Tarball:
    url = urljoin(base, dist["tarball"])
    check_url(url, base)
    if integrity := dist.get("integrity"):
        found = dict(item.partition("-")[::2] for item in str(integrity).split())
        algorithm = next((a for a in STRONG if a in found), "")
        if algorithm or "sha1" not in found:
            # The part after "?" is for options, which do not exist yet.
            try:
                digest = base64.b64decode(found[algorithm].partition("?")[0], validate=True).hex()
            except (KeyError, binascii.Error):
                digest = ""
            # A release is not left out because of this, but cannot be downloaded.
            return Tarball(url, algorithm, digest if len(digest) == STRONG.get(algorithm) else "")
    # Releases from before 2017 may only have this one.
    digest = dist["shasum"].lower()
    if not re.fullmatch(r"[0-9a-f]{40}", digest):
        raise ValueError("invalid shasum")
    return Tarball(url, "sha1", digest)


def read_package(data: bytes, resolver: Resolver = lambda name, declared: None) -> JsPackage:
    try:
        raw = read_tar(data, (*SCRIPTS, "package.json"), None, MAX_TOTAL_SOURCE)
    except ArchiveError as exc:
        if "too much source" in str(exc):
            raise TooLargeError(str(exc)) from exc
        raise
    # Everything is in one directory, which is usually called "package".
    return JsPackage({p.split("/", 1)[1]: d for p, d in raw.items() if "/" in p}, resolver)
