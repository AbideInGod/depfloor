"""Download gems that RubyGems lists. Nothing downloaded is ever executed."""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
import zlib
from dataclasses import dataclass
from pathlib import Path

from ..api import MAX_FILES, ArchiveError, read_tar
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
from .package import COMPILED, NATIVE, GemPackage, RubySymbol
from .version import GemVersion, Requirement

DEFAULT_REGISTRY = "https://rubygems.org/"
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,150}")
MAX_METADATA = 4 * 1024 * 1024
MAX_TOTAL_SOURCE = 60 * 1024 * 1024
MAX_REQUIRED = 40  # gems to ask who has a constant
MAX_PARTS = 30  # gems that one gem, such as rails, consists of
SOURCE = (".rb", *NATIVE)


@dataclass(frozen=True)
class Release:
    name: str
    version: str
    url: str
    sha256: str


class GemRegistry:
    def __init__(self, url: str = DEFAULT_REGISTRY, folder: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = folder or cache_dir()
        self._releases: dict[str, dict[GemVersion, Release] | PackageIndexError] = {}
        self._newest: dict[tuple[str, str], GemPackage | None] = {}

    def releases(self, name: str) -> dict[GemVersion, Release]:
        """Every version that is not yanked and does not need a certain platform."""
        if name not in self._releases:
            try:
                self._releases[name] = self._fetch_releases(name)
            except PackageIndexError as exc:
                self._releases[name] = exc
        found = self._releases[name]
        if isinstance(found, PackageIndexError):
            raise found
        return found

    def _fetch_releases(self, name: str) -> dict[GemVersion, Release]:
        if not NAME.fullmatch(name):
            raise PackageIndexError(f"invalid gem name {name!r}")
        address = f"{self.url}api/v1/versions/{name}.json"
        body, _, _ = get(address, MAX_INDEX, {"Accept-Encoding": "gzip"})
        found: dict[GemVersion, Release] = {}
        try:
            for entry in json.loads(body):
                digest = str(entry.get("sha") or "").lower()
                if entry["platform"] != "ruby" or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    continue
                try:
                    version = GemVersion.parse(entry["number"])
                except ValueError:
                    continue
                url = f"{self.url}downloads/{name}-{version.text}.gem"
                check_url(url, self.url)
                found[version] = Release(name, version.text, url, digest)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}") from exc
        return dict(sorted(found.items()))

    def package(self, release: Release) -> GemPackage:
        """The gem, with the gems that it requires in one exact version, such as those of rails."""
        found = self._read(release)
        pending, seen = list(found.requires.items()), {release.name}
        while pending:
            name, requirement = pending.pop(0)
            exact = requirement.exact
            if exact is None or name in seen or len(seen) > MAX_PARTS:
                continue
            seen.add(name)
            try:
                known = self.releases(name).get(exact)
                part = self._read(known) if known else None
            except (PackageIndexError, ArchiveError):
                part = None
            if part is None:
                found.unread = True
                continue
            found.parts.append(part)
            pending += part.requires.items()
        return found

    def _read(self, release: Release) -> GemPackage:
        try:
            return read_gem(self.fetch(release))
        except ArchiveError as exc:
            if "too much source" in str(exc):
                raise TooLargeError(str(exc)) from exc
            raise

    def newest(self, name: str, requirement: Requirement) -> GemPackage | None:
        key = name, requirement.text
        if key not in self._newest:
            self._newest[key] = None
            try:
                releases = self.releases(name)
                if allowed := requirement.filter(releases):
                    self._newest[key] = self._read(releases[allowed[-1]])
            except (PackageIndexError, ArchiveError):
                pass
        return self._newest[key]

    def elsewhere(self, package: GemPackage, symbol: RubySymbol) -> bool:
        """Whether a gem that this one requires, directly or not, may have the constant."""
        # Those in an exact version are parts of it, which were looked at.
        pending = [
            (name, requirement)
            for part in (package, *package.parts)
            for name, requirement in part.requires.items()
            if requirement.exact is None
        ]
        seen: set[str] = set()
        while pending:
            name, requirement = pending.pop(0)
            if name in seen:
                continue
            seen.add(name)
            if len(seen) > MAX_REQUIRED:
                return True
            other = self.newest(name, requirement)
            if other is None or other.may_add(symbol):
                return True
            pending += other.requires.items()
        return False

    def fetch(self, release: Release) -> bytes:
        path = self.cache / "gems" / release.sha256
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


