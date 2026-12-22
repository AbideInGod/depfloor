"""Download packages from NuGet. Nothing downloaded is ever executed."""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..api import ArchiveError, open_zip
from ..index import MAX_ARCHIVE, MAX_INDEX, PackageIndexError, cache_dir, check_url, get, store
from ..pinned import PinnedDependency
from .markup import read_xml
from .package import NugetPackage
from .version import NugetVersion, allows, lowest

DEFAULT_REGISTRY = "https://api.nuget.org/v3/index.json"
NAME = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,98}[A-Za-z0-9_])?")
# These only bring .NET itself, see ``package.OF_NET``.
ONLY_NET = ("microsoft.netcore.", "netstandard.library", "microsoft.netframework.")
ASSEMBLIES = (".dll", ".exe", ".winmd")
MAX_UNLISTED = 20  # newest versions to try until one is listed
MAX_REQUIRED = 40  # packages to ask who has a type
MAX_ASSEMBLY = 60 * 1024 * 1024
MAX_ASSEMBLIES = 300 * 1024 * 1024
MAX_FILES = 50_000
MAX_SPEC = 1024 * 1024
MAX_KEPT = 256 * 1024 * 1024  # memory for packages


@dataclass
class Archive:
    # Each is only unpacked when it is needed. None if one is too large.
    assemblies: Iterable[bytes | None] = ()
    required: list[tuple[str, str]] = field(default_factory=list)  # packages it depends on
    framework: bool = False  # whether it uses more of .NET than what each project has


class NugetRegistry:
    def __init__(self, url: str = DEFAULT_REGISTRY, cache: Path | None = None) -> None:
        self.url = url
        self.cache = cache or cache_dir()
        self._services: tuple[str, str] | None = None
        self._versions: dict[str, list[NugetVersion] | PackageIndexError] = {}
        self._packages: dict[tuple[str, NugetVersion], NugetPackage] = {}
        self._required: dict[tuple[str, NugetVersion], list[tuple[str, str]]] = {}

    # -- what there is -----------------------------------------------------

    def services(self) -> tuple[str, str]:
        """Where the packages are, and where it says which of them are listed."""
        if self._services is None:
            content = _json(self.url)
            packages = listed = ""
            try:
                for service in content["resources"]:
                    kinds = service["@type"]
                    kinds = kinds if isinstance(kinds, list) else [kinds]
                    if "PackageBaseAddress/3.0.0" in kinds:
                        packages = service["@id"].rstrip("/") + "/"
                    if any(k.startswith("RegistrationsBaseUrl/") for k in kinds) and (
                        not listed or "RegistrationsBaseUrl/3.6.0" in kinds
                    ):
                        listed = service["@id"].rstrip("/") + "/"
            except (KeyError, TypeError, AttributeError) as exc:
                raise PackageIndexError(f"{self.url} is not a NuGet feed") from exc
            if not packages:
                raise PackageIndexError(f"{self.url} is not a NuGet feed")
            for url in (packages, listed):
                if url:
                    check_url(url, self.url)
            self._services = packages, listed
        return self._services

    def versions(self, name: str) -> list[NugetVersion]:
        key = name.lower()
        if key not in self._versions:
            try:
                self._versions[key] = self._fetch_versions(name)
            except PackageIndexError as exc:
                self._versions[key] = exc
        found = self._versions[key]
        if isinstance(found, PackageIndexError):
            raise found
        return found

    def _fetch_versions(self, name: str) -> list[NugetVersion]:
        if not NAME.fullmatch(name) or ".." in name:
            raise PackageIndexError(f"invalid package name {name!r}")
        content = _json(f"{self.services()[0]}{name.lower()}/index.json")
        found = set()
        try:
            for text in content["versions"]:
                try:
                    found.add(NugetVersion.parse(text))
                except ValueError:
                    continue
        except (KeyError, TypeError) as exc:
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}") from exc
        return sorted(found)

    def upgrades(self, dependency: PinnedDependency) -> list[NugetVersion]:
        declared = lowest(dependency.version)
        available = [
            v
            for v in self.versions(dependency.name)
            if v >= declared and allows(dependency.version, v)
        ]
        # If there is no such version, NuGet takes the next one.
        current = next((v for v in available if v == declared or not v.prerelease), None)
        if current is None:
            raise ValueError("no matching release on NuGet")
        newer = [
            v
            for v in available
            if v > current and not v.prerelease and v.release[0] == current.release[0]
        ]
        for _ in range(MAX_UNLISTED):
            if not newer or self._is_listed(dependency.name, newer[-1]):
                break
            newer.pop()
        return [current, *newer]

    def _is_listed(self, name: str, version: NugetVersion) -> bool:
        """Whether NuGet still offers it for upgrades. Authors hide broken releases."""
        base = self.services()[1]
        if not base:
            return True
        try:
            content = _json(f"{base}{name.lower()}/{_path(version)}.json")
        except PackageIndexError:
            return True
        return not isinstance(content, dict) or content.get("listed") is not False

    # -- packages ----------------------------------------------------------

    def package(self, name: str, version: NugetVersion) -> NugetPackage:
        key = name.lower(), version
        package = self._packages.pop(key, None)
        if package is None:
            archive = read_nupkg(self.fetch(name, version))
            required = self._required[key] = archive.required
            package = NugetPackage(
                archive.assemblies,
                lambda wanted: self.elsewhere(required, wanted),
                archive.framework,
            )
        self._packages[key] = package  # The last one used is kept longest.
        kept = list(self._packages.items())
        excess = sum(p.size for _, p in kept) - MAX_KEPT
        for old, dropped in kept[:-1]:
            if excess <= 0:
                break
            self._packages.pop(old, None)
            excess -= dropped.size
        return package

    def elsewhere(self, required: list[tuple[str, str]], wanted: str) -> bool:
        """Whether one of these packages, or what they depend on, may have a type."""
        pending, seen = list(required), {name for name, _ in required}
        while pending:
            if len(seen) > MAX_REQUIRED:
                return True
            name, declared = pending.pop(0)
            try:
                floor = lowest(declared)
                version = next(v for v in self.versions(name) if v >= floor)
                package = self.package(name, version)
            except (PackageIndexError, ArchiveError, ValueError, StopIteration):
                return True
            if package.has(wanted) or not package.complete or package.in_framework(wanted):
                return True
            more = [r for r in self._required[name.lower(), version] if r[0] not in seen]
            pending += more
            seen.update(n for n, _ in more)
        return False

    def fetch(self, name: str, version: NugetVersion) -> bytes:
        folder, file = name.lower(), _path(version)
        url = f"{self.services()[0]}{folder}/{file}/{folder}.{file}.nupkg"
        path = self.cache / "nuget" / hashlib.sha256(f"{self.url} {url}".encode()).hexdigest()
        try:
            data = path.read_bytes()
            if data.startswith(b"PK"):
                return data
        except OSError:
            pass
        data = get(url, MAX_ARCHIVE)[0]
        store(path, data)
        return data


