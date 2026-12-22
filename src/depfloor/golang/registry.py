"""Download modules from Go's module proxy. Nothing downloaded is ever executed."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ..api import ArchiveError, read_zip
from ..index import MAX_ARCHIVE, MAX_INDEX, PackageIndexError, cache_dir, get, store
from ..pinned import PinnedDependency
from .module import GoModule
from .project import directives
from .version import GoVersion

DEFAULT_REGISTRY = "https://proxy.golang.org/"
MODULE = re.compile(r"[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*")
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
MAX_QUESTIONS = 300  # about whether a module exists
MAX_OLD = 20  # versions to skip because they are older than the current one
MAX_TOTAL_SOURCE = 300 * 1024 * 1024


class GoRegistry:
    def __init__(self, url: str = DEFAULT_REGISTRY, folder: Path | None = None) -> None:
        self.url = url.rstrip("/") + "/"
        self.cache = folder or cache_dir()
        # Nothing tells whether a cached file is right, so do not mix those of several proxies.
        self._folder = hashlib.sha256(self.url.encode()).hexdigest()[:16]
        self.excluded: frozenset[tuple[str, str]] = frozenset()  # what go.mod does not allow
        self._lists: dict[str, list[GoVersion]] = {}
        self._modules: dict[str, bool] = {}
        self._mods: dict[tuple[str, GoVersion], str] = {}

    def upgrades(self, dependency: PinnedDependency) -> list[GoVersion]:
        try:
            current = GoVersion.parse(dependency.version)
        except ValueError:
            raise ValueError(f"{dependency.version} is not a version") from None
        try:
            newer = [v for v in self._newer(dependency.name) if v > current]
        except PackageIndexError as exc:
            if re.search(r"\b(?:404|410)\b", str(exc)):
                raise ValueError("the module proxy does not have it") from None
            raise
        # The same path can have v0 and v1, and v2 and later without a go.mod.
        majors = {0, 1} if current.release[0] < 2 else {current.release[0]}
        newer = [
            v
            for v in newer
            if v.release[0] in majors and (dependency.name, v.text) not in self.excluded
        ]
        newer = self._same_name(dependency.name, self._not_older(dependency.name, current, newer))
        retracted = self._retracted(dependency.name, newer[-1]) if newer else []
        kept = [v for v in newer if not any(low <= v <= high for low, high in retracted)]
        return [current, *kept]

    def _not_older(self, name: str, current: GoVersion, newer: list[GoVersion]) -> list[GoVersion]:
        """Without high numbers from long ago, before the authors began to count anew.

        A fix for an old series is no such case: v1.8.5 can come after v1.9.0.
        """
        kept = list(newer)
        since = ""
        for _ in range(MAX_OLD):
            if not kept or (current.is_stable and kept[-1].release[0] == current.release[0]):
                return kept
            since = since or self._time(name, current)
            if not since or self._time(name, kept[-1]) >= since:
                return kept
            kept.pop()
        return []

    def _same_name(self, name: str, versions: list[GoVersion]) -> list[GoVersion]:
        """Without those from after the module got another name: Go refuses them."""

        def fits(version: GoVersion) -> bool:
            for words, _comment in directives(self._mod(name, version)):
                if words[0] == "module":
                    return words[1:] == [name]
            return True

        if not versions or fits(versions[-1]):
            return versions
        low, high = 0, len(versions) - 1
        while low < high:
            middle = (low + high) // 2
            if fits(versions[middle]):
                low = middle + 1
            else:
                high = middle
        return versions[:low]

    def _mod(self, name: str, version: GoVersion) -> str:
        if (name, version) not in self._mods:
            address = f"{self._address(name)}@v/{_escaped(version.text)}.mod"
            self._mods[name, version] = get(address, MAX_INDEX)[0].decode("utf-8", "replace")
        return self._mods[name, version]

    def _time(self, name: str, version: GoVersion) -> str:
        """When it was published, such as 2026-01-31T12:00:00Z; empty if that is unknown."""
        address = f"{self._address(name)}@v/{_escaped(version.text)}.info"
        try:
            found = json.loads(get(address, MAX_INDEX)[0])["Time"]
            return str(found) if TIME.fullmatch(found) else ""
        except (PackageIndexError, ValueError, KeyError, TypeError, RecursionError):
            return ""

    def _newer(self, name: str) -> list[GoVersion]:
        """The stable versions, or else the newest commit."""
        listed = self._listed(name)
        if stable := [v for v in listed if v.is_stable]:
            return stable
        body, _, _ = get(self._address(name) + "@latest", MAX_INDEX)
        try:
            return [GoVersion.parse(json.loads(body)["Version"])]
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise PackageIndexError(f"{self.url} sent an invalid answer for {name}") from exc

    def _listed(self, name: str) -> list[GoVersion]:
        if name not in self._lists:
            body, _, _ = get(self._address(name) + "@v/list", MAX_INDEX)
            found = []
            for line in body.decode("utf-8", "replace").split():
                try:
                    found.append(GoVersion.parse(line))
                except ValueError:
                    continue
            self._lists[name] = sorted(found)
        return self._lists[name]

    def _retracted(self, name: str, newest: GoVersion) -> list[tuple[GoVersion, GoVersion]]:
        """The versions that the authors took back, as the newest one says."""
        found = []
        for words, _comment in directives(self._mod(name, newest)):
            try:
                match words:
                    case ["retract", "[", low, ",", high, "]"]:
                        found.append((GoVersion.parse(low), GoVersion.parse(high)))
                    case ["retract", version]:
                        found.append((GoVersion.parse(version), GoVersion.parse(version)))
            except ValueError:
                continue
        return found

    def is_module(self, path: str) -> bool:
        """Whether there is a module of this name; if that is unclear, there is."""
        if path not in self._modules and len(self._modules) >= MAX_QUESTIONS:
            return True
        if path not in self._modules:
            try:
                self._modules[path] = bool(self._newer(path))
            except PackageIndexError as exc:
                self._modules[path] = not re.search(r"\b(?:404|410)\b", str(exc))
        return self._modules[path]

    def package(self, name: str, version: GoVersion) -> GoModule:
        raw = read_zip(self.fetch(name, version), (".go",), MAX_TOTAL_SOURCE)
        prefix = f"{name}@{version}/"
        files = {p[len(prefix) :]: d for p, d in raw.items() if p.startswith(prefix)}
        if raw and not files:
            raise ArchiveError(f"it does not contain {prefix}")
        return GoModule(name, files, self.is_module)

    def fetch(self, name: str, version: GoVersion) -> bytes:
        address = f"{self._address(name)}@v/{_escaped(version.text)}.zip"
        path = self.cache / "go" / self._folder / _escaped(name) / f"{_escaped(version.text)}.zip"
        try:
            data = path.read_bytes()
            if data.startswith(b"PK"):
                return data
        except OSError:
            pass
        data = get(address, MAX_ARCHIVE)[0]
        store(path, data)
        return data

    def _address(self, name: str) -> str:
        parts = name.split("/")
        if not MODULE.fullmatch(name) or any(p.strip(".") == "" for p in parts):
            raise PackageIndexError(f"invalid module name {name!r}")
        return f"{self.url}{_escaped(name)}/"


def _escaped(text: str) -> str:
    """The proxy writes capital letters as ``!`` and the small one."""
    return re.sub(r"[A-Z]", lambda m: "!" + m[0].lower(), text)
