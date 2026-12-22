"""Download crates from crates.io or a mirror of it. Nothing downloaded is ever executed."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from ..api import ArchiveError, read_tar
from ..index import MAX_ARCHIVE, MAX_INDEX, PackageIndexError, cache_dir, check_url, get, store
from ..javascript.registry import Budget
from ..javascript.semver import Range, SemVer
from .crate import Crate, Resolver

DEFAULT_REGISTRY = "https://index.crates.io/"
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


def parse_requirement(text: str) -> Range:
    """Cargo's ranges are like npm's, but ``1.2`` means ``^1.2``, and commas mean "and".

    Raises ``ValueError`` if this is not a range.
    """
    parts = []
    for part in text.split(","):
        part = part.strip()
        if not part or "||" in part or " " in re.sub(r"^(\^|~|[<>]=?|=)\s+", "", part):
            raise ValueError(f"invalid requirement {text!r}")
        parts.append(f"^{part}" if part[0].isdigit() and "*" not in part else part)
    return Range(text, Range.parse(" ".join(parts)).alternatives)


@dataclass(frozen=True)
class Release:
    url: str
    sha256: str


class CrateRegistry:
    def __init__(self, url: str = DEFAULT_REGISTRY, cache: Path | None = None) -> None:
        self.url = url.removeprefix("sparse+").rstrip("/") + "/"
        self.cache = cache or cache_dir()
        self._resolved: dict[tuple[str, str], Crate | None] = {}
        self.budget = Budget()
        self._download: str | None = None

    def releases(self, name: str) -> dict[SemVer, Release]:
        if not NAME.fullmatch(name):
            raise PackageIndexError(f"invalid crate name {name!r}")
        body, _, _ = get(self.url + _index_path(name.lower()), MAX_INDEX)
        found = {}
        for line in body.splitlines():
            try:
                item = json.loads(line)
                version = SemVer.parse(item["vers"])
                if item["name"].lower().replace("_", "-") != name.lower().replace("_", "-"):
                    continue
                digest = item["cksum"].lower()
                usable = not item.get("yanked") and re.fullmatch(r"[0-9a-f]{64}", digest)
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                continue
            if usable:
                found[version] = Release(self._url(item["name"], item["vers"], digest), digest)
        return dict(sorted(found.items()))

    def _url(self, name: str, version: str, digest: str) -> str:
        if self._download is None:
            body, _, _ = get(self.url + "config.json", MAX_INDEX)
            try:
                self._download = str(json.loads(body)["dl"])
            except (ValueError, KeyError, TypeError, RecursionError) as exc:
                raise PackageIndexError(f"{self.url} sent an invalid config.json") from exc
        template = self._download
        if "{" not in template:
            template += "/{crate}/{version}/download"
        prefix = _index_path(name).rpartition("/")[0]
        for key, value in {
            "{crate}": name,
            "{version}": version,
            "{prefix}": prefix,
            "{lowerprefix}": prefix.lower(),
            "{sha256-checksum}": digest,
        }.items():
            template = template.replace(key, value)
        check_url(template, self.url)
        return template

    def package(self, release: Release) -> Crate:
        return read_crate(self.fetch(release), self.resolve)

    def resolve(self, name: str, declared: str) -> Crate | None:
        """The newest release that ``declared`` allows, or None if that is unclear."""
        key = name, declared
        if key not in self._resolved:
            self._resolved[key] = None
            if not self.budget.allows_another():
                return None
            try:
                releases = self.releases(name)
                allowed = parse_requirement(declared).filter(releases)
                if allowed:
                    crate = self.package(releases[allowed[-1]])
                    self.budget.size -= crate.size
                    self._resolved[key] = crate
            except (PackageIndexError, ArchiveError, ValueError):
                pass
        return self._resolved[key]

    def fetch(self, release: Release) -> bytes:
        path = self.cache / "crates" / release.sha256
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


def _index_path(name: str) -> str:
    if len(name) < 3:
        return f"{len(name)}/{name}"
    return f"3/{name[0]}/{name}" if len(name) == 3 else f"{name[:2]}/{name[2:4]}/{name}"


def read_crate(data: bytes, resolver: Resolver = lambda name, declared: None) -> Crate:
    raw = read_tar(data, (".rs", "Cargo.toml"), (".rs", "Cargo.toml"))
    # Everything is in one directory, "name-version".
    return Crate({p.split("/", 1)[1]: d for p, d in raw.items() if "/" in p}, resolver)
