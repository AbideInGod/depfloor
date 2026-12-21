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


@dataclass(frozen=True)
class Tarball:
    url: str
    algorithm: str
    digest: str  # hexadecimal


class Registry:
    def __init__(self, url: str = DEFAULT_REGISTRY, cache: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = cache or cache_dir()
        self._resolved: dict[tuple[str, str], JsPackage | None] = {}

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
            try:
                releases, latest = self.releases(name)
                allowed = Range.parse(declared).filter(releases)
                if allowed:
                    newest = latest if latest in allowed else allowed[-1]
                    self._resolved[key] = self.package(releases[newest])
            except (PackageIndexError, ArchiveError, ValueError):
                pass
        return self._resolved[key]

    def fetch(self, tarball: Tarball) -> bytes:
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
    for item in str(dist.get("integrity") or "").split():
        algorithm, _, value = item.partition("-")
        if algorithm == "sha512":
            try:
                digest = base64.b64decode(value, validate=True).hex()
            except binascii.Error as exc:
                raise ValueError("invalid integrity") from exc
            if len(digest) == 128:
                return Tarball(url, "sha512", digest)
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