def read_gem(data: bytes) -> GemPackage:
    """A gem is a tar file with a compressed tar file and a description in it."""
    members: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            for count, member in enumerate(archive):
                if count > MAX_FILES:
                    raise ArchiveError("archive has too many files or too long paths")
                wanted = member.name in ("data.tar.gz", "metadata.gz")
                if not wanted or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
                    continue
                if member.size > len(data):
                    raise ArchiveError("archive has an oversized header")
                handle = archive.extractfile(member)
                if handle:
                    members[member.name] = handle.read()
    except (tarfile.TarError, OSError, EOFError, ValueError, RecursionError) as exc:
        raise ArchiveError(f"unreadable archive ({type(exc).__name__})") from exc
    if "data.tar.gz" not in members or "metadata.gz" not in members:
        raise ArchiveError("not a gem")
    try:
        unpacker = zlib.decompressobj(31)
        metadata = unpacker.decompress(members["metadata.gz"], MAX_METADATA)
    except zlib.error as exc:
        raise ArchiveError("unreadable archive (metadata)") from exc
    if not unpacker.eof:
        raise ArchiveError("the description of the gem is too large")
    files = read_tar(members["data.tar.gz"], SOURCE, SOURCE + COMPILED, MAX_TOTAL_SOURCE)
    paths = {re.sub(r"^\./", "", path): content for path, content in files.items()}
    folders, requires = _description(metadata.decode("utf-8", "replace"))
    return GemPackage(paths, folders, requires)


DEPENDENCY = re.compile(r"( *)- !ruby/object:Gem::Dependency\s*")
CONDITION = re.compile(
    r"- ['\"]?([<>=!~]{1,2})['\"]? *\n *- !ruby/object:Gem::Version *\n *version: ['\"]?([\w.-]+)"
)


def _description(text: str) -> tuple[list[str], dict[str, Requirement]]:
    """The ``require_paths`` and the runtime dependencies in the YAML that RubyGems writes.

    How far its lines are indented depends on the version of the tool.
    """
    folders: list[str] = []
    requires: dict[str, Requirement] = {}
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if line.startswith("require_paths:"):
            while index < len(lines) and (match := re.match(r" *- (.+)$", lines[index])):
                folders.append(match[1].strip().strip("'\""))
                index += 1
            continue
        opening = DEPENDENCY.fullmatch(line)
        if not opening:
            continue
        margin = opening[1] + "  "
        parts: dict[str, list[str]] = {}
        key = ""
        while index < len(lines) and lines[index].startswith(margin):
            inner = lines[index][len(margin) :]
            if not inner.startswith((" ", "-")):
                key, _, inner = inner.partition(":")
            parts.setdefault(key, []).append(inner)
            index += 1
        name = "".join(parts.get("name", [])).strip().strip("'\"")
        if not NAME.fullmatch(name):
            raise ArchiveError("the dependencies of the gem cannot be read")
        if "".join(parts.get("type", [])).strip() == ":development":
            continue
        conditions = CONDITION.findall("\n".join(parts.get("requirement", [])))
        try:
            requires[name] = Requirement.parse(f"{o} {v}" for o, v in conditions)
        except ValueError:
            requires[name] = Requirement(">= 0", [])
    listed = text.count("Gem::Dependency") - text.count("type: :development")
    if not requires and listed > 0:
        raise ArchiveError("the dependencies of the gem cannot be read")
    return folders or ["lib"], requires
