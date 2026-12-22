"""Download packages from Maven Central or a mirror. Nothing downloaded is ever executed."""

from __future__ import annotations

import hashlib
import re
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from ..api import ArchiveError, open_zip, read_zip
from ..index import MAX_ARCHIVE, PackageIndexError, TooLargeError, cache_dir, get, store
from ..pinned import PinnedDependency
from .package import JavaPackage, in_sources
from .pom import Coordinates, PomReader, Required, UnreachableError, parse_xml
from .version import MavenVersion, upgrades

DEFAULT_REGISTRY = "https://repo.maven.apache.org/maven2/"
PART = re.compile(r"[\w-]+(?:\.[\w-]+)*(?:\+[\w.-]+)?")
MAX_XML = 5 * 1024 * 1024
MAX_CLASSES = 128 * 1024 * 1024  # unpacked, of one release; large ones have 60 MB
MAX_NAMES = 2_000_000  # of classes in other packages, to keep in one run
MAX_ELSEWHERE = 60  # packages to look for a class in
MAX_LIBS = 100  # jar files in a package for Android
MAX_CHECKSUM = 64 * 1024
# Each file has a .sha1. Some have both others, too, so do not ask for .sha512 before it.
CHECKSUMS = {"sha256": 64, "sha1": 40, "sha512": 128}
NOT_NEEDED = {"test", "system", "import"}


