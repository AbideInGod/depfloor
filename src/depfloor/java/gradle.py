"""Read which packages a Gradle build declares, without running it."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..files import read_inside
from ..metadata import ProjectError
from .pom import MAX_LENGTH, Required

BUILDS = ("build.gradle.kts", "build.gradle")
SETTINGS = ("settings.gradle.kts", "settings.gradle")
CONFIGURATION = re.compile(
    r"(?<![\w.])(?!test|\w{0,40}Test)(?:implementation|api|compileOnly|compileOnlyApi|compile|provided|runtimeOnly"
    r"|\w{1,40}(?:Implementation|Api|CompileOnly))(?:[ \t]*+\(\s*+|[ \t]++|(?=[\"'\[]))"
)
STRINGS = r"""\"\"\"(?:[^\\"]|\\.|"(?!""))*+(?:\"\"\"|\Z)
    |\'\'\'(?:[^\\']|\\.|'(?!''))*+(?:\'\'\'|\Z)
    |"(?:[^"\\\n]|\\.)*+"|'(?:[^'\\\n]|\\.)*+'"""
# Strings first, as "src/**/*.java" has no comment in it.
COMMENT = re.compile(rf"(?P<string>{STRINGS})|/\*(?:.*?\*/|.*\Z)|//[^\n]*+", re.DOTALL | re.VERBOSE)
QUOTED = re.compile(STRINGS, re.DOTALL | re.VERBOSE)
# What can follow "implementation", also several with commas between them.
STRING = re.compile(r""""([^"\n]*+)"|'([^'\n]*+)'""")
VALUE = r"""("[^"\n]*+"|'[^'\n]*+'|[\w.]++)"""
MAP = re.compile(
    rf"""\[?\s*+group\s*+[:=]\s*+{VALUE}\s*+,\s*+name\s*+[:=]\s*+{VALUE}"""
    rf"""(?:\s*+,\s*+version\s*+[:=]\s*+{VALUE})?+(?:\s*+,\s*+classifier\s*+[:=]\s*+{VALUE})?+"""
)
CATALOG = re.compile(r"libs\.(\w++(?:(?:\(\))?\.\w++)*+)(?:\(\))?")
# Names that the build script gives to packages, as in deps.guava.
SCRIPTED = re.compile(r"([A-Za-z_]\w*+(?:\.\w++)*+(?:\[[^\]\n]{1,80}\])?+)(?!\s*+[({=:])")
NOT_PACKAGES = {"libs", "project", "projects", "files", "extendsFrom", "by", "sourceSets"}
COMMA = re.compile(r"\s*+\]?\s*+,\s*+")
CHANGED = re.compile(r"[ \t]*+[+.\[?(]")  # "a:b:" + version
PLATFORM = re.compile(
    r"(?<![\w.])(?:mavenBom[ \t]++"
    r"|(?:enforcedPlatform|platform|mavenBom)(?:\s*+\(\s*+|[ \t]++(?=[\"'])))"
)
CONSTRAINTS = re.compile(r"(?<![\w.])constraints\s*+$")
BRACE = re.compile(r"[{}]")
ASSIGNED = re.compile(
    r"""(?<![\w.])(?:(?:ext|extra)\s*+\[\s*+["']([\w.]++)["']\s*+\]|([A-Za-z_][\w.]*+))"""
    r"""\s*+(?::\s*+String\s*+)?[-+?]?=(?![=~])\s*+(?:"([^"\s$]++)"|'([^'\s]++)')?+"""
)
SET = re.compile(r"""(?<!\w)set\s*+\(\s*+["']([\w.]++)["']\s*+,""")
VARIABLE = re.compile(r"\$\{([\w.\[\]\"']{1,100})\}|\$(\w{1,100})")
MAX_CATALOG = 1024 * 1024
MAX_ABOVE = 5  # directories to look for the root of the build in


def find_build(root: Path) -> Path | None:
    return next((root / name for name in BUILDS if (root / name).is_file()), None)


def _read(top: Path, path: Path) -> str:
    """A file of a project that begins in ``top``."""
    try:
        text = read_inside(top, path.relative_to(top).as_posix()).decode("utf-8-sig", "replace")
    except OSError as exc:
        raise ProjectError(f"cannot read {path}: {exc}") from exc
    return COMMENT.sub(lambda m: m["string"] or " ", text[: 2 * 1024 * 1024])