def _path(version: NugetVersion) -> str:
    """How the version is written in addresses."""
    major, minor, patch, revision = version.release
    text = f"{major}.{minor}.{patch}" + (f".{revision}" if revision else "")
    return quote(text + (f"-{version.prerelease}" if version.prerelease else ""), safe="")


def _json(url: str) -> Any:
    body = get(url, MAX_INDEX, {"Accept-Encoding": "gzip"})[0]
    try:
        return json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise PackageIndexError(f"{url} sent an invalid answer") from exc


UNREADABLE = (
    zipfile.BadZipFile, zlib.error, OSError, RuntimeError, EOFError, ValueError,
)  # fmt: skip


def read_nupkg(data: bytes) -> Archive:
    """The assemblies that projects can use, and the packages that it depends on."""
    found = Archive()
    used: list[zipfile.ZipInfo] = []
    has_spec = False
    try:
        archive = open_zip(data)
        entries = archive.infolist()
        if len(entries) > MAX_FILES:
            raise ArchiveError("archive has too many files")
        for info in entries:
            path = info.filename.replace("\\", "/").lower()
            is_spec = "/" not in path and path.endswith(".nuspec")
            parts = path.split("/")
            is_used = parts[0] in ("lib", "ref") or parts[0] == "runtimes" and "lib" in parts
            is_assembly = path.endswith(ASSEMBLIES) and not path.endswith(".resources.dll")
            if not is_spec and not (is_used and is_assembly):
                continue
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ArchiveError("archive is compressed in an unusual way")
            if not is_spec:
                used.append(info)
            elif not has_spec:
                if info.file_size > MAX_SPEC:
                    raise ArchiveError("its nuspec is too large")
                has_spec = True
                _read_spec(_unpack(archive, info), found)
    except UNREADABLE as exc:
        raise ArchiveError(f"unreadable archive: {exc}") from exc
    found.assemblies = _assemblies(archive, used)
    return found


def _unpack(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    with archive.open(info) as handle:
        return handle.read(info.file_size)


def _assemblies(archive: zipfile.ZipFile, used: list[zipfile.ZipInfo]) -> Iterator[bytes | None]:
    seen: set[tuple[int, int]] = set()
    total = 0
    for info in used:
        if (info.CRC, info.file_size) in seen:
            continue
        seen.add((info.CRC, info.file_size))
        if info.file_size > MAX_ASSEMBLY or total + info.file_size > MAX_ASSEMBLIES:
            yield None
            continue
        total += info.file_size
        try:
            content = _unpack(archive, info)
        except UNREADABLE as exc:
            raise ArchiveError(f"unreadable archive: {exc}") from exc
        yield content


def _read_spec(spec: bytes, archive: Archive) -> None:
    required: dict[str, str] = {}
    root = read_xml(spec)
    for item in root.iter("dependency"):
        name = item.get("id", "").lower()
        if name and not name.startswith(ONLY_NET):
            required.setdefault(name, item.get("version") or "0.0.0")
    archive.required = list(required.items())
    archive.framework = any(True for _ in root.iter("frameworkReference")) or any(
        item.get("assemblyName", "").startswith("Microsoft.")
        for item in root.iter("frameworkAssembly")
    )