class MavenRegistry:
    any_major = False  # whether a new major version counts as an upgrade

    def __init__(self, url: str = DEFAULT_REGISTRY, cache: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = cache or cache_dir()
        self.poms = PomReader(self._fetch_pom)
        self.direct: list[Coordinates] = []  # what the project needs besides
        self.unclear: list[Coordinates] = []  # and what is not checked of that
        self.unreachable: dict[str, str] = {}  # why the version is not known
        self._current: dict[str, MavenVersion] = {}
        self._jars: dict[Coordinates, set[str] | None] = {}
        self._names = 0
        self._needed: dict[Coordinates, list[Coordinates] | None] = {}

    def upgrades(self, dependency: PinnedDependency) -> list[MavenVersion]:
        if dependency.name in self.unreachable:
            raise PackageIndexError(self.unreachable[dependency.name])
        current = MavenVersion.parse(dependency.version)
        if dependency.version.upper().endswith("SNAPSHOT"):
            raise ValueError(f"{dependency.version} is not a release")
        listed = self._listed(dependency.name)
        if dependency.version not in listed:
            raise ValueError(f"version {dependency.version} is not in the registry")
        self._current[dependency.name] = current
        return upgrades(current, [v for v in listed if PART.fullmatch(v)], self.any_major)

    def versions(self, name: str) -> list[MavenVersion]:
        """All releases that can be ordered."""
        found = []
        for text in self._listed(name):
            try:
                found.append(MavenVersion.parse(text))
            except ValueError:
                continue
        return sorted(v for v in found if PART.fullmatch(v.text))

    def _listed(self, name: str) -> list[str]:
        group, _, artifact = name.partition(":")
        url = f"{self._folder(group, artifact)}/maven-metadata.xml"
        try:
            root = parse_xml(get(url, MAX_XML)[0])
        except PackageIndexError as exc:
            if str(exc).startswith("HTTP 404"):
                raise ValueError("not in the registry") from exc
            raise
        except ValueError as exc:
            raise PackageIndexError(f"invalid answer from {url}: {exc}") from exc
        return [v.text.strip() for v in root.all("versioning", "versions")]

    def package(self, name: str, version: MavenVersion) -> JavaPackage:
        group, _, artifact = name.partition(":")
        wanted = Coordinates(group, artifact, version.text)
        files = self._classes(wanted)
        if not files:
            raise TooLargeError("has no classes itself, and what it brings is not checked")
        if self._current.get(name) == version:
            # It is not worth finding out where all the other imports come from.
            return JavaPackage(files, lambda name: True)
        return JavaPackage(files, lambda name: self._elsewhere(wanted, name))

    # -- other packages ----------------------------------------------------

    def _elsewhere(self, origin: Coordinates, name: str) -> bool:
        """Whether something that comes with this release may have the class."""
        if any(_related(c, origin, name) for c in self.unclear):
            return True
        if origin not in self._needed:
            self._needed[origin] = self._all_needed(origin)
        needed = self._needed[origin]
        if needed is None:
            return True
        others = [*needed, *self.direct]
        for direct in self.direct:
            # Of what these bring, only look at what comes from the same people.
            if direct not in self._needed:
                self._needed[direct] = self._all_needed(direct)
            others += [c for c in self._needed[direct] or () if _related(c, origin, name)]
        others = [c for c in others if replace(c, version="") != replace(origin, version="")]
        with ThreadPoolExecutor(max_workers=8) as pool:
            return any(p is None or name in p for p in pool.map(self._jar, dict.fromkeys(others)))

    def _all_needed(self, origin: Coordinates) -> list[Coordinates] | None:
        """All that a release needs, directly or not, or None if that is not clear."""
        pending, found = [origin], dict[Coordinates, Coordinates]()
        while pending:
            try:
                pom = self.poms.remote(pending.pop(0))
            except (PackageIndexError, ValueError):
                return None
            for item in pom.dependencies:
                if item.scope in NOT_NEEDED:
                    continue
                wanted = as_coordinates(item)
                if wanted is None:
                    return None
                if replace(wanted, version="") in found:
                    continue
                found[replace(wanted, version="")] = wanted
                pending.append(wanted)
                if len(found) > MAX_ELSEWHERE:
                    return None
        return list(found.values())

    def _jar(self, wanted: Coordinates) -> set[str] | None:
        """The classes in another package, or None if that is not clear."""
        if wanted not in self._jars:
            try:
                paths = _listed(self._archives(wanted))
                self._names += len(paths)
                self._jars[wanted] = None if self._names > MAX_NAMES else in_sources(paths)
            except (PackageIndexError, ArchiveError):
                self._jars[wanted] = None
        return self._jars[wanted]

    # -- files -------------------------------------------------------------

    def _folder(self, group: str, artifact: str, version: str | None = None) -> str:
        parts = [group, artifact] if version is None else [group, artifact, version]
        if not all(PART.fullmatch(part) for part in parts):
            raise PackageIndexError(f"invalid coordinates {':'.join(parts)!r}")
        return self.url + "/".join([group.replace(".", "/"), *parts[1:]])

    def _fetch(self, wanted: Coordinates, extension: str, limit: int) -> bytes:
        folder = self._folder(wanted.group, wanted.artifact, wanted.version)
        classifier = f"-{wanted.classifier}" if wanted.classifier else ""
        if classifier and not PART.fullmatch(wanted.classifier):
            raise PackageIndexError(f"invalid classifier {wanted.classifier!r}")
        url = f"{folder}/{wanted.artifact}-{wanted.version}{classifier}.{extension}"
        path = self.cache / "maven-verified" / hashlib.sha256(url.encode()).hexdigest()
        try:
            with path.open("rb") as handle:
                digest = handle.read(64).decode("ascii", "replace")
                data = handle.read()
            if hashlib.sha256(data).hexdigest() == digest:
                return data
        except OSError:
            pass
        data = get(url, limit)[0]
        self._verify(url, data)
        if not wanted.version.upper().endswith("SNAPSHOT"):
            store(path, hashlib.sha256(data).hexdigest().encode() + data)
        return data

    def _verify(self, url: str, data: bytes) -> None:
        """Compare the file with the checksum next to it.

        Maven Central has one for each file. Other registries may have none at all.
        """
        file, unreadable = url.rpartition("/")[2], False
        for kind, length in CHECKSUMS.items():
            try:
                text = get(f"{url}.{kind}", MAX_CHECKSUM)[0].decode("ascii", "replace")
            except PackageIndexError as exc:
                if str(exc).startswith("HTTP 404"):
                    continue
                raise PackageIndexError(f"cannot verify {file}: {exc}") from exc
            # Some tools write the name of the file before or after it.
            hashes = [w for w in re.findall(r"\b[0-9A-Fa-f]{40,128}\b", text) if len(w) == length]
            if len(hashes) != 1:
                unreadable = True
                continue
            if hashlib.new(kind, data).hexdigest() != hashes[0].lower():
                raise PackageIndexError(f"{kind} mismatch for {file}")
            return
        if unreadable or self.url == DEFAULT_REGISTRY:
            raise PackageIndexError(f"cannot verify {file}: the registry has no checksum for it")

    def _fetch_pom(self, wanted: Coordinates) -> bytes:
        try:
            return self._fetch(wanted, "pom", MAX_XML)
        except PackageIndexError as exc:
            if str(exc).startswith(("HTTP 404", "invalid ")):
                raise ValueError(str(exc)) from exc
            raise UnreachableError(str(exc)) from exc

    def _classes(self, wanted: Coordinates) -> dict[str, bytes | None]:
        """The class files. There are none if this package only stands for others."""
        found: dict[str, bytes | None] = {}
        try:
            for jar in self._archives(wanted):
                left = MAX_CLASSES - sum(len(c or b"") for c in found.values())
                found = read_zip(jar, (".class",), left) | found
        except ArchiveError as exc:
            if "too " in str(exc):
                raise TooLargeError(str(exc)) from exc
            raise
        return found

    def _archives(self, wanted: Coordinates) -> list[bytes]:
        """The jar files of a release."""
        try:
            return [self._fetch(wanted, "jar", MAX_ARCHIVE)]
        except PackageIndexError as exc:
            if not str(exc).startswith("HTTP 404") or wanted.classifier:
                raise
            try:
                pom = self.poms.remote(wanted)
            except ValueError:
                raise exc from None
            if moved := pom.node.find("distributionManagement", "relocation"):
                name = moved.value("artifactId") or wanted.artifact
                raise TooLargeError(f"newer releases are called {name}") from exc
            if pom.packaging == "pom":
                return []
            if pom.packaging != "aar":
                raise
        return _inside(self._fetch(wanted, "aar", MAX_ARCHIVE))


def _related(other: Coordinates, origin: Coordinates, name: str) -> bool:
    """Whether a class may have moved from ``origin`` to the other package."""
    start = other.group.split(".")[:2]
    return start in (origin.group.split(".")[:2], name.split(".")[:2])


def _listed(jars: list[bytes]) -> list[str]:
    """The paths of the class files, without unpacking them."""
    found = []
    try:
        for jar in jars:
            with open_zip(jar) as archive:
                found += [name for name in archive.namelist() if name.endswith(".class")]
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError) as exc:
        raise ArchiveError(f"unreadable archive: {exc}") from exc
    return found