def _blank(text: str) -> str:
    """The same without what is in strings and in ``constraints { }``."""

    def fill(match: re.Match[str]) -> str:
        return f"{match[0][0]}{' ' * (len(match[0]) - 2)}{match[0][-1]}"

    text = QUOTED.sub(fill, text)
    opened: list[tuple[int, bool]] = []
    parts, end, inside = [], 0, 0
    for brace in BRACE.finditer(text):
        if brace[0] == "{":
            before = text[max(0, brace.start() - 40) : brace.start()]
            is_constraints = CONSTRAINTS.search(before) is not None
            opened.append((brace.start(), is_constraints))
            inside += is_constraints
        elif opened:
            start, is_constraints = opened.pop()
            inside -= is_constraints
            if is_constraints and not inside:
                parts += [text[end:start], " " * (brace.end() - start)]
                end = brace.end()
    return "".join([*parts, text[end:]])


class Gradle:
    def __init__(self, root: Path) -> None:
        build = find_build(root)
        if build is None:
            raise ProjectError(f"there is no build.gradle in {root}")
        self.root = root
        self.folders = [root]
        for folder in (root, *list(root.parents)[:MAX_ABOVE]):
            if folder is not root:
                self.folders.append(folder)
            if any((folder / name).is_file() for name in SETTINGS):
                break
        else:
            self.folders = [root]
        top = self.folders[-1]
        self.text = _read(top, build)
        self.properties: dict[str, str] = {}
        self._variables: dict[str, set[str]] = {}
        for folder in reversed(self.folders):
            self.properties.update(_properties(top, folder / "gradle.properties"))
            if other := find_build(folder):
                self._assign(_read(top, other))
        catalog: dict[str, Any] = {}
        for folder in self.folders:
            path = folder / "gradle" / "libs.versions.toml"
            if path.is_file():
                try:
                    data = read_inside(top, path.relative_to(top).as_posix())
                    if len(data) > MAX_CATALOG:
                        raise OSError("file is too large")
                    catalog = tomllib.loads(data.decode("utf-8-sig"))
                except (OSError, ValueError, RecursionError) as exc:
                    raise ProjectError(f"cannot read {path}: {exc}") from exc
                break
        self._versions, self._libraries, self._bundles = (
            _normalized(catalog.get(k)) for k in ("versions", "libraries", "bundles")
        )
        self._used: dict[str, Sequence[Required]] = {}
        self.dependencies: list[Required] = []
        self.unclear: list[str] = []  # what is only known when the build runs
        self.platforms: list[Required] = []  # the BOMs that give versions to the others
        self.knows_platforms = True
        self._declared()

    def _assign(self, text: str) -> None:
        blank = _blank(text)
        for match in ASSIGNED.finditer(text):
            if blank[match.start()] != " ":
                value = match[3] or match[4]
                if value is None or CHANGED.match(text, match.end()):
                    value = "?"
                self._variables.setdefault(_plain_name(match[1] or match[2]), set()).add(value)
        for match in SET.finditer(text):
            if blank[match.start()] != " ":
                self._variables.setdefault(_plain_name(match[1]), set()).add("?")

    def _declared(self) -> None:
        blank = _blank(self.text)
        for start in PLATFORM.finditer(self.text):
            if blank[start.start()] == " ":
                continue
            found, _ = self._item(start.end())
            self.platforms += [f for f in found if isinstance(f, Required)]
            if not found or any(isinstance(f, str) for f in found):
                self.knows_platforms = False
        for start in CONFIGURATION.finditer(self.text):
            if blank[start.start()] == " ":
                continue
            position = start.end()
            while True:
                found, end = self._item(position)
                for item in found:
                    if isinstance(item, Required):
                        self.dependencies.append(item)
                    else:
                        self.unclear.append(item)
                comma = COMMA.match(self.text, end) if found else None
                if not comma:
                    break
                position = comma.end()
        self.dependencies = list(dict.fromkeys(self.dependencies))
        self.unclear = list(dict.fromkeys(self.unclear))

    def _item(self, position: int) -> tuple[list[Required | str], int]:
        """The packages, or the names of what is not clear, and where the text ends."""
        if match := STRING.match(self.text, position):
            text = match[1] if match[1] is not None else match[2]
            changed = CHANGED.match(self.text, match.end()) is not None
            found = self._notation(text + ("$" if changed else ""))
            return [found] if found else [], match.end()
        if match := MAP.match(self.text, position):
            group, name, version, classifier = (self._value(match[i]) for i in range(1, 5))
            if CHANGED.match(self.text, match.end()):
                version = "$"
            if "$" in group + name:
                return [f"{group}:{name}"], match.end()
            return [Required(group, name, version, classifier=classifier)], match.end()
        if match := CATALOG.match(self.text, position):
            alias = re.sub(r"(?:\.(?:get|asProvider))+$", "", match[1].replace("()", ""))
            # A bundle can be long, so what is in it only counts once.
            library = self._used.get(alias) or self._aliased(alias)
            self._used[alias] = library[:1]
            return [*library] if library else [f"libs.{alias}"], match.end()
        match = SCRIPTED.match(self.text, position)
        if match and match[1].partition(".")[0] not in NOT_PACKAGES:
            value = self._variable(match[1])
            found = self._notation(value) if ":" in value else match[1]
            return [found] if found else [], match.end()
        return [], position

    def _notation(self, text: str) -> Required | str | None:
        """What ``group:artifact:version:classifier@type`` stands for."""
        filled = self._fill(text)
        main, _, kind = filled.partition("@")
        parts = [part.strip() for part in main.split(":")]
        if len(parts) >= 2 and "$" not in parts[0] + parts[1]:
            version = parts[2] if len(parts) > 2 else "$" if "$" in filled else ""
            classifier = parts[3] if len(parts) > 3 else kind
            return Required(parts[0], parts[1], version, classifier=classifier)
        if "$" not in filled:
            return None
        whole = VARIABLE.fullmatch(text)
        return (whole[1] or whole[2]) if whole else ":".join(text.split(":")[:2])

    def _value(self, text: str | None) -> str:
        if not text:
            return ""
        if text[0] in "\"'":
            return self._fill(text[1:-1])
        value = self._variable(text)  # version: someVariable
        return "$" + text if value == "?" else value

    def _variable(self, name: str) -> str:
        """``?`` if it is not known."""
        name = _plain_name(name)
        values = self._variables.get(name, set())
        found = self.properties.get(name, "?") if not values else "?"
        if len(values) == 1:
            found = next(iter(values))
        return found if len(found) <= MAX_LENGTH else "?"

    def _fill(self, text: str) -> str:
        """Replace the variables. Those that are not known stay."""

        def value(match: re.Match[str]) -> str:
            found = self._variable(match[1] or match[2])
            return match[0] if found == "?" else found

        filled = VARIABLE.sub(value, text) if len(text) <= MAX_LENGTH else "$"
        return filled if len(filled) <= MAX_LENGTH else "$"

    def _aliased(self, alias: str) -> Sequence[Required]:
        """What ``libs.some.name`` stands for in the catalog."""
        libraries = self._libraries
        if alias.startswith("bundles."):
            names = self._bundles.get(alias.removeprefix("bundles."))
            entries = [
                libraries.get(_plain(n))
                for n in (names if isinstance(names, list) else [])
                if isinstance(n, str)
            ]
        else:
            entries = [libraries.get(alias)]
        return [found for entry in entries if (found := self._library(entry))]

    def _library(self, entry: Any) -> Required | None:
        if isinstance(entry, str):
            parts = entry[: 3 * MAX_LENGTH].split(":")
            return Required(*parts) if len(parts) in (2, 3) else None
        if not isinstance(entry, dict):
            return None
        group, artifact = entry.get("group"), entry.get("name")
        if isinstance(module := entry.get("module"), str):
            group, _, artifact = module.partition(":")
        if not isinstance(group, str) or not isinstance(artifact, str):
            return None
        if len(group) + len(artifact) > MAX_LENGTH:
            return None
        version = entry.get("version", "")
        if isinstance(version, dict) and "ref" in version:
            ref = version["ref"]
            version = self._versions.get(_plain(ref), "?") if isinstance(ref, str) else "?"
        if isinstance(version, dict):
            version = next(
                (version[k] for k in ("strictly", "require", "prefer") if k in version), "?"
            )
        if not isinstance(version, str) or len(version) > MAX_LENGTH:
            version = "?"
        return Required(group, artifact, version)


def _plain_name(name: str) -> str:
    return re.sub(r"^(?:rootProject\.|project\.)?(?:ext\.|extra\.)?", "", name)


def _plain(name: str) -> str:
    return re.sub(r"[-_.]", ".", name)


def _normalized(table: Any) -> dict[str, Any]:
    return {_plain(k): v for k, v in table.items()} if isinstance(table, dict) else {}


def _properties(top: Path, path: Path) -> dict[str, str]:
    try:
        text = read_inside(top, path.relative_to(top).as_posix()).decode("utf-8", "replace")
    except OSError:
        return {}
    found = {}
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if separator and not name.lstrip().startswith(("#", "!")):
            found[name.strip()] = value.strip()
    return found