def _inside(data: bytes) -> list[bytes]:
    """The jar files with classes in a package for Android."""
    found, total = [], 0
    try:
        with open_zip(data) as archive:
            names = [n for n in archive.namelist() if re.fullmatch(r"libs/[^/]+\.jar", n)]
            if len(names) > MAX_LIBS:
                raise TooLargeError("archive has too many files")
            for info in map(archive.getinfo, ["classes.jar", *dict.fromkeys(names)]):
                total += info.file_size
                if total > MAX_ARCHIVE:
                    raise TooLargeError("its jar files are too large")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    # The other methods cannot be unpacked in bounded steps.
                    raise ArchiveError(f"unreadable archive: {info.filename}")
                with archive.open(info) as handle:
                    found.append(handle.read(info.file_size))
    except (
        KeyError, zipfile.BadZipFile, zlib.error, OSError, RuntimeError, EOFError, ValueError
    ) as exc:  # fmt: skip
        raise ArchiveError(f"unreadable archive: {exc}") from exc
    return found


def as_coordinates(item: Required) -> Coordinates | None:
    """None if the version is not fixed."""
    classifier = item.classifier or ("tests" if item.type == "test-jar" else "")
    parts = item.group, item.artifact, item.version.strip("[]")
    if not all(PART.fullmatch(p) for p in (*parts, classifier or "none")):
        return None
    return Coordinates(*parts, classifier)
